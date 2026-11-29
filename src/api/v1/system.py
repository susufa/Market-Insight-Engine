"""
api/v1/system.py
~~~~~~~~~~~~~~~~
System health, status, and configuration endpoints.

GET /api/v1/system/health   – liveness probe
GET /api/v1/system/info     – runtime info (version, paths, settings summary)
"""

from __future__ import annotations

import platform
import sys
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from api.auth import is_bearer_token_valid, require_auth, require_read_auth_if_configured
from api.rate_limit import rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from config import get_settings
from core.provider_config import (
    ProviderConfigPublicView,
    ProviderConfigUpdateRequest,
    get_public_provider_config,
    save_provider_config,
    summarize_configured_providers,
)
from core.version import APP_VERSION, STEP_VERSION

router = APIRouter(prefix="/system", tags=["System"])


class HealthResponse(BaseModel):
    status: str
    timestamp: datetime
    version: str
    step: str


class SystemInfoResponse(BaseModel):
    version: str
    step: str
    env: str
    python_version: str
    platform: str
    data_root: str
    gpu_enabled: bool
    max_worker_threads: int


class AuthStatusResponse(BaseModel):
    auth_required: bool
    read_auth_required: bool
    authenticated: bool


@router.get("/health", response_model=HealthResponse, dependencies=[Depends(rate_limit_read)])
async def health() -> HealthResponse:
    """Liveness probe – returns 200 when the service is running."""
    return HealthResponse(
        status="ok",
        timestamp=datetime.now(UTC),
        version=APP_VERSION,
        step=STEP_VERSION,
    )


@router.get(
    "/auth-status",
    response_model=AuthStatusResponse,
    dependencies=[Depends(rate_limit_read)],
)
async def auth_status(request: Request) -> AuthStatusResponse:
    """Check whether Bearer token credentials are valid without disclosing secrets."""
    s = get_settings()
    return AuthStatusResponse(
        auth_required=True,
        read_auth_required=s.effective_auth_require_for_reads,
        authenticated=is_bearer_token_valid(request.headers.get("authorization"), s),
    )


@router.get(
    "/info",
    response_model=SystemInfoResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def system_info() -> SystemInfoResponse:
    """Return current runtime configuration summary."""
    s = get_settings()
    return SystemInfoResponse(
        version=APP_VERSION,
        step=STEP_VERSION,
        env=s.env,
        python_version=f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        platform=platform.system(),
        data_root=s.data_root.name,
        gpu_enabled=s.enable_gpu,
        max_worker_threads=s.max_worker_threads,
    )


class SystemOverviewResponse(BaseModel):
    cached_securities_count: int
    covered_symbols_count: int
    latest_bar_date: str | None = None
    watchlist_count: int
    providers: dict[str, dict[str, Any]]


@router.get(
    "/provider-config",
    response_model=ProviderConfigPublicView,
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_provider_config() -> ProviderConfigPublicView:
    """Return masked data-source credentials and network settings."""
    return get_public_provider_config(get_settings())


@router.put(
    "/provider-config",
    response_model=ProviderConfigPublicView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def update_provider_config(req: ProviderConfigUpdateRequest) -> ProviderConfigPublicView:
    """Persist data-source credentials and network settings without disclosing raw tokens."""
    return save_provider_config(req, get_settings())


@router.get(
    "/overview",
    response_model=SystemOverviewResponse,
    dependencies=[Depends(rate_limit_read), Depends(require_read_auth_if_configured)],
)
async def system_overview() -> SystemOverviewResponse:
    """Return lightweight local database counts, coverage horizon, and provider summary."""
    storage = await get_storage()
    overview = await storage.sqlite.get_storage_overview()
    providers = summarize_configured_providers(get_settings())
    return SystemOverviewResponse(
        cached_securities_count=int(overview["cached_securities_count"]),
        covered_symbols_count=int(overview["covered_symbols_count"]),
        latest_bar_date=overview["latest_bar_date"],
        watchlist_count=int(overview["watchlist_count"]),
        providers=providers,
    )
