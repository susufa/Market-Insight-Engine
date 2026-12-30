"""
src/api/v1/acquisition_providers.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Provider connectivity probing and lightweight SQLite metadata sync endpoints.
"""

from __future__ import annotations

import asyncio
import logging
import ssl
import time
from datetime import UTC, datetime
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from acquisition.factory import resolve_effective_proxy
from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.providers.baostock_provider import BaoStockProvider
from acquisition.providers.yahoo_provider import YahooFinanceProvider
from api.auth import require_auth
from api.rate_limit import rate_limit_read, rate_limit_write
from config import get_settings
from core.entities import AdjustmentEvent, Market
from core.exceptions import (
    DataSourceRateLimitError,
    DataSourceSSLError,
    DataSourceUnavailableError,
    ErrorCode,
    InvalidRequestError,
)
from core.network_proxy import send_with_pinned_ssrf_guard
from core.provider_config import load_provider_secrets, validate_external_api_url
from core.security import parse_iso_date, validate_symbol
from core.version import APP_VERSION

logger = logging.getLogger("AcquisitionAPI")

router = APIRouter()


class ProviderTestRequest(BaseModel):
    provider_id: str = Field(
        "akshare",
        description="Target provider identifier: akshare, tushare, or custom",
    )
    base_url: str | None = Field(
        None,
        description="Optional HTTPS URL override for custom/tushare probe (SSRF validated)",
    )
    timeout_seconds: float = Field(5.0, ge=0.5, le=30.0)


class ProviderTestResponse(BaseModel):
    provider_id: str
    ok: bool
    latency_ms: float | None = None
    error_code: str | None = None
    detail: str
    checked_at: str


class MetadataSyncRequest(BaseModel):
    target: Literal["securities", "trading_calendar", "sectors", "adjustments"]
    market: Market = Market.CN_A
    symbol: str | None = Field(
        default=None,
        description="Required canonical symbol when target='adjustments'.",
    )
    records: list[dict[str, Any]] = Field(
        default_factory=list,
        max_length=5000,
        description="Optional structured records for calendar/sector/adjustment sync.",
    )


class MetadataSyncResponse(BaseModel):
    target: str
    synced_count: int
    source: str
    synced_at: datetime


def _classify_probe_exception(exc: Exception) -> tuple[str, str]:
    """Map upstream network/SSL/rate-limit exceptions to safe ErrorCode & public message."""
    if isinstance(exc, (DataSourceSSLError, ssl.SSLError)):
        return (
            ErrorCode.DATA_SOURCE_SSL_ERROR.value,
            "TLS/SSL certificate verification failed during connectivity probe.",
        )
    cause = exc.__cause__
    context = exc.__context__
    if isinstance(cause, ssl.SSLError) or isinstance(context, ssl.SSLError):
        return (
            ErrorCode.DATA_SOURCE_SSL_ERROR.value,
            "TLS/SSL certificate verification failed during connectivity probe.",
        )
    exc_text = f"{type(exc).__name__} {exc}".lower()
    if "ssl" in exc_text or "certificate" in exc_text or "tls" in exc_text:
        return (
            ErrorCode.DATA_SOURCE_SSL_ERROR.value,
            "TLS/SSL certificate verification failed during connectivity probe.",
        )
    if isinstance(exc, DataSourceRateLimitError):
        return (
            ErrorCode.DATA_SOURCE_RATE_LIMITED.value,
            "Upstream data provider rate-limited the probe request.",
        )
    if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code == 429:
        return (
            ErrorCode.DATA_SOURCE_RATE_LIMITED.value,
            "Upstream data provider returned HTTP 429 (rate limited).",
        )
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return (
            ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            "Connectivity probe timed out waiting for upstream response.",
        )
    if isinstance(exc, DataSourceUnavailableError):
        return (
            ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            "Upstream data provider is currently unavailable.",
        )
    return (
        ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
        "Upstream data provider connectivity probe failed.",
    )


def _url_origin(url: str | None) -> tuple[str, str, int] | None:
    clean = str(url or "").strip()
    if not clean:
        return None
    try:
        parsed = urlsplit(clean)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip("[]").strip(".").lower()
    if not scheme or not host:
        return None
    default_port = 443 if scheme == "https" else 80 if scheme == "http" else 0
    return (scheme, host, int(parsed.port or default_port))


async def _facade_task_manager() -> Any:
    from api.v1 import acquisition as acq_facade  # noqa: PLC0415

    return await acq_facade.get_task_manager()


@router.get(
    "/providers/health",
    summary="Probe connectivity of all registered data providers",
    dependencies=[Depends(rate_limit_read)],
)
async def get_providers_health() -> dict[str, Any]:
    manager = await _facade_task_manager()
    results = {}
    for pid in manager.service.registry.list_providers():
        p = manager.service.registry.get_provider(pid)
        try:
            ok = await p.check_health()
            results[pid] = {"status": "UP" if ok else "DOWN"}
        except Exception as e:
            logger.warning("Provider health check failed for %s: %s", pid, e)
            results[pid] = {"status": "ERROR", "detail": "Provider health check failed."}
    return {"providers": results}


@router.post(
    "/providers/test",
    response_model=ProviderTestResponse,
    summary="Actively test connectivity to a configured data provider",
    dependencies=[Depends(rate_limit_write)],
)
async def test_provider_connectivity(req: ProviderTestRequest) -> ProviderTestResponse:
    """Probe AKShare, BaoStock, Yahoo, Tushare, or custom HTTPS URL with SSRF & SSL mapping."""
    pid = req.provider_id.strip().lower()
    if pid not in {"akshare", "baostock", "yahoo", "tushare", "custom"}:
        raise InvalidRequestError(
            "Unsupported provider_id. "
            "Must be one of ['akshare', 'baostock', 'yahoo', 'tushare', 'custom']."
        )

    settings = get_settings()
    secrets = load_provider_secrets(settings)
    checked_at = datetime.now(UTC).isoformat()

    if pid in ("akshare", "baostock", "yahoo"):
        if pid == "akshare":
            provider: AKShareProvider | BaoStockProvider | YahooFinanceProvider = AKShareProvider()
            label = "AKShare"
        elif pid == "baostock":
            provider = BaoStockProvider()
            label = "BaoStock"
        else:
            provider = YahooFinanceProvider(
                proxy_url=resolve_effective_proxy(settings, secrets)
            )
            label = "Yahoo Finance"
        started = time.perf_counter()
        try:
            healthy = await asyncio.wait_for(
                provider.check_health(), timeout=req.timeout_seconds
            )
        except Exception as exc:
            err_code, detail = _classify_probe_exception(exc)
            logger.warning("%s connectivity test raised error (%s)", label, type(exc).__name__)
            return ProviderTestResponse(
                provider_id=pid,
                ok=False,
                latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
                error_code=err_code,
                detail=detail,
                checked_at=checked_at,
            )

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        if healthy:
            return ProviderTestResponse(
                provider_id=pid,
                ok=True,
                latency_ms=latency_ms,
                error_code=None,
                detail=f"{label} upstream reachable.",
                checked_at=checked_at,
            )
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            detail=f"{label} upstream health probe returned unhealthy.",
            checked_at=checked_at,
        )

    if pid == "tushare":
        default_ts_url = "https://api.tushare.pro"
        target_raw = req.base_url if req.base_url is not None else default_ts_url
        target_url = validate_external_api_url(target_raw)
        if req.base_url is not None and _url_origin(target_url) != _url_origin(default_ts_url):
            raise InvalidRequestError(
                "Cross-origin base_url override is forbidden when probing with "
                "stored Tushare token."
            )
        if not secrets.tushare.token:
            return ProviderTestResponse(
                provider_id=pid,
                ok=False,
                latency_ms=None,
                error_code=ErrorCode.INVALID_REQUEST.value,
                detail="Tushare token is not configured.",
                checked_at=checked_at,
            )
    else:
        target_raw_opt = req.base_url if req.base_url is not None else secrets.custom.base_url
        if not target_raw_opt:
            raise InvalidRequestError("Custom provider base_url is required.")
        target_url = validate_external_api_url(target_raw_opt)
        if (
            req.base_url is not None
            and secrets.custom.token
            and _url_origin(target_url) != _url_origin(secrets.custom.base_url)
        ):
            raise InvalidRequestError(
                "Cross-origin base_url override is forbidden when probing with stored custom token."
            )

    verify_target: bool | str = secrets.network.ca_bundle_path or True
    proxy_target = secrets.network.https_proxy or secrets.network.http_proxy
    headers: dict[str, str] = {"User-Agent": f"MarketInsightEngine-Probe/{APP_VERSION}"}
    if pid == "custom" and secrets.custom.token:
        headers["Authorization"] = f"Bearer {secrets.custom.token}"

    started = time.perf_counter()
    try:
        if verify_target is True:
            if pid == "tushare":
                resp = await send_with_pinned_ssrf_guard(
                    "POST",
                    target_url,
                    json_body={
                        "api_name": "trade_cal",
                        "token": secrets.tushare.token,
                        "params": {"exchange": "SSE"},
                    },
                    headers=headers,
                    configured_proxy=proxy_target,
                    timeout_seconds=req.timeout_seconds,
                    max_redirects=0,
                )
            else:
                resp = await send_with_pinned_ssrf_guard(
                    "GET",
                    target_url,
                    headers=headers,
                    configured_proxy=proxy_target,
                    timeout_seconds=req.timeout_seconds,
                    max_redirects=0,
                )
        else:
            client_kwargs: dict[str, Any] = {
                "timeout": req.timeout_seconds,
                "follow_redirects": False,
                "verify": verify_target,
            }
            if proxy_target:
                client_kwargs["proxy"] = proxy_target
            async with httpx.AsyncClient(**client_kwargs) as client:
                if pid == "tushare":
                    resp = await send_with_pinned_ssrf_guard(
                        "POST",
                        target_url,
                        json_body={
                            "api_name": "trade_cal",
                            "token": secrets.tushare.token,
                            "params": {"exchange": "SSE"},
                        },
                        headers=headers,
                        client=client,
                        timeout_seconds=req.timeout_seconds,
                        max_redirects=0,
                    )
                else:
                    resp = await send_with_pinned_ssrf_guard(
                        "GET",
                        target_url,
                        headers=headers,
                        client=client,
                        timeout_seconds=req.timeout_seconds,
                        max_redirects=0,
                    )
    except Exception as exc:
        err_code, detail = _classify_probe_exception(exc)
        logger.warning("Connectivity probe failed for %s (%s)", pid, type(exc).__name__)
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=round((time.perf_counter() - started) * 1000.0, 2),
            error_code=err_code,
            detail=detail,
            checked_at=checked_at,
        )

    latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
    if resp.status_code == 429:
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_RATE_LIMITED.value,
            detail="Upstream provider returned HTTP 429 (rate limited).",
            checked_at=checked_at,
        )
    if 300 <= resp.status_code < 400:
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            detail="Upstream provider returned an unfollowed HTTP redirect.",
            checked_at=checked_at,
        )
    if resp.status_code in (401, 403):
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.AUTH_INVALID_TOKEN.value,
            detail=f"Upstream rejected credentials with HTTP {resp.status_code}.",
            checked_at=checked_at,
        )
    if resp.status_code >= 400:
        return ProviderTestResponse(
            provider_id=pid,
            ok=False,
            latency_ms=latency_ms,
            error_code=ErrorCode.DATA_SOURCE_UNAVAILABLE.value,
            detail=f"Upstream provider responded with HTTP {resp.status_code}.",
            checked_at=checked_at,
        )

    return ProviderTestResponse(
        provider_id=pid,
        ok=True,
        latency_ms=latency_ms,
        error_code=None,
        detail=f"Upstream probe succeeded (HTTP {resp.status_code}).",
        checked_at=checked_at,
    )


@router.post(
    "/metadata/sync",
    response_model=MetadataSyncResponse,
    summary="Synchronize securities, trading calendar, sector constituents, or adjustment events",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def sync_metadata(req: MetadataSyncRequest) -> MetadataSyncResponse:
    """Trigger lightweight SQLite metadata synchronization for Step 10 tables."""
    manager = await _facade_task_manager()
    service = manager.service

    try:
        if req.target == "securities":
            result = await service.sync_securities(market=req.market)
        elif req.target == "trading_calendar":
            result = await service.sync_trading_calendar(
                market=req.market,
                entries=req.records if req.records else None,
            )
        elif req.target == "sectors":
            result = await service.sync_sector_constituents(req.records)
        else:
            if not req.symbol:
                raise InvalidRequestError("'symbol' is required when target='adjustments'.")
            clean_symbol = validate_symbol(req.symbol)
            events: list[AdjustmentEvent] = []
            for row in req.records:
                if not isinstance(row, dict) or "ex_date" not in row:
                    raise InvalidRequestError("Adjustment record requires 'ex_date'.")
                raw_dt = row["ex_date"]
                ex_dt = (
                    raw_dt
                    if isinstance(raw_dt, datetime)
                    else parse_iso_date(str(raw_dt).strip())
                )
                events.append(
                    AdjustmentEvent(
                        symbol=clean_symbol,
                        ex_date=ex_dt,
                        cash_dividend=float(row.get("cash_dividend", 0.0)),
                        bonus_ratio=float(row.get("bonus_ratio", 0.0)),
                        rights_ratio=float(row.get("rights_ratio", 0.0)),
                        rights_price=float(row.get("rights_price", 0.0)),
                        source_id=str(row.get("source_id", "manual_sync")),
                    )
                )
            result = await service.sync_adjustment_events(clean_symbol, events)
    except ValueError as exc:
        raise InvalidRequestError(str(exc)) from exc

    return MetadataSyncResponse(**result)
