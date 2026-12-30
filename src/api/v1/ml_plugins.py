"""
src/api/v1/ml_plugins.py
~~~~~~~~~~~~~~~~~~~~~~~~
Custom model plugin scanning, zero-trust approval, disablement, and sandboxed
self-test endpoints extracted from `api.v1.ml`.
"""

from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from api.auth import (
    _get_configured_expected_token,
    is_request_authenticated,
    require_auth,
)
from api.rate_limit import extract_client_ip, rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from config import get_settings
from core.security import sanitize_path_component
from models.plugin_sdk import scan_custom_plugins

router = APIRouter()

_ML_SCAN_SEMAPHORE = asyncio.Semaphore(1)
_LOOPBACK_PEERS = frozenset({"127.0.0.1", "::1", "localhost"})


def _require_plugin_scan_access(request: Request) -> None:
    """Restrict local plugin AST scanning/loading to trusted loopback or verified token holders."""
    settings = get_settings()
    peer_host = (
        request.client.host.strip().lower()
        if request.client and request.client.host
        else ""
    )
    client_ip = extract_client_ip(request, settings).strip().lower()
    forwarded = request.headers.get("x-forwarded-for") or request.headers.get("forwarded")
    is_local_trusted = (
        peer_host in _LOOPBACK_PEERS
        and client_ip in _LOOPBACK_PEERS
        and not forwarded
    )
    has_configured_auth = bool(_get_configured_expected_token(settings)) and (
        is_request_authenticated(request, settings)
    )
    if not is_local_trusted and not has_configured_auth:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Plugin scanning requires a trusted local loopback client or valid admin token.",
        )


class CustomPluginRecord(BaseModel):
    plugin_id: str
    display_name: str
    version: str
    author: str
    plugin_type: Literal["python_sdk", "onnx_runtime"]
    audit_status: Literal["verified", "rejected", "runtime_unavailable"]
    rejection_reason: str | None = None
    line_number: int | None = None
    supported_horizons: list[int] = Field(default_factory=list)
    description: str = ""
    onnx_runtime_available: bool = False
    file_path: str
    sha256: str | None = None
    trust_status: Literal["trusted", "untrusted", "tampered", "disabled"] = "untrusted"
    trusted_at: str | None = None
    sandbox_mode: str = "subprocess_isolated"
    sandbox_timeout_seconds: float = 30.0


class PluginTrustActionResponse(BaseModel):
    ok: bool = True
    plugin_id: str
    sha256: str
    trust_status: Literal["trusted", "untrusted", "tampered", "disabled"]
    trusted_at: str | None = None


class PluginSelfTestResponse(BaseModel):
    ok: bool
    plugin_id: str
    trust_status: Literal["trusted", "untrusted", "tampered", "disabled"]
    timed_out: bool = False
    killed_pid: int | None = None
    elapsed_ms: float = 0.0
    error: str | None = None
    error_code: str | None = None
    output: Any = None


class CustomPluginScanResponse(BaseModel):
    custom_dir: str
    template_file: str
    onnx_runtime_available: bool
    total_count: int
    verified_count: int
    rejected_count: int
    plugins: list[CustomPluginRecord] = Field(default_factory=list)


async def _enrich_plugin_scan(
    res: dict[str, Any],
    timeout_seconds: float,
) -> CustomPluginScanResponse:
    from models.plugin_sandbox import compute_plugin_sha256, evaluate_trust_status  # noqa: PLC0415

    storage = await get_storage()
    trust_map = await storage.sqlite.list_plugin_trust()
    plugins_out: list[dict[str, Any]] = []
    for raw in res.get("plugins", []):
        item = dict(raw)
        fpath = Path(str(item.get("file_path") or ""))
        sha = item.get("sha256")
        if not sha and fpath.is_file():
            with contextlib.suppress(OSError):
                sha = compute_plugin_sha256(fpath)
        item["sha256"] = sha
        pid = str(item.get("plugin_id") or "")
        t_status = evaluate_trust_status(pid, sha, trust_map)
        item["trust_status"] = t_status
        t_rec = trust_map.get(pid)
        item["trusted_at"] = t_rec.get("trusted_at") if t_rec else None
        item["sandbox_mode"] = "subprocess_isolated"
        item["sandbox_timeout_seconds"] = timeout_seconds
        plugins_out.append(item)
    return CustomPluginScanResponse.model_validate({**res, "plugins": plugins_out})


@router.get(
    "/plugins",
    response_model=CustomPluginScanResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def list_custom_plugins() -> CustomPluginScanResponse:
    """List & audit custom Python SDK plugins and ONNX models in `data/models/custom/`."""
    settings = get_settings()
    t_sec = float(settings.ml_plugin_timeout_seconds)
    res = await asyncio.to_thread(
        scan_custom_plugins,
        settings.custom_models_dir,
        timeout_seconds=t_sec,
    )
    return await _enrich_plugin_scan(res, t_sec)


@router.post(
    "/plugins/scan",
    response_model=CustomPluginScanResponse,
    dependencies=[Depends(rate_limit_write)],
)
async def rescan_custom_plugins(request: Request) -> CustomPluginScanResponse:
    """Force re-scan and AST security audit of `data/models/custom/`."""
    _require_plugin_scan_access(request)
    settings = get_settings()
    t_sec = float(settings.ml_plugin_timeout_seconds)
    async with _ML_SCAN_SEMAPHORE:
        res = await asyncio.to_thread(
            scan_custom_plugins,
            settings.custom_models_dir,
            timeout_seconds=t_sec,
        )
    return await _enrich_plugin_scan(res, t_sec)


async def _find_plugin_entry(plugin_id: str) -> tuple[dict[str, Any], Path]:
    settings = get_settings()
    clean_id = sanitize_path_component(plugin_id, field_name="plugin_id")
    res = await asyncio.to_thread(
        scan_custom_plugins,
        settings.custom_models_dir,
        timeout_seconds=float(settings.ml_plugin_timeout_seconds),
    )
    match = next((p for p in res.get("plugins", []) if p.get("plugin_id") == clean_id), None)
    if match is None:
        raise HTTPException(status_code=404, detail=f"Plugin '{plugin_id}' not found.")
    return match, Path(str(match["file_path"]))


@router.post(
    "/plugins/{plugin_id}/trust",
    response_model=PluginTrustActionResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def trust_custom_plugin(plugin_id: str, request: Request) -> PluginTrustActionResponse:
    """Pin current SHA-256 fingerprint of a plugin to allow sandboxed execution."""
    from core.audit_log import record_audit_event  # noqa: PLC0415
    from models.plugin_sandbox import compute_plugin_sha256  # noqa: PLC0415

    _require_plugin_scan_access(request)
    entry, fpath = await _find_plugin_entry(plugin_id)
    if not fpath.is_file():
        raise HTTPException(status_code=404, detail="Plugin source file does not exist.")
    sha = entry.get("sha256") or compute_plugin_sha256(fpath)
    storage = await get_storage()
    rec = await storage.sqlite.upsert_plugin_trust(
        plugin_id=str(entry["plugin_id"]),
        sha256=str(sha),
        status="trusted",
    )
    await record_audit_event(
        storage.sqlite,
        action="plugin.trust",
        target=str(entry["plugin_id"]),
        actor_ip=request.client.host if request.client else "local",
        client_info=request.headers.get("user-agent", "")[:120],
        status="success",
        detail={"sha256": str(sha)},
    )
    return PluginTrustActionResponse(
        ok=True,
        plugin_id=str(rec["plugin_id"]),
        sha256=str(rec["sha256"]),
        trust_status="trusted",
        trusted_at=rec.get("trusted_at"),
    )


@router.post(
    "/plugins/{plugin_id}/disable",
    response_model=PluginTrustActionResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def disable_custom_plugin(plugin_id: str, request: Request) -> PluginTrustActionResponse:
    """Explicitly disable a custom plugin and record the action in audit logs."""
    from core.audit_log import record_audit_event  # noqa: PLC0415
    from models.plugin_sandbox import compute_plugin_sha256  # noqa: PLC0415

    _require_plugin_scan_access(request)
    entry, fpath = await _find_plugin_entry(plugin_id)
    sha = entry.get("sha256") or (compute_plugin_sha256(fpath) if fpath.is_file() else "")
    storage = await get_storage()
    rec = await storage.sqlite.upsert_plugin_trust(
        plugin_id=str(entry["plugin_id"]),
        sha256=str(sha),
        status="disabled",
    )
    await record_audit_event(
        storage.sqlite,
        action="plugin.disable",
        target=str(entry["plugin_id"]),
        actor_ip=request.client.host if request.client else "local",
        client_info=request.headers.get("user-agent", "")[:120],
        status="success",
        detail={"sha256": str(sha)},
    )
    return PluginTrustActionResponse(
        ok=True,
        plugin_id=str(rec["plugin_id"]),
        sha256=str(rec["sha256"]),
        trust_status="disabled",
        trusted_at=rec.get("trusted_at"),
    )


@router.post(
    "/plugins/{plugin_id}/self-test",
    response_model=PluginSelfTestResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def self_test_custom_plugin(
    plugin_id: str,
    request: Request,
    timeout_seconds: float = Query(default=5.0, ge=0.5, le=30.0),
) -> PluginSelfTestResponse:
    """Execute a smoke self-test inside the isolated subprocess sandbox (zero-trust enforced)."""
    from models.plugin_sandbox import (  # noqa: PLC0415
        run_in_subprocess_sandbox,
        verify_plugin_bytes_for_execution,
    )
    from models.plugin_sdk import PluginASTAuditor  # noqa: PLC0415

    _require_plugin_scan_access(request)
    entry, fpath = await _find_plugin_entry(plugin_id)
    pid = str(entry["plugin_id"])
    storage = await get_storage()
    trust_map = await storage.sqlite.list_plugin_trust()
    raw_bytes = await asyncio.to_thread(fpath.read_bytes)
    allowed, t_status, _sha, err_code = verify_plugin_bytes_for_execution(
        pid, raw_bytes, trust_map
    )
    if not allowed:
        return PluginSelfTestResponse(
            ok=False,
            plugin_id=pid,
            trust_status=t_status,
            error_code=err_code,
            error=f"Plugin execution blocked ({err_code}). Verify and trust before running.",
        )

    src = raw_bytes.decode("utf-8-sig")
    audit = PluginASTAuditor().audit_source(src, filename=fpath.name)
    if not audit.passed or not audit.plugin_class_name:
        return PluginSelfTestResponse(
            ok=False,
            plugin_id=pid,
            trust_status=t_status,
            error_code="PLUGIN_AUDIT_FAILED",
            error=audit.first_error or "AST audit failed.",
        )
    res = await asyncio.to_thread(
        run_in_subprocess_sandbox,
        code=src,
        mode="self_test",
        class_name=audit.plugin_class_name,
        timeout_seconds=timeout_seconds,
    )
    return PluginSelfTestResponse(
        ok=res.ok,
        plugin_id=pid,
        trust_status=t_status,
        timed_out=res.timed_out,
        killed_pid=res.killed_pid,
        elapsed_ms=res.elapsed_ms,
        error=res.error,
        error_code="PLUGIN_TIMEOUT" if res.timed_out else (None if res.ok else "PLUGIN_ERROR"),
        output=res.output,
    )


__all__ = [
    "CustomPluginRecord",
    "CustomPluginScanResponse",
    "PluginSelfTestResponse",
    "PluginTrustActionResponse",
    "_require_plugin_scan_access",
    "router",
]
