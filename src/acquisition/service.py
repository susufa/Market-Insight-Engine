"""
src/acquisition/service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified Data Acquisition Service orchestrating:
1. Provider selection and failover routing
2. Raw data fetching (Single Responsibility)
3. Volume normalization and Bar validation (Single Responsibility)
4. Raw response gzip archival & SHA-256 provenance tracking
5. Atomic persistence to CompositeStorageEngine (Parquet + SQLite metadata)
"""

from __future__ import annotations

import gzip
import hashlib
import inspect
import logging
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from acquisition.base import (
    BaseProvider,
    RawProviderResponse,
    VolumeNormalizationSpec,
)
from acquisition.catalog_seed import (
    clean_security_display_name,
    get_builtin_seed_map,
    is_placeholder_security_name,
)
from acquisition.normalizer import BarNormalizer
from acquisition.registry import ProviderRegistry
from config import get_settings
from core.entities import (
    AdjustmentEvent,
    Market,
    MarketBar,
    RawResponseArchive,
    Timeframe,
)
from core.exceptions import (
    DataQualityError,
    DataSourceUnavailableError,
    InvalidRequestError,
    StorageError,
)
from core.market_profile import (
    check_index_price_plausibility,
    infer_listing_region,
    is_index_symbol,
)
from core.security import resolve_safe_path, sanitize_path_component, validate_symbol
from quality.calendar import TradingCalendar
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import infer_market_from_symbol as infer_market_from_symbol

logger = logging.getLogger("AcquisitionService")


class AcquisitionService:
    """
    Coordinates end-to-end data acquisition pipelines between external providers
    and internal storage engines while upholding provenance and normalization contracts.
    """

    def __init__(
        self,
        registry: ProviderRegistry,
        storage: CompositeStorageEngine,
        raw_storage_dir: Path | None = None,
    ) -> None:
        self.registry = registry
        self.storage = storage
        self.raw_storage_dir = raw_storage_dir or (self.storage.data_root / "raw")

    async def acquire_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        provider_preference: str | None = None,
        save_to_storage: bool = True,
        deferred_write: bool = False,
        lane: str = "fast",
        provider_priority: list[str] | None = None,
        overwrite_existing: bool = False,
    ) -> tuple[list[MarketBar], VolumeNormalizationSpec, RawResponseArchive]:
        """
        Execute full acquisition pipeline for a single security symbol.
        """
        canonical_symbol = validate_symbol(symbol)
        market = infer_market_from_symbol(canonical_symbol)

        # 1. Resolve providers with channel governance priority
        providers_to_try: list[BaseProvider] = []
        if provider_preference and provider_preference != "auto":
            preferred = self.registry.get_provider(provider_preference)
            providers_to_try.append(preferred)
        else:
            region = infer_listing_region(canonical_symbol, market.value)
            priority_list = provider_priority
            if priority_list is None:
                acq_cfg = get_settings().acquisition
                base_prio = list(
                    acq_cfg.history_provider_priority
                    if lane == "history"
                    else acq_cfg.provider_priority
                )
                if region == "CN":
                    # Mainland CN equities & indices: BaoStock -> AKShare (Sina/EM) -> Yahoo
                    cn_default = ["baostock", "akshare", "yahoo"]
                    priority_list = cn_default + [p for p in base_prio if p not in cn_default]
                elif region in ("TW", "JP", "KR"):
                    # TW / JP / KR equities & indices: Yahoo only (+ mock if enabled)
                    priority_list = ["yahoo", "mock"]
                else:
                    # HK / US / ADRs / overseas indices: Yahoo <-> AKShare (never BaoStock)
                    intl_default = ["yahoo", "akshare"]
                    priority_list = intl_default + [
                        p for p in base_prio if p not in ("baostock", *intl_default)
                    ]
            if hasattr(self.registry, "order_providers_for_market"):
                market_providers = self.registry.order_providers_for_market(
                    market, preferred_order=priority_list
                )
            else:
                market_providers = self.registry.get_providers_for_market(market)
            if region in ("TW", "JP", "KR"):
                market_providers = [
                    p for p in market_providers if p.provider_id not in ("baostock", "akshare")
                ]
            elif region != "CN":
                market_providers = [p for p in market_providers if p.provider_id != "baostock"]
            if not market_providers:
                # Fallback to all providers if none registered specifically for market
                all_reg = [
                    self.registry.get_provider(pid) for pid in self.registry.list_providers()
                ]
                if region in ("TW", "JP", "KR"):
                    all_reg = [
                        p for p in all_reg if p.provider_id not in ("baostock", "akshare")
                    ]
                elif region != "CN":
                    all_reg = [p for p in all_reg if p.provider_id != "baostock"]
                providers_to_try = all_reg
            else:
                providers_to_try = market_providers

        if timeframe.is_intraday() and providers_to_try:
            tf_matched = [
                p
                for p in providers_to_try
                if timeframe in getattr(p, "supported_timeframes", [Timeframe.D1])
            ]
            if tf_matched:
                providers_to_try = tf_matched

        if not providers_to_try:
            raise DataSourceUnavailableError(
                "acquisition_service",
                f"No provider found for '{canonical_symbol}' in market '{market.value}'",
            )

        # 2. Fetch raw response with failover
        raw_resp: RawProviderResponse | None = None
        last_error: Exception | None = None
        provider_errors: list[str] = []

        for provider in providers_to_try:
            try:
                logger.info(
                    "Attempting raw bar fetch for %s via provider '%s'",
                    canonical_symbol,
                    provider.provider_id,
                )
                resp = await provider.fetch_raw_bars(
                    symbol=canonical_symbol,
                    timeframe=timeframe,
                    start=start,
                    end=end,
                )
                if resp.success:
                    raw_resp = resp
                    break
                reason = (
                    (resp.error_message or "").strip()
                    or f"{resp.source_interface or provider.provider_id} returned empty payload"
                )
                provider_errors.append(f"{provider.provider_id}: {reason}")
                logger.warning(
                    "Provider '%s' returned empty or unsuccessful response for %s: %s",
                    provider.provider_id,
                    canonical_symbol,
                    reason,
                )
            except Exception as exc:
                last_error = exc
                err_text = str(exc).strip() or type(exc).__name__
                provider_errors.append(f"{provider.provider_id}: {err_text}")
                logger.warning(
                    "Provider '%s' failed for %s: %s. Proceeding to failover if available.",
                    provider.provider_id,
                    canonical_symbol,
                    err_text,
                )

        if raw_resp is None:
            if provider_errors:
                err_msg = "; ".join(provider_errors)
            elif last_error:
                err_msg = str(last_error)
            else:
                err_msg = f"All providers failed or returned empty data for {canonical_symbol}"
            raise DataSourceUnavailableError("acquisition_service", err_msg)

        # 3. Bar Normalization & Raw Value Validation (Single Responsibility)
        bars, volume_spec = BarNormalizer.normalize_and_validate(
            raw_response=raw_resp,
            expected_symbol=canonical_symbol,
            start=start,
            end=end,
        )

        if is_index_symbol(canonical_symbol) and bars:
            sample_closes = [float(b.close) for b in bars[-5:]]
            if not check_index_price_plausibility(canonical_symbol, sample_closes):
                logger.warning(
                    "Index plausibility check rejected %s (recent closes=%s): "
                    "suspected equity/index collision.",
                    canonical_symbol,
                    [round(v, 4) for v in sample_closes],
                )
                raise DataQualityError(
                    canonical_symbol,
                    f"Index close price implausible ({[round(v, 2) for v in sample_closes[-3:]]}); "
                    "possible equity/index routing collision.",
                )

        # 4. Raw Response Archival & Hash Provenance
        archive_rec = await self._archive_raw_response(
            raw_resp=raw_resp,
            bars=bars,
            market=market,
            start=start,
            end=end,
        )

        # 5. Persist to CompositeStorageEngine (Sequential Write Queue in HDD mode)
        if save_to_storage and bars:
            effective_overwrite = overwrite_existing
            if not effective_overwrite and is_index_symbol(canonical_symbol):
                try:
                    existing_df = await self.storage.read_bars(
                        canonical_symbol,
                        timeframe,
                        bars[0].ts,
                        bars[-1].ts,
                    )
                    if hasattr(existing_df, "is_empty") and not existing_df.is_empty():
                        raw_closes = existing_df.tail(5)["close"].to_list()
                        recent_closes = [float(v) for v in raw_closes if v is not None]
                        if recent_closes and not check_index_price_plausibility(
                            canonical_symbol, recent_closes
                        ):
                            logger.warning(
                                "Existing local bars for index %s failed plausibility (%s); "
                                "forcing overwrite with validated fetch.",
                                canonical_symbol,
                                recent_closes,
                            )
                            effective_overwrite = True
                except Exception:
                    pass
            try:
                await self.storage.write_bars(
                    bars,
                    overwrite_existing=effective_overwrite,
                    deferred=deferred_write,
                )
                if not deferred_write:
                    sqlite_mgr = getattr(self.storage, "sqlite", None)
                    ensure_fn = getattr(sqlite_mgr, "ensure_security_placeholder", None)
                    if callable(ensure_fn):
                        res = ensure_fn(canonical_symbol, market)
                        if inspect.isawaitable(res):
                            await res
            except Exception as write_err:
                logger.error(
                    "Failed to commit bars for %s to storage: %s", canonical_symbol, write_err
                )
                raise StorageError(f"Could not persist bars to storage: {write_err}") from write_err

        return bars, volume_spec, archive_rec

    async def _archive_raw_response(
        self,
        raw_resp: RawProviderResponse,
        bars: list[MarketBar],
        market: Market,
        start: datetime,
        end: datetime,
    ) -> RawResponseArchive:
        """Compress raw response, compute dual SHA-256 hashes, and persist audit record."""
        payload_text = raw_resp.raw_payload_text or ""
        raw_hash = hashlib.sha256(payload_text.encode("utf-8")).hexdigest()
        norm_hash = (
            hashlib.sha256("|".join(b.checksum for b in bars).encode("utf-8")).hexdigest()
            if bars
            else "empty"
        )

        raw_payload_path_str = ""
        safe_symbol = validate_symbol(raw_resp.symbol)
        if payload_text and self.raw_storage_dir:
            safe_source = sanitize_path_component(raw_resp.source_id, field_name="source_id")
            safe_iface = sanitize_path_component(
                raw_resp.source_interface.replace(":", "_")
                .replace("/", "_")
                .replace("(", "_")
                .replace(")", ""),
                field_name="source_interface",
            )
            day_str = sanitize_path_component(
                raw_resp.request_ts.strftime("%Y%m%d"), field_name="day_str"
            )
            target_dir = resolve_safe_path(self.raw_storage_dir, safe_source, day_str)
            ts_ms = int(time.time() * 1000)
            gz_file = resolve_safe_path(target_dir, f"{safe_symbol}_{safe_iface}_{ts_ms}.json.gz")
            try:
                target_dir.mkdir(parents=True, exist_ok=True)

                with gzip.open(gz_file, "wt", encoding="utf-8") as gz:
                    gz.write(payload_text)

                raw_payload_path_str = str(gz_file)
            except Exception as gz_err:
                logger.warning("Could not persist compressed raw payload: %s", gz_err)

        archive = RawResponseArchive(
            provider_name=raw_resp.source_id,
            source_interface=raw_resp.source_interface,
            request_ts=raw_resp.request_ts,
            request_params={
                "symbol": raw_resp.symbol,
                "timeframe": raw_resp.timeframe.value,
                "start": start.strftime("%Y%m%d"),
                "end": end.strftime("%Y%m%d"),
            },
            response_status="OK" if raw_resp.success else "EMPTY",
            response_ts=raw_resp.response_ts,
            raw_response_hash=raw_hash,
            normalized_data_hash=norm_hash,
            symbol=raw_resp.symbol,
            market=market,
            row_count=len(bars),
            raw_payload_path=raw_payload_path_str,
            transformation_version="v2.0-normalized",
        )

        # Persist audit record in SQLite
        try:
            await self.storage.sqlite.insert_raw_response_archive(archive)
        except Exception as audit_err:
            logger.warning("Failed to record raw_response_audit in SQLite: %s", audit_err)

        return archive

    # ------------------------------------------------------------------ #
    # Lightweight Metadata Synchronization (Step 10)
    # ------------------------------------------------------------------ #

    def _resolve_providers_for_market(self, market: Market) -> list[BaseProvider]:
        providers = list(self.registry.get_providers_for_market(market))
        if not providers:
            providers = [self.registry.get_provider(pid) for pid in self.registry.list_providers()]
        return providers

    async def sync_securities(self, market: Market = Market.CN_A) -> dict[str, Any]:
        """Fetch active security catalog from registered providers and upsert into SQLite."""
        providers = self._resolve_providers_for_market(market)
        if not providers:
            raise DataSourceUnavailableError(f"No provider registered for market {market.value}.")

        seed_map = get_builtin_seed_map()
        last_err: Exception | None = None
        for provider in providers:
            try:
                raw_securities = await provider.fetch_security_list(market)
                enriched: list[Any] = []
                for sec in raw_securities:
                    sym = sec.symbol.upper().strip()
                    clean_name = clean_security_display_name(sec.name, sym)
                    seed = seed_map.get(sym)
                    if is_placeholder_security_name(sym, clean_name) and seed is not None:
                        clean_name = seed.name
                    if not clean_name:
                        clean_name = sym
                    enriched.append(
                        sec.model_copy(
                            update={
                                "symbol": sym,
                                "name": clean_name,
                                "en_name": sec.en_name or (seed.en_name if seed else ""),
                                "pinyin_initials": (
                                    sec.pinyin_initials or (seed.pinyin_initials if seed else "")
                                ),
                                "industry": sec.industry or (seed.industry if seed else ""),
                            }
                        )
                    )

                count = await self.storage.sqlite.upsert_securities(enriched)
                await self.storage.sqlite.repair_placeholder_securities()
                return {
                    "target": "securities",
                    "synced_count": count,
                    "source": provider.provider_id,
                    "synced_at": datetime.now(UTC),
                }
            except Exception as exc:
                last_err = exc
                logger.warning(
                    "sync_securities failed via provider %s: %s", provider.provider_id, exc
                )

        raise DataSourceUnavailableError(
            f"All providers failed syncing securities for {market.value}: {last_err}"
        )

    async def sync_trading_calendar(
        self,
        market: Market = Market.CN_A,
        entries: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Persist trading calendar entries into SQLite and refresh process-level overrides."""
        source_label = "manual_sync"
        normalized_entries: list[dict[str, Any]] = []

        if entries is not None:
            for item in entries:
                if not isinstance(item, dict) or "trade_date" not in item:
                    raise InvalidRequestError("Calendar entry requires 'trade_date'.")
                entry_source = str(item.get("source") or "manual_sync")
                if entry_source != "manual_sync":
                    source_label = entry_source
                normalized_entries.append(
                    {
                        "market": item.get("market", market),
                        "trade_date": item["trade_date"],
                        "is_open": bool(item.get("is_open", True)),
                        "holiday_name": str(item.get("holiday_name", "") or ""),
                        "source": entry_source,
                    }
                )
        else:
            providers = self._resolve_providers_for_market(market)
            fetched: list[dict[str, Any]] | None = None
            for provider in providers:
                fetcher = getattr(provider, "fetch_trading_calendar", None)
                if callable(fetcher):
                    try:
                        raw_entries = await fetcher(market)
                        fetched = [
                            dict(row, market=row.get("market", market)) for row in raw_entries
                        ]
                        source_label = provider.provider_id
                        break
                    except Exception as exc:
                        logger.warning(
                            "sync_trading_calendar failed via provider %s: %s",
                            provider.provider_id,
                            exc,
                        )
            if fetched is not None:
                normalized_entries = fetched
            else:
                today = datetime.now(UTC).date()
                end_day = today + timedelta(days=30)
                source_label = f"calendar_baseline:{market.value}"
                cur = today
                while cur <= end_day:
                    normalized_entries.append(
                        {
                            "market": market,
                            "trade_date": cur.isoformat(),
                            "is_open": TradingCalendar.is_trading_day(cur, market),
                            "holiday_name": "",
                            "source": source_label,
                        }
                    )
                    cur += timedelta(days=1)

        count = await self.storage.sqlite.upsert_trading_calendar_entries(normalized_entries)
        overrides = await self.storage.sqlite.get_trading_calendar_overrides(market)
        TradingCalendar.load_dynamic_overrides(market, overrides)
        return {
            "target": "trading_calendar",
            "synced_count": count,
            "source": source_label,
            "synced_at": datetime.now(UTC),
        }

    async def sync_sector_constituents(self, mappings: list[dict[str, Any]]) -> dict[str, Any]:
        """Validate sector-to-symbol mappings and persist into `sector_constituents`."""
        cleaned: list[dict[str, Any]] = []
        sources: set[str] = set()
        for row in mappings:
            if not isinstance(row, dict):
                raise InvalidRequestError("Each sector constituent entry must be an object.")
            sector_name = str(row.get("sector_name", "") or "").strip()
            if not sector_name:
                raise InvalidRequestError("Sector constituent requires non-empty 'sector_name'.")
            clean_symbol = validate_symbol(str(row.get("symbol", "")))
            sec_name = str(row.get("security_name") or row.get("name") or clean_symbol).strip()
            src = str(row.get("source") or "manual_sync").strip()
            sources.add(src)
            cleaned.append(
                {
                    "sector_name": sector_name,
                    "symbol": clean_symbol,
                    "security_name": sec_name,
                    "source": src,
                }
            )

        count = await self.storage.sqlite.upsert_sector_constituents(cleaned)
        source_label = next(iter(sources)) if len(sources) == 1 else "manual_sync"
        return {
            "target": "sectors",
            "synced_count": count,
            "source": source_label,
            "synced_at": datetime.now(UTC),
        }

    async def sync_adjustment_events(
        self, symbol: str, events: list[AdjustmentEvent]
    ) -> dict[str, Any]:
        """Validate canonical symbol and persist corporate action events idempotently."""
        clean_symbol = validate_symbol(symbol)
        normalized = [
            ev if ev.symbol == clean_symbol else ev.model_copy(update={"symbol": clean_symbol})
            for ev in events
        ]
        count = await self.storage.sqlite.upsert_adjustment_events(normalized)
        source_label = normalized[0].source_id if normalized else "manual_sync"
        return {
            "target": "adjustments",
            "synced_count": count,
            "source": source_label,
            "synced_at": datetime.now(UTC),
        }

    async def acquire_market_snapshot_fast_lane(
        self,
        market: Market,
        trade_date: datetime,
        *,
        target_symbols: set[str] | None = None,
        deferred_write: bool = True,
    ) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
        """
        Fast-lane market-wide daily snapshot acquisition for `ALL` daily incremental pulls.
        Returns `(succeeded_by_symbol, failed_by_symbol)`.
        """
        acq_cfg = get_settings().acquisition
        if hasattr(self.registry, "order_providers_for_market"):
            candidates = self.registry.order_providers_for_market(
                market, preferred_order=acq_cfg.provider_priority
            )
        else:
            candidates = self.registry.get_providers_for_market(market)

        snapshot_providers = [
            p for p in candidates if getattr(p, "supports_market_snapshot", False)
        ]
        if not snapshot_providers:
            raise DataSourceUnavailableError(
                "acquisition_service",
                f"No fast-lane market snapshot provider available for '{market.value}'",
            )

        raw_responses: list[RawProviderResponse] = []
        last_err: Exception | None = None
        for provider in snapshot_providers:
            try:
                raw_responses = await provider.fetch_market_daily_snapshot(market, trade_date)
                if raw_responses:
                    break
            except Exception as exc:
                last_err = exc
                logger.warning(
                    "Fast-lane market snapshot failed on '%s' for %s: %s",
                    provider.provider_id,
                    market.value,
                    exc,
                )

        if not raw_responses:
            fallback_msg = f"Fast-lane snapshot returned empty for {market.value}"
            raise DataSourceUnavailableError(
                "acquisition_service",
                str(last_err) if last_err else fallback_msg,
            )

        start_win = trade_date.replace(hour=0, minute=0, second=0, microsecond=0)
        end_win = trade_date.replace(hour=23, minute=59, second=59, microsecond=999999)
        succeeded: dict[str, dict[str, Any]] = {}
        failed: dict[str, str] = {}
        symbol_batches: list[tuple[str, list[MarketBar], RawProviderResponse]] = []

        for raw_resp in raw_responses:
            sym = raw_resp.symbol.upper().strip()
            if target_symbols is not None and sym not in target_symbols:
                continue
            try:
                bars, _spec = BarNormalizer.normalize_and_validate(
                    raw_response=raw_resp,
                    expected_symbol=sym,
                    start=start_win,
                    end=end_win,
                )
                if not bars:
                    continue
                if is_index_symbol(sym):
                    sample_closes = [float(b.close) for b in bars[-5:]]
                    if not check_index_price_plausibility(sym, sample_closes):
                        logger.warning(
                            "Snapshot plausibility rejected index %s (closes=%s)",
                            sym,
                            [round(v, 4) for v in sample_closes],
                        )
                        failed[sym] = "Index close price plausibility check failed"
                        continue
                symbol_batches.append((sym, bars, raw_resp))
            except Exception as exc:
                failed[sym] = str(exc)[:300]

        batch_limit = max(1, int(acq_cfg.batch_write_limit))
        pending_bar_count = 0
        for sym, sym_bars, raw_resp in symbol_batches:
            await self.storage.write_bars(sym_bars, deferred=deferred_write)
            pending_bar_count += len(sym_bars)
            succeeded[sym] = {
                "row_count": len(sym_bars),
                "provider_used": raw_resp.source_id,
                "source_interface": raw_resp.source_interface,
                "latency_ms": raw_resp.latency_ms,
            }
            if (
                deferred_write
                and pending_bar_count >= batch_limit
                and hasattr(self.storage, "flush_writes")
            ):
                await self.storage.flush_writes()
                pending_bar_count = 0

        if deferred_write and pending_bar_count > 0 and hasattr(self.storage, "flush_writes"):
            await self.storage.flush_writes()

        return succeeded, failed
