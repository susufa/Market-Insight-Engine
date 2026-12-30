"""
src/core/fx_service.py
~~~~~~~~~~~~~~~~~~~~~~
Lightweight 6-currency reference FX cache service (`CNY`, `USD`, `HKD`, `TWD`, `JPY`, `KRW`)
with 4-tier failover chain:
1. Primary live: Yahoo Finance spot pairs (`USDCNY=X` .. `USDKRW=X`)
2. Secondary live: Open Exchange Rates free public API (`open.er-api.com/v6/latest/USD`)
3. Local persistent disk cache (`data_root/fx_rates_cache.json`, TTL default 6h)
4. Built-in static offline reference fallback (100% available without network)
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from config import get_settings
from core.network_proxy import resolve_httpx_proxy_kwargs, send_with_pinned_ssrf_guard
from core.security import restrict_local_owner_acl
from core.version import APP_VERSION

logger = logging.getLogger("core.fx_service")

SUPPORTED_FX_CURRENCIES: tuple[str, ...] = ("CNY", "USD", "HKD", "TWD", "JPY", "KRW")
_NON_USD_FX_CURRENCIES: tuple[str, ...] = ("CNY", "HKD", "TWD", "JPY", "KRW")

STATIC_FALLBACK_RATES_PER_USD: dict[str, float] = {
    "USD": 1.0,
    "CNY": 7.25,
    "HKD": 7.78,
    "TWD": 32.45,
    "JPY": 150.5,
    "KRW": 1395.0,
}

OPEN_ER_API_URL = "https://open.er-api.com/v6/latest/USD"


@dataclass(frozen=True, slots=True)
class FxRatesSnapshot:
    base: str
    rates_per_usd: dict[str, float]
    rates_to_cny: dict[str, float]
    as_of: str
    source: str
    is_fallback: bool


def compute_rates_to_cny(rates_per_usd: dict[str, float]) -> dict[str, float]:
    """Compute value of 1 unit of each currency denominated in CNY."""
    cny_per_usd = float(rates_per_usd.get("CNY") or 0.0)
    if cny_per_usd <= 0:
        raise ValueError("Invalid CNY/USD reference rate.")
    out: dict[str, float] = {}
    for cur in SUPPORTED_FX_CURRENCIES:
        val = float(rates_per_usd.get(cur) or 0.0)
        if val <= 0:
            raise ValueError(f"Missing positive USD rate for currency {cur!r}")
        out[cur] = 1.0 if cur == "CNY" else round(cny_per_usd / val, 6)
    return out


def convert_currency(
    amount: float,
    from_currency: str,
    to_currency: str,
    rates_per_usd: dict[str, float],
) -> float:
    """Bidirectional currency conversion across the 6 supported currencies via USD pivot."""
    src = str(from_currency or "").strip().upper()
    dst = str(to_currency or "").strip().upper()
    if src not in rates_per_usd or dst not in rates_per_usd:
        raise ValueError(f"Unsupported currency conversion: {src!r} -> {dst!r}")
    src_rate = float(rates_per_usd[src])
    dst_rate = float(rates_per_usd[dst])
    if src_rate <= 0 or dst_rate <= 0:
        raise ValueError("Reference exchange rates must be strictly positive.")
    if src == dst:
        return float(amount)
    return (float(amount) / src_rate) * dst_rate


def _normalize_rates_dict(raw: dict[str, Any] | None) -> dict[str, float] | None:
    if not isinstance(raw, dict):
        return None
    normalized: dict[str, float] = {"USD": 1.0}
    for cur in _NON_USD_FX_CURRENCIES:
        val_raw = raw.get(cur)
        try:
            val = float(val_raw)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return None
        if val <= 0:
            return None
        normalized[cur] = round(val, 6)
    return normalized


class FxRateService:
    """Cached multi-currency reference rate manager with 4-tier failover."""

    def __init__(
        self,
        cache_path: Path | None = None,
        *,
        ttl_seconds: float = 21600.0,
        proxy_url: str | None = None,
    ) -> None:
        self._cache_path = cache_path
        self._ttl_seconds = max(60.0, float(ttl_seconds))
        self._proxy_url = (proxy_url or "").strip() or None
        self._mem_snapshot: FxRatesSnapshot | None = None
        self._mem_fetched_mono: float = 0.0
        self._lock = asyncio.Lock()

    def _resolved_cache_path(self) -> Path:
        if self._cache_path is not None:
            return self._cache_path
        cfg = get_settings()
        return (cfg.data_root / "fx_rates_cache.json").resolve()

    def _read_disk_cache(self) -> tuple[FxRatesSnapshot, datetime] | None:
        path = self._resolved_cache_path()
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            rates = _normalize_rates_dict(raw.get("rates_per_usd"))
            as_of_raw = str(raw.get("as_of") or "").strip()
            if not rates or not as_of_raw:
                return None
            parsed_dt = datetime.fromisoformat(as_of_raw.replace("Z", "+00:00"))
            if parsed_dt.tzinfo is None:
                parsed_dt = parsed_dt.replace(tzinfo=UTC)
            snap = FxRatesSnapshot(
                base="USD",
                rates_per_usd=rates,
                rates_to_cny=compute_rates_to_cny(rates),
                as_of=parsed_dt.astimezone(UTC).isoformat(),
                source=str(raw.get("source") or "local_cache"),
                is_fallback=bool(raw.get("is_fallback", False)),
            )
            return snap, parsed_dt.astimezone(UTC)
        except Exception as exc:
            logger.debug("Failed to read FX disk cache (%s): %s", path, exc)
            return None

    def _write_disk_cache(self, snap: FxRatesSnapshot) -> None:
        path = self._resolved_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        restrict_local_owner_acl(path.parent, recursive=False)
        fd, raw_tmp = tempfile.mkstemp(prefix=".fx_cache_", suffix=".tmp", dir=str(path.parent))
        os.close(fd)
        tmp_path = Path(raw_tmp)
        try:
            payload = {
                "base": snap.base,
                "rates_per_usd": snap.rates_per_usd,
                "rates_to_cny": snap.rates_to_cny,
                "as_of": snap.as_of,
                "source": snap.source,
                "is_fallback": snap.is_fallback,
            }
            with open(tmp_path, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, path)
            restrict_local_owner_acl(path, recursive=False)
        finally:
            if tmp_path.exists():
                with contextlib.suppress(OSError):
                    tmp_path.unlink()

    async def _fetch_from_yahoo(self, proxy_url: str | None) -> dict[str, float] | None:
        try:
            from acquisition.providers.yahoo_provider import YahooFinanceProvider  # noqa: PLC0415

            provider = YahooFinanceProvider(
                max_retries=1,
                request_timeout=12.0,
                proxy_url=proxy_url or self._proxy_url,
            )
            raw = await provider.fetch_fx_spots()
            return _normalize_rates_dict(raw)
        except Exception as exc:
            logger.warning("Yahoo FX reference fetch failed: %s", exc)
            return None

    async def _fetch_from_open_er_api(self, proxy_url: str | None) -> dict[str, float] | None:
        eff_proxy = proxy_url or self._proxy_url
        client_kwargs: dict[str, Any] = {
            "timeout": 10.0,
            "headers": {"User-Agent": f"MarketInsightEngine/{APP_VERSION}"},
            "follow_redirects": True,
            **resolve_httpx_proxy_kwargs(OPEN_ER_API_URL, eff_proxy),
        }
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await send_with_pinned_ssrf_guard(
                    "GET",
                    OPEN_ER_API_URL,
                    client=client,
                    configured_proxy=eff_proxy,
                    timeout_seconds=10.0,
                )
                resp.raise_for_status()
                body = resp.json()
            if isinstance(body, dict):
                return _normalize_rates_dict(body.get("rates"))
        except Exception as exc:
            logger.warning("open.er-api.com FX fetch failed: %s", exc)
        return None

    async def get_rates(
        self,
        *,
        force_refresh: bool = False,
        proxy_url: str | None = None,
    ) -> FxRatesSnapshot:
        """
        Return 6-currency FX reference snapshot following strict 4-tier failover:
        Fresh Cache -> Yahoo -> open.er-api.com -> Stale Disk Cache -> Static Offline Fallback.
        """
        async with self._lock:
            now_mono = asyncio.get_running_loop().time()
            if (
                not force_refresh
                and self._mem_snapshot is not None
                and (now_mono - self._mem_fetched_mono) < self._ttl_seconds
            ):
                return self._mem_snapshot

            disk_entry = self._read_disk_cache()
            if not force_refresh and disk_entry is not None:
                disk_snap, disk_ts = disk_entry
                age_sec = (datetime.now(UTC) - disk_ts).total_seconds()
                if 0 <= age_sec < self._ttl_seconds:
                    self._mem_snapshot = disk_snap
                    self._mem_fetched_mono = now_mono
                    return disk_snap

            # Tier 1: Yahoo Finance spot FX
            yahoo_rates = await self._fetch_from_yahoo(proxy_url)
            if yahoo_rates:
                snap = FxRatesSnapshot(
                    base="USD",
                    rates_per_usd=yahoo_rates,
                    rates_to_cny=compute_rates_to_cny(yahoo_rates),
                    as_of=datetime.now(UTC).isoformat(),
                    source="yahoo",
                    is_fallback=False,
                )
                with contextlib.suppress(Exception):
                    self._write_disk_cache(snap)
                self._mem_snapshot = snap
                self._mem_fetched_mono = now_mono
                return snap

            # Tier 2: open.er-api.com
            er_rates = await self._fetch_from_open_er_api(proxy_url)
            if er_rates:
                snap = FxRatesSnapshot(
                    base="USD",
                    rates_per_usd=er_rates,
                    rates_to_cny=compute_rates_to_cny(er_rates),
                    as_of=datetime.now(UTC).isoformat(),
                    source="open_er_api",
                    is_fallback=False,
                )
                with contextlib.suppress(Exception):
                    self._write_disk_cache(snap)
                self._mem_snapshot = snap
                self._mem_fetched_mono = now_mono
                return snap

            # Tier 3: Stale local disk cache
            if disk_entry is not None:
                stale_snap, _ = disk_entry
                fallback_stale = FxRatesSnapshot(
                    base="USD",
                    rates_per_usd=stale_snap.rates_per_usd,
                    rates_to_cny=stale_snap.rates_to_cny,
                    as_of=stale_snap.as_of,
                    source="local_cache",
                    is_fallback=True,
                )
                self._mem_snapshot = fallback_stale
                self._mem_fetched_mono = now_mono
                return fallback_stale

            # Tier 4: Static offline built-in reference fallback
            static_rates = dict(STATIC_FALLBACK_RATES_PER_USD)
            static_snap = FxRatesSnapshot(
                base="USD",
                rates_per_usd=static_rates,
                rates_to_cny=compute_rates_to_cny(static_rates),
                as_of=datetime.now(UTC).isoformat(),
                source="static_fallback",
                is_fallback=True,
            )
            self._mem_snapshot = static_snap
            self._mem_fetched_mono = now_mono
            return static_snap


_DEFAULT_FX_SERVICE: FxRateService | None = None


def get_fx_service() -> FxRateService:
    global _DEFAULT_FX_SERVICE
    if _DEFAULT_FX_SERVICE is None:
        _DEFAULT_FX_SERVICE = FxRateService()
    return _DEFAULT_FX_SERVICE
