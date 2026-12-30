"""
src/api/v1/system_providers.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Provider credentials, circuit-breaker health telemetry, reset, and per-market routing.
Uses canonical compatibility helpers from `core.market_profile` and surfaces reload warnings.
"""

from __future__ import annotations

import logging
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field

import api.v1.market as market_api
from acquisition.providers.health import get_provider_health_tracker
from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.system_auth import get_audit_actor
from core.audit_log import record_audit_event
from core.market_profile import (
    DEFAULT_MARKET_ROUTING as _CANONICAL_ROUTING,
)
from core.market_profile import (
    KNOWN_PROVIDER_IDS,
    SUPPORTED_ROUTING_MARKETS,
    is_provider_compatible_with_market,
)
from core.metrics import get_metrics_registry
from core.provider_config import (
    AcquisitionGovernanceUpdate,
    ProviderConfigPublicView,
    ProviderConfigUpdateRequest,
    get_public_provider_config,
    load_provider_secrets,
    save_provider_config,
)
from storage.read_cache import CACHE_PREFIX_OVERVIEW

logger = logging.getLogger(__name__)

router = APIRouter()

_KNOWN_PROVIDERS = KNOWN_PROVIDER_IDS
_ALLOWED_MARKETS = SUPPORTED_ROUTING_MARKETS


def _facade_settings() -> Any:
    from api.v1 import system as sys_facade  # noqa: PLC0415

    return sys_facade.get_settings()


class ProviderHealthItem(BaseModel):
    provider_id: str
    configured: bool = True
    enabled: bool = True
    circuit_state: Literal["closed", "open", "half_open"] = "closed"
    cooldown_remaining_seconds: float = 0.0
    success_count: int = 0
    failure_count: int = 0
    consecutive_failures: int = 0
    success_rate_pct: float = 100.0
    avg_latency_ms: float = 0.0
    last_error: str = ""
    last_success_at: str | None = None
    last_failure_at: str | None = None


class ProviderHealthResponse(BaseModel):
    providers: list[ProviderHealthItem] = Field(default_factory=list)
    market_routing: dict[str, list[str]] = Field(default_factory=dict)


class ProviderRoutingUpdateRequest(BaseModel):
    market_routing: dict[str, list[str]] = Field(..., min_length=1)


class ProviderRoutingResponse(BaseModel):
    market_routing: dict[str, list[str]]
    updated_at: str | None = None
    reload_warning: str | None = None


def _provider_flags(settings: Any) -> dict[str, tuple[bool, bool]]:
    secrets = load_provider_secrets(settings)
    return {
        "baostock": (bool(secrets.baostock.enabled), True),
        "akshare": (bool(secrets.akshare.enabled), True),
        "yahoo": (bool(secrets.yahoo.enabled), True),
        "stooq": (True, True),
        "tushare": (bool(secrets.tushare.enabled), bool(secrets.tushare.token)),
        "custom": (
            bool(secrets.custom.enabled),
            bool(secrets.custom.url_template or secrets.custom.base_url),
        ),
    }


def _get_effective_market_routing(settings: Any) -> dict[str, list[str]]:
    secrets = load_provider_secrets(settings)
    configured = secrets.governance.market_routing or {}
    return {
        mkt: list(configured.get(mkt, _CANONICAL_ROUTING[mkt]))
        for mkt in _ALLOWED_MARKETS
    }


def _try_reload_providers() -> str | None:
    """Hot-reload active task manager providers, logging & counting failures."""
    try:
        import api.v1.acquisition as acq_api  # noqa: PLC0415

        acq_api.reload_task_manager_providers()
        return None
    except Exception as exc:
        get_metrics_registry().inc_counter("provider.reload_failures", 1)
        logger.warning(
            "Provider hot-reload failed after config update: %s",
            exc,
            exc_info=True,
        )
        return f"Provider hot-reload failed: {type(exc).__name__}"


@router.get(
    "/provider-config",
    response_model=ProviderConfigPublicView,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
def get_provider_config() -> ProviderConfigPublicView:
    """Return masked data-source credentials and network settings."""
    return get_public_provider_config(_facade_settings())


@router.put(
    "/provider-config",
    response_model=ProviderConfigPublicView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_provider_config(
    req: ProviderConfigUpdateRequest,
    response: Response,
    actor: tuple[str, str] = Depends(get_audit_actor),
) -> ProviderConfigPublicView:
    """Persist data-source credentials and network settings without disclosing raw tokens."""
    updated = save_provider_config(req, _facade_settings())
    if market_api._storage_engine is not None:
        market_api._storage_engine.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        actor_ip, client_ua = actor
        await record_audit_event(
            market_api._storage_engine.sqlite,
            action="secret.update",
            target="provider_config",
            actor_ip=actor_ip,
            client_info=client_ua,
            status="success",
            detail={"sections": sorted(req.model_dump(exclude_none=True).keys())},
        )
    reload_warning = _try_reload_providers()
    if reload_warning:
        response.headers["X-MIE-Reload-Warning"] = reload_warning
    return updated


@router.get(
    "/providers/health",
    response_model=ProviderHealthResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
def get_providers_health() -> ProviderHealthResponse:
    """Return real-time circuit-breaker health telemetry and per-market routing priority."""
    settings = _facade_settings()
    flags = _provider_flags(settings)
    tracker = get_provider_health_tracker()
    snaps = tracker.snapshot(list(_KNOWN_PROVIDERS))
    items = [
        ProviderHealthItem(
            **s,
            enabled=flags.get(str(s["provider_id"]), (True, True))[0],
            configured=flags.get(str(s["provider_id"]), (True, True))[1],
        )
        for s in snaps
    ]
    return ProviderHealthResponse(
        providers=items,
        market_routing=_get_effective_market_routing(settings),
    )


@router.post(
    "/providers/{provider_name}/reset-circuit",
    response_model=ProviderHealthItem,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def reset_provider_circuit(provider_name: str) -> ProviderHealthItem:
    """Manually clear consecutive failures and close an open circuit breaker."""
    pid = provider_name.strip().lower()
    if pid not in _KNOWN_PROVIDERS:
        raise HTTPException(
            status_code=404,
            detail=f"Unknown provider '{provider_name}'.",
        )
    snap = get_provider_health_tracker().reset_circuit(pid)
    enabled, configured = _provider_flags(_facade_settings()).get(pid, (True, True))
    return ProviderHealthItem(**snap, enabled=enabled, configured=configured)


@router.put(
    "/providers/routing",
    response_model=ProviderRoutingResponse,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
def update_providers_routing(req: ProviderRoutingUpdateRequest) -> ProviderRoutingResponse:
    """Persist per-market failover priority while enforcing market-provider compatibility."""
    settings = _facade_settings()
    merged = _get_effective_market_routing(settings)
    for raw_mkt, raw_order in req.market_routing.items():
        mkt = str(raw_mkt).strip().upper()
        if mkt not in _ALLOWED_MARKETS:
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported market '{raw_mkt}'. Allowed: {', '.join(_ALLOWED_MARKETS)}.",
            )
        cleaned: list[str] = []
        seen: set[str] = set()
        for entry in raw_order:
            pid = str(entry).strip().lower()
            if not pid or pid not in _KNOWN_PROVIDERS:
                raise HTTPException(
                    status_code=422,
                    detail=f"Unknown provider '{entry}' in routing for {mkt}.",
                )
            if not is_provider_compatible_with_market(mkt, pid):
                continue
            if pid not in seen:
                seen.add(pid)
                cleaned.append(pid)
        if not cleaned:
            raise HTTPException(
                status_code=422,
                detail=(
                    f"Routing list for market '{mkt}' cannot be empty "
                    "after compatibility filtering."
                ),
            )
        merged[mkt] = cleaned

    updated = save_provider_config(
        ProviderConfigUpdateRequest(
            governance=AcquisitionGovernanceUpdate(market_routing=merged)
        ),
        settings,
    )
    if market_api._storage_engine is not None:
        market_api._storage_engine.sqlite.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
    reload_warning = _try_reload_providers()
    return ProviderRoutingResponse(
        market_routing=updated.governance.market_routing,
        updated_at=updated.updated_at,
        reload_warning=reload_warning,
    )
