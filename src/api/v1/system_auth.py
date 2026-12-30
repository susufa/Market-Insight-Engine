"""
src/api/v1/system_auth.py
~~~~~~~~~~~~~~~~~~~~~~~~~
Authentication session, read-only share mode, local PIN lock, and audit log endpoints.
"""

from __future__ import annotations

import asyncio
import csv
import hmac
import io
import json
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field

from api.auth import (
    MIE_SESSION_COOKIE_NAME,
    MIE_SESSION_TTL_SECONDS,
    _check_query_token_forbidden,
    _extract_bearer_token,
    _get_configured_expected_token,
    create_session_cookie_value,
    hash_pin,
    is_api_token_required,
    is_effective_https,
    is_read_only_mode,
    is_request_authenticated,
    require_auth,
    set_read_only_mode,
    validate_csrf_origin,
    verify_pin_hash,
)
from api.rate_limit import (
    enforce_auth_failure_not_locked,
    rate_limit_read,
    rate_limit_write,
    record_auth_failure,
)
from core.audit_log import record_audit_event
from core.secret_vault import get_secret_vault
from core.security import escape_csv_cell

router = APIRouter()


def _facade_settings() -> Any:
    from api.v1 import system as sys_facade  # noqa: PLC0415

    return sys_facade.get_settings()


async def _facade_storage() -> Any:
    from api.v1 import system as sys_facade  # noqa: PLC0415

    return await sys_facade.get_storage()


def _actor_ip(request: Request) -> str:
    return request.client.host if request.client and request.client.host else "local"


def _client_ua(request: Request) -> str:
    return request.headers.get("user-agent", "")[:120]


def get_audit_actor(request: Request) -> tuple[str, str]:
    """Reusable FastAPI dependency returning `(actor_ip, client_info)`."""
    return (_actor_ip(request), _client_ua(request))


class AuthStatusResponse(BaseModel):
    auth_required: bool
    read_auth_required: bool
    authenticated: bool


class AuthSessionCreateRequest(BaseModel):
    """Optional JSON body containing API token for establishing a same-origin HttpOnly cookie."""

    token: str | None = Field(default=None, max_length=512)


class AuthSessionResponse(BaseModel):
    authenticated: bool
    auth_required: bool
    session_ttl_seconds: int = 0


class VaultStatusSummary(BaseModel):
    backend: str
    entry_count: int = 0
    migrated: bool = False
    vault_file: str = "secret_vault.json"
    updated_at: str | None = None
    entry_backends: dict[str, int] = Field(default_factory=dict)
    key_source: str | None = None
    degraded: bool = False
    warnings: list[str] = Field(default_factory=list)


class SecurityStatusResponse(BaseModel):
    vault: VaultStatusSummary
    read_only_mode: bool = False
    env_read_only_mode: bool = False
    pin_enabled: bool = False


class ReadOnlyToggleRequest(BaseModel):
    enabled: bool
    pin: str | None = Field(default=None, max_length=32)


class PinUpdateRequest(BaseModel):
    current_pin: str | None = Field(default=None, max_length=32)
    new_pin: str | None = Field(default=None, max_length=32)


class PinVerifyRequest(BaseModel):
    pin: str = Field(..., min_length=1, max_length=32)


class PinActionResponse(BaseModel):
    ok: bool = True
    pin_enabled: bool = False


class AuditLogItem(BaseModel):
    id: int
    timestamp: str
    action: str
    target: str
    actor_ip: str
    client_info: str
    status: str
    detail: dict[str, Any] = Field(default_factory=dict)


class AuditLogsResponse(BaseModel):
    items: list[AuditLogItem] = Field(default_factory=list)
    total: int = 0


@router.get(
    "/auth-status",
    response_model=AuthStatusResponse,
    dependencies=[Depends(rate_limit_read)],
)
def auth_status(request: Request) -> AuthStatusResponse:
    """Report tiered API token enforcement and current caller authorization status safely."""
    settings = _facade_settings()
    auth_req = is_api_token_required(settings)
    read_req = bool(auth_req and settings.effective_auth_require_for_reads)
    authenticated = True if not auth_req else is_request_authenticated(request, settings)
    return AuthStatusResponse(
        auth_required=auth_req,
        read_auth_required=read_req,
        authenticated=authenticated,
    )


@router.post(
    "/auth/session",
    response_model=AuthSessionResponse,
    dependencies=[Depends(rate_limit_write)],
)
def create_auth_session(
    request: Request,
    response: Response,
    payload: AuthSessionCreateRequest | None = None,
) -> AuthSessionResponse:
    """Exchange a valid API token for a signed `HttpOnly; SameSite=Strict` session cookie."""
    settings = _facade_settings()
    validate_csrf_origin(request, settings)
    _check_query_token_forbidden(request)

    auth_req = is_api_token_required(settings)
    if not auth_req:
        return AuthSessionResponse(
            authenticated=True,
            auth_required=False,
            session_ttl_seconds=0,
        )

    expected = _get_configured_expected_token(settings)
    if not expected:
        raise HTTPException(
            status_code=503,
            detail="Server API authentication is enabled but MIE_API_TOKEN is not configured.",
        )

    enforce_auth_failure_not_locked(request)
    presented = _extract_bearer_token(request.headers.get("authorization")) or (
        payload.token.strip() if payload and payload.token else ""
    )
    if not presented or not hmac.compare_digest(
        presented.encode("utf-8"), expected.encode("utf-8")
    ):
        record_auth_failure(request)
        raise HTTPException(
            status_code=401,
            detail="Invalid API token.",
            headers={"WWW-Authenticate": "Bearer"},
        )

    cookie_val = create_session_cookie_value(settings, ttl_seconds=MIE_SESSION_TTL_SECONDS)
    response.set_cookie(
        key=MIE_SESSION_COOKIE_NAME,
        value=cookie_val,
        max_age=MIE_SESSION_TTL_SECONDS,
        path="/",
        httponly=True,
        samesite="strict",
        secure=is_effective_https(request, settings),
    )
    return AuthSessionResponse(
        authenticated=True,
        auth_required=True,
        session_ttl_seconds=MIE_SESSION_TTL_SECONDS,
    )


@router.delete(
    "/auth/session",
    response_model=AuthSessionResponse,
    dependencies=[Depends(rate_limit_write)],
)
def clear_auth_session(request: Request, response: Response) -> AuthSessionResponse:
    """Clear the browser `HttpOnly` API session cookie."""
    settings = _facade_settings()
    validate_csrf_origin(request, settings)
    response.delete_cookie(
        key=MIE_SESSION_COOKIE_NAME,
        path="/",
        httponly=True,
        samesite="strict",
    )
    return AuthSessionResponse(
        authenticated=not is_api_token_required(settings),
        auth_required=is_api_token_required(settings),
        session_ttl_seconds=0,
    )


@router.get(
    "/security/status",
    response_model=SecurityStatusResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_security_status() -> SecurityStatusResponse:
    """Return SecretVault encryption backend, read-only share mode, and PIN lock status."""
    settings = _facade_settings()
    storage = await _facade_storage()
    vault_info = get_secret_vault(settings).status()
    pin_rec = await storage.sqlite.get_security_state("pin_hash")
    ro_state = await storage.sqlite.get_security_state("read_only_mode")
    persisted_ro = bool(ro_state.get("enabled")) if ro_state else False
    eff_ro = is_read_only_mode(settings) or persisted_ro
    return SecurityStatusResponse(
        vault=VaultStatusSummary(**vault_info),
        read_only_mode=eff_ro,
        env_read_only_mode=bool(settings.read_only_mode),
        pin_enabled=bool(pin_rec and pin_rec.get("hash")),
    )


@router.post(
    "/security/read-only",
    response_model=SecurityStatusResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def toggle_read_only_mode(
    req: ReadOnlyToggleRequest,
    actor: tuple[str, str] = Depends(get_audit_actor),
) -> SecurityStatusResponse:
    """Toggle global read-only share mode; exiting read-only verifies PIN when enabled."""
    storage = await _facade_storage()
    pin_rec = await storage.sqlite.get_security_state("pin_hash")
    pin_enabled = bool(pin_rec and pin_rec.get("hash"))
    actor_ip, client_ua = actor

    if not req.enabled and pin_enabled:
        presented = (req.pin or "").strip()
        if not presented or not await asyncio.to_thread(verify_pin_hash, presented, pin_rec or {}):
            await record_audit_event(
                storage.sqlite,
                action="security.read_only_toggle",
                target="read_only_mode",
                actor_ip=actor_ip,
                client_info=client_ua,
                status="denied",
                detail={"requested_enabled": False, "reason": "invalid_pin"},
            )
            raise HTTPException(
                status_code=403,
                detail="Valid local PIN is required to exit read-only mode.",
            )

    set_read_only_mode(bool(req.enabled))
    await storage.sqlite.set_security_state("read_only_mode", {"enabled": bool(req.enabled)})
    await record_audit_event(
        storage.sqlite,
        action="security.read_only_toggle",
        target="read_only_mode",
        actor_ip=actor_ip,
        client_info=client_ua,
        status="success",
        detail={"enabled": bool(req.enabled)},
    )
    return await get_security_status()


@router.post(
    "/security/pin",
    response_model=PinActionResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_security_pin(
    req: PinUpdateRequest,
    actor: tuple[str, str] = Depends(get_audit_actor),
) -> PinActionResponse:
    """Set, change, or clear the optional local salted scrypt PIN lock."""
    storage = await _facade_storage()
    pin_rec = await storage.sqlite.get_security_state("pin_hash")
    currently_enabled = bool(pin_rec and pin_rec.get("hash"))
    actor_ip, client_ua = actor

    if currently_enabled:
        cur = (req.current_pin or "").strip()
        if not cur or not await asyncio.to_thread(verify_pin_hash, cur, pin_rec or {}):
            await record_audit_event(
                storage.sqlite,
                action="security.pin_update",
                target="local_pin",
                actor_ip=actor_ip,
                client_info=client_ua,
                status="denied",
                detail={"reason": "invalid_current_pin"},
            )
            raise HTTPException(status_code=403, detail="Current PIN is incorrect.")

    new_pin = (req.new_pin or "").strip()
    if not new_pin:
        await storage.sqlite.delete_security_state("pin_hash")
        enabled_after = False
        op_name = "cleared"
    else:
        if len(new_pin) < 4:
            raise HTTPException(status_code=422, detail="PIN must be at least 4 characters.")
        await storage.sqlite.set_security_state(
            "pin_hash", await asyncio.to_thread(hash_pin, new_pin)
        )
        enabled_after = True
        op_name = "updated" if currently_enabled else "enabled"

    await record_audit_event(
        storage.sqlite,
        action="security.pin_update",
        target="local_pin",
        actor_ip=actor_ip,
        client_info=client_ua,
        status="success",
        detail={"operation": op_name},
    )
    return PinActionResponse(ok=True, pin_enabled=enabled_after)


@router.post(
    "/security/pin/verify",
    response_model=PinActionResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def verify_security_pin(
    req: PinVerifyRequest,
    actor: tuple[str, str] = Depends(get_audit_actor),
) -> PinActionResponse:
    storage = await _facade_storage()
    pin_rec = await storage.sqlite.get_security_state("pin_hash")
    if not (pin_rec and pin_rec.get("hash")):
        return PinActionResponse(ok=True, pin_enabled=False)
    ok = await asyncio.to_thread(verify_pin_hash, req.pin.strip(), pin_rec)
    if not ok:
        actor_ip, client_ua = actor
        await record_audit_event(
            storage.sqlite,
            action="security.pin_verify",
            target="local_pin",
            actor_ip=actor_ip,
            client_info=client_ua,
            status="denied",
            detail={"reason": "invalid_pin"},
        )
        raise HTTPException(status_code=403, detail="Invalid local PIN.")
    return PinActionResponse(ok=True, pin_enabled=True)


@router.get(
    "/audit-logs",
    response_model=AuditLogsResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_audit_logs(
    action: str | None = Query(default=None, max_length=64),
    status_filter: str | None = Query(default=None, alias="status", max_length=24),
    target: str | None = Query(default=None, max_length=120),
    start_time: str | None = Query(default=None, max_length=40),
    end_time: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
) -> AuditLogsResponse:
    """Paginated query for redacted structured operational audit logs."""
    storage = await _facade_storage()
    rows, total = await storage.sqlite.list_audit_logs(
        action=action,
        status=status_filter,
        target=target,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return AuditLogsResponse(items=[AuditLogItem(**r) for r in rows], total=total)


@router.get(
    "/audit-logs/export",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def export_audit_logs(
    fmt: Literal["json", "csv"] = Query(default="json", alias="format"),
    action: str | None = Query(default=None, max_length=64),
    status_filter: str | None = Query(default=None, alias="status", max_length=24),
    limit: int = Query(default=500, ge=1, le=500),
) -> Response:
    """Export redacted audit logs as JSON or CSV (blocked when read-only mode is active)."""
    storage = await _facade_storage()
    rows, _total = await storage.sqlite.list_audit_logs(
        action=action,
        status=status_filter,
        limit=limit,
        offset=0,
    )
    if fmt == "csv":
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            ["id", "timestamp", "action", "target", "actor_ip", "client_info", "status", "detail"]
        )
        for r in rows:
            writer.writerow(
                [
                    r["id"],
                    escape_csv_cell(r["timestamp"]),
                    escape_csv_cell(r["action"]),
                    escape_csv_cell(r["target"]),
                    escape_csv_cell(r["actor_ip"]),
                    escape_csv_cell(r["client_info"]),
                    escape_csv_cell(r["status"]),
                    escape_csv_cell(json.dumps(r["detail"], ensure_ascii=False)),
                ]
            )
        return Response(
            content=buf.getvalue().encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="audit_logs.csv"'},
        )
    return Response(
        content=json.dumps({"items": rows}, indent=2, ensure_ascii=False).encode("utf-8"),
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="audit_logs.json"'},
    )
