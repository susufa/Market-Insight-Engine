"""
storage/parquet_readers.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Shared tier-file collectors, projected Parquet scanner with lazy index backfill,
legacy `data/production/` read-only adapter, `read_tail`, $O(K)$ incremental
`read_tail_batch`, and `read_panel_sync` (`v0.10.2`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl

from core.entities import Market, Timeframe
from core.security import resolve_safe_path, validate_symbol
from storage._parquet_typing import ParquetMixinBase
from storage.parquet_compaction import _collect_lazy_frames_chunked, _hot_file_sort_key

logger = logging.getLogger(__name__)

_YEAR_DIR_RE = re.compile(r"^year=(\d{4})$")
_COMPACTION_RETRY_LIMIT = 3


def _coerce_dt_for_dtype(dt: datetime, ts_dtype: Any) -> datetime:
    """Align datetime timezone awareness with a Polars `ts` column dtype (STG-15)."""
    tz = getattr(ts_dtype, "time_zone", None)
    if tz is None:
        return dt.astimezone(UTC).replace(tzinfo=None) if dt.tzinfo is not None else dt
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _nth_newest_ts(ts_set: set[Any], n: int) -> datetime | None:
    """Return the n-th newest datetime in `ts_set` (normalized to UTC-aware) or None."""
    if len(ts_set) < n:
        return None
    dts: list[datetime] = []
    for v in ts_set:
        if isinstance(v, datetime):
            dts.append(v.replace(tzinfo=UTC) if v.tzinfo is None else v.astimezone(UTC))
    if len(dts) < n:
        return None
    dts.sort(reverse=True)
    return dts[n - 1]


class _LegacyProductionAdapter:
    """
    Isolated read-only compatibility adapter for legacy single-symbol
    `data/production/{market}/{timeframe}/{symbol}.parquet` files (`v0.10.2`).
    """

    def __init__(self, production_dir: Path) -> None:
        self.production_dir = production_dir

    def path_for(self, symbol: str, market: Market, timeframe: Timeframe) -> Path:
        return resolve_safe_path(
            self.production_dir,
            market.value,
            str(timeframe.value),
            f"{validate_symbol(symbol)}.parquet",
        )

    def existing_files(
        self, symbols: Sequence[str], market: Market, timeframe: Timeframe
    ) -> list[tuple[str, Path]]:
        out: list[tuple[str, Path]] = []
        for sym in symbols:
            lp = self.path_for(sym, market, timeframe)
            if lp.is_file():
                out.append((sym, lp))
        return out

    def migrate_to_tiered(
        self,
        manager: Any,
        *,
        markets: Sequence[Market] | None = None,
        timeframes: Sequence[Timeframe] | None = None,
    ) -> dict[str, int]:
        """Migrate legacy single-symbol Parquet files into tiered Hot/Cold storage."""
        migrated = 0
        errors = 0
        target_markets = list(markets) if markets else list(Market)
        target_tfs = list(timeframes) if timeframes else list(Timeframe)
        for mkt in target_markets:
            for tf in target_tfs:
                tf_dir = self.production_dir / mkt.value / str(tf.value)
                if not tf_dir.is_dir():
                    continue
                for lp in sorted(tf_dir.glob("*.parquet")):
                    sym = lp.stem.upper().strip()
                    try:
                        df = pl.read_parquet(lp)
                        if not df.is_empty():
                            from core.entities import AdjustType, MarketBar  # noqa: PLC0415

                            bars_batch = [
                                MarketBar(
                                    symbol=str(row.get("symbol") or sym),
                                    timeframe=tf,
                                    adj_type=AdjustType.NONE,
                                    ts=row["ts"],
                                    open=float(row["open"]),
                                    high=float(row["high"]),
                                    low=float(row["low"]),
                                    close=float(row["close"]),
                                    volume=float(row["volume"]),
                                    amount=float(row.get("amount") or 0.0),
                                    source_id=str(row.get("source_id") or "legacy"),
                                )
                                for row in df.to_dicts()
                            ]
                            manager.write_bars_hot_batch([bars_batch])
                            migrated += 1
                    except Exception as exc:
                        errors += 1
                        logger.warning(
                            "Legacy Parquet migration failed for %s (%s/%s): %s",
                            sym,
                            mkt.value,
                            tf.value,
                            exc,
                        )
        return {"migrated": migrated, "errors": errors}


class ParquetReadersMixin(ParquetMixinBase):
    """Projected tail/batch/panel readers mixed into `ParquetStorageManager`."""

    def _collect_tier_files_desc(
        self,
        market: Market,
        timeframe: Timeframe,
        *,
        symbols: set[str] | frozenset[str],
        bucket_ids: set[int],
        end: datetime | None = None,
    ) -> tuple[list[tuple[int, Path]], list[tuple[int, Path]]]:
        """Collect hot delta files (newest-first) and cold bucket files (newest-year-first)."""
        end_yr = end.year if end is not None else None
        hot_files_desc: list[tuple[int, Path]] = []
        hot_tf_dir = self.hot_dir / market.value / timeframe.value
        if hot_tf_dir.is_dir():
            raw_hot = sorted(
                (p for p in hot_tf_dir.glob("daily_delta_*.parquet") if p.is_file()),
                key=_hot_file_sort_key,
            )
            for idx in range(len(raw_hot) - 1, -1, -1):
                hp = raw_hot[idx]
                if self._file_may_match(hp, symbols, None, end):
                    hot_files_desc.append((2 + idx, hp))

        cold_files_desc: list[tuple[int, Path]] = []
        cold_tf_dir = self.cold_dir / market.value / timeframe.value
        if cold_tf_dir.is_dir():
            for year_dir in sorted(cold_tf_dir.iterdir(), reverse=True):
                if not year_dir.is_dir():
                    continue
                ym = _YEAR_DIR_RE.match(year_dir.name)
                if ym and end_yr is not None and int(ym.group(1)) > end_yr:
                    continue
                for bid in sorted(bucket_ids):
                    bf = year_dir / f"bucket={bid:02d}.parquet"
                    if bf.is_file():
                        cold_files_desc.append((1, bf))

        return hot_files_desc, cold_files_desc

    def _lazy_backfill_hot_index(self, path: Path) -> None:
        """Lazily populate `_file_ts_bounds` and `_file_symbols` for unindexed hot files."""
        with self._locks_guard:
            if path in self._file_ts_bounds and path in self._file_symbols:
                return
        try:
            meta_df = (
                pl.scan_parquet(path)
                .select(
                    pl.col("ts").min().alias("min_ts"),
                    pl.col("ts").max().alias("max_ts"),
                    pl.col("symbol").unique().implode().alias("syms"),
                )
                .collect()
            )
            if meta_df.is_empty():
                return
            min_ts = meta_df["min_ts"][0]
            max_ts = meta_df["max_ts"][0]
            raw_syms = meta_df["syms"][0]
            syms = frozenset(
                str(s)
                for s in (raw_syms.to_list() if hasattr(raw_syms, "to_list") else raw_syms or [])
            )
            with self._locks_guard:
                if isinstance(min_ts, datetime) and isinstance(max_ts, datetime):
                    self._file_ts_bounds[path] = (min_ts, max_ts)
                if syms:
                    self._file_symbols[path] = syms
        except Exception:
            logger.debug("Lazy index backfill skipped for %s", path, exc_info=True)

    def _scan_projected_parquet(
        self,
        order: int,
        path: Path,
        sym_filter: pl.Expr,
        req_cols: list[str],
        *,
        end: datetime | None = None,
        is_hot: bool = False,
    ) -> pl.DataFrame:
        """Scan a single Parquet file with symbol filter, optional end cutoff, and projection."""
        if is_hot:
            self._lazy_backfill_hot_index(path)
        lf = pl.scan_parquet(path).filter(sym_filter)
        schema = lf.collect_schema()
        if end is not None:
            eff_end = _coerce_dt_for_dtype(end, schema.get("ts"))
            lf = lf.filter(pl.col("ts") <= eff_end)
        avail = set(schema.names())
        sel = [c for c in req_cols if c in avail]
        if sel:
            lf = lf.select(sel)
        # Normalize naive datetime columns to UTC-aware before cross-tier concat (STG-15).
        tz_casts: list[pl.Expr] = []
        for dt_col in ("ts", "fetched_at"):
            if dt_col in avail and (not sel or dt_col in sel):
                dt_type = schema.get(dt_col)
                if isinstance(dt_type, pl.Datetime) and dt_type.time_zone is None:
                    tz_casts.append(pl.col(dt_col).cast(pl.Datetime("us")).dt.replace_time_zone("UTC"))
        if tz_casts:
            lf = lf.with_columns(tz_casts)
        return lf.with_columns(pl.lit(order, dtype=pl.Int64).alias("__tier_order")).collect()

    def read_tail(
        self,
        symbol: str,
        timeframe: Timeframe,
        n: int,
        *,
        columns: Sequence[str] | None = None,
        end: datetime | None = None,
    ) -> pl.DataFrame:
        """Read trailing `n` rows for `symbol` with projection and newest-first early exit."""
        from storage.parquet_manager import BAR_SCHEMA, infer_market_from_symbol  # noqa: PLC0415

        clean_symbol = validate_symbol(symbol)
        safe_n = max(1, int(n))
        req_cols = list(dict.fromkeys(["symbol", "ts", *(columns or BAR_SCHEMA.keys())]))
        req_cols = [c for c in req_cols if c in BAR_SCHEMA]
        out_schema = {c: BAR_SCHEMA[c] for c in req_cols}

        with self._get_symbol_lock(clean_symbol, timeframe):
            market = infer_market_from_symbol(clean_symbol)
            bucket_id = self.bucket_for_symbol(clean_symbol)
            sym_expr = pl.col("symbol") == clean_symbol
            parts: list[pl.DataFrame] = []

            for attempt in range(_COMPACTION_RETRY_LIMIT):
                try:
                    hot_files_desc, cold_files_desc = self._collect_tier_files_desc(
                        market,
                        timeframe,
                        symbols={clean_symbol},
                        bucket_ids={bucket_id},
                        end=end,
                    )
                    legacy_path = self._legacy_adapter.path_for(clean_symbol, market, timeframe)
                    has_legacy = legacy_path.is_file()

                    parts = []
                    seen_ts: set[Any] = set()

                    for order, hp in hot_files_desc:
                        part = self._scan_projected_parquet(
                            order, hp, sym_expr, req_cols, end=end, is_hot=True
                        )
                        if not part.is_empty():
                            parts.append(part)
                            seen_ts.update(part["ts"].to_list())

                    # Only stop scanning cold years once we have `safe_n` timestamps AND the next
                    # cold year cannot contain bars newer than the n-th newest seen bar (STG-07).
                    for order, cf in cold_files_desc:
                        nth_ts = _nth_newest_ts(seen_ts, safe_n)
                        if nth_ts is not None and not has_legacy:
                            ym = _YEAR_DIR_RE.match(cf.parent.name)
                            if ym and int(ym.group(1)) < nth_ts.year:
                                break
                        part = self._scan_projected_parquet(order, cf, sym_expr, req_cols, end=end)
                        if not part.is_empty():
                            parts.append(part)
                            seen_ts.update(part["ts"].to_list())

                    need_legacy = has_legacy and (
                        len(seen_ts) < safe_n
                        or (hot_files_desc and len(seen_ts) < safe_n * 2)
                    )
                    if need_legacy:
                        part = self._scan_projected_parquet(
                            0, legacy_path, sym_expr, req_cols, end=end
                        )
                        if not part.is_empty():
                            parts.append(part)
                    break
                except FileNotFoundError:
                    if attempt + 1 >= _COMPACTION_RETRY_LIMIT:
                        raise
                    continue

            if not parts:
                return pl.DataFrame(schema=out_schema)

            merged = (
                pl.concat(parts, how="diagonal_relaxed")
                .sort(["ts", "__tier_order"])
                .unique(subset=["ts"], keep="last")
                .drop("__tier_order")
                .sort("ts")
                .tail(safe_n)
            )
            return merged if not merged.is_empty() else pl.DataFrame(schema=out_schema)

    def read_tail_batch(
        self,
        symbols: Sequence[str],
        timeframe: Timeframe,
        n: int,
        *,
        columns: Sequence[str] | None = None,
        end: datetime | None = None,
    ) -> dict[str, pl.DataFrame]:
        """
        Batch-read trailing `n` rows using incremental `seen_ts_by_sym` counting
        (eliminating $O(K^2)$ concat/group_by overhead) and on-demand legacy fallback.
        """
        from storage.parquet_manager import BAR_SCHEMA, infer_market_from_symbol  # noqa: PLC0415

        clean_symbols = sorted({validate_symbol(s) for s in symbols if str(s).strip()})
        if not clean_symbols:
            return {}

        safe_n = max(1, int(n))
        req_cols = list(dict.fromkeys(["symbol", "ts", *(columns or BAR_SCHEMA.keys())]))
        req_cols = [c for c in req_cols if c in BAR_SCHEMA]
        out_schema = {c: BAR_SCHEMA[c] for c in req_cols}
        end_yr = end.year if end is not None else None

        by_market: dict[Market, list[str]] = {}
        for sym in clean_symbols:
            by_market.setdefault(infer_market_from_symbol(sym), []).append(sym)

        result_map: dict[str, pl.DataFrame] = {}

        def _update_seen(
            part: pl.DataFrame,
            seen_ts_by_sym: dict[str, set[Any]],
            remaining: set[str],
            *,
            can_discard_on_count: bool = True,
            next_cold_year: int | None = None,
        ) -> None:
            for sym_val, ts_val in zip(
                part["symbol"].to_list(), part["ts"].to_list(), strict=False
            ):
                sym_str = str(sym_val)
                if sym_str in remaining:
                    ts_set = seen_ts_by_sym.setdefault(sym_str, set())
                    ts_set.add(ts_val)
            if not can_discard_on_count:
                return
            for sym_str in list(remaining):
                sym_ts_set: set[Any] | None = seen_ts_by_sym.get(sym_str)
                if not sym_ts_set or len(sym_ts_set) < safe_n:
                    continue
                if next_cold_year is not None:
                    nth_ts = _nth_newest_ts(sym_ts_set, safe_n)
                    if nth_ts is not None and next_cold_year < nth_ts.year:
                        remaining.discard(sym_str)
                else:
                    remaining.discard(sym_str)

        for market, m_symbols in by_market.items():
            parts: list[pl.DataFrame] = []
            for attempt in range(_COMPACTION_RETRY_LIMIT):
                try:
                    parts = []
                    seen_ts_by_sym: dict[str, set[Any]] = {}
                    remaining = set(m_symbols)

                    hot_files_desc, _ = self._collect_tier_files_desc(
                        market, timeframe, symbols=remaining, bucket_ids=set(), end=end
                    )
                    for order, hp in hot_files_desc:
                        if not self._file_may_match(hp, remaining, None, end):
                            continue
                        part = self._scan_projected_parquet(
                            order,
                            hp,
                            pl.col("symbol").is_in(sorted(remaining)),
                            req_cols,
                            end=end,
                            is_hot=True,
                        )
                        if not part.is_empty():
                            parts.append(part)
                            # Do not discard yet before checking newer cold years (STG-07).
                            _update_seen(
                                part,
                                seen_ts_by_sym,
                                remaining,
                                can_discard_on_count=False,
                            )

                    # Group remaining symbols by cold bucket, newest year first.
                    cold_tf_dir = self.cold_dir / market.value / timeframe.value
                    if cold_tf_dir.is_dir() and remaining:
                        cold_year_dirs = [
                            yd for yd in sorted(cold_tf_dir.iterdir(), reverse=True) if yd.is_dir()
                        ]
                        for year_dir in cold_year_dirs:
                            ym = _YEAR_DIR_RE.match(year_dir.name)
                            dir_yr = int(ym.group(1)) if ym else None
                            if dir_yr is not None and end_yr is not None and dir_yr > end_yr:
                                continue
                            # Prune symbols whose n-th newest seen bar is newer than dir_yr.
                            if dir_yr is not None:
                                for sym_str in list(remaining):
                                    ts_set = seen_ts_by_sym.get(sym_str)
                                    if ts_set and len(ts_set) >= safe_n:
                                        nth_ts = _nth_newest_ts(ts_set, safe_n)
                                        if nth_ts is not None and dir_yr < nth_ts.year:
                                            remaining.discard(sym_str)
                            if not remaining:
                                break
                            active_buckets: dict[int, list[str]] = {}
                            for s in remaining:
                                bid = self.bucket_for_symbol(s)
                                active_buckets.setdefault(bid, []).append(s)
                            for bid, b_syms in active_buckets.items():
                                bf = year_dir / f"bucket={bid:02d}.parquet"
                                if bf.is_file() and b_syms:
                                    part = self._scan_projected_parquet(
                                        1, bf, pl.col("symbol").is_in(b_syms), req_cols, end=end
                                    )
                                    if not part.is_empty():
                                        parts.append(part)
                                        _update_seen(
                                            part,
                                            seen_ts_by_sym,
                                            remaining,
                                            can_discard_on_count=False,
                                        )

                    # Only touch legacy `data/production/` files for symbols still unsatisfied.
                    unsatisfied_for_legacy = {
                        s for s in remaining if len(seen_ts_by_sym.get(s, ())) < safe_n
                    }
                    if unsatisfied_for_legacy:
                        for sym, lp in self._legacy_adapter.existing_files(
                            sorted(unsatisfied_for_legacy), market, timeframe
                        ):
                            part = self._scan_projected_parquet(
                                0, lp, pl.col("symbol") == sym, req_cols, end=end
                            )
                            if not part.is_empty():
                                parts.append(part)
                                _update_seen(
                                    part,
                                    seen_ts_by_sym,
                                    unsatisfied_for_legacy,
                                    can_discard_on_count=True,
                                )
                    break
                except FileNotFoundError:
                    if attempt + 1 >= _COMPACTION_RETRY_LIMIT:
                        raise
                    continue

            if not parts:
                for sym in m_symbols:
                    result_map[sym] = pl.DataFrame(schema=out_schema)
                continue

            merged_all = (
                pl.concat(parts, how="diagonal_relaxed")
                .sort(["symbol", "ts", "__tier_order"])
                .unique(subset=["symbol", "ts"], keep="last")
                .drop("__tier_order")
                .sort(["symbol", "ts"])
            )
            tailed = merged_all.group_by("symbol", maintain_order=True).tail(safe_n)
            for grp_df in tailed.partition_by("symbol", maintain_order=True):
                result_map[str(grp_df["symbol"][0])] = grp_df
            for sym in m_symbols:
                result_map.setdefault(sym, pl.DataFrame(schema=out_schema))

        return result_map

    def read_panel_sync(
        self,
        symbols: Sequence[str],
        *,
        start_date: datetime | None = None,
        end_date: datetime | None = None,
        fields: Sequence[str] | None = None,
        timeframe: str = "1d",
    ) -> pl.DataFrame:
        """High-throughput Polars lazy scan across hot + cold buckets + legacy files."""
        from storage.parquet_manager import BAR_SCHEMA, infer_market_from_symbol  # noqa: PLC0415

        clean_symbols = sorted({validate_symbol(s) for s in symbols if str(s).strip()})
        if not clean_symbols:
            return pl.DataFrame(schema=BAR_SCHEMA)

        tf = Timeframe(timeframe)
        by_market: dict[Market, list[str]] = {}
        for sym in clean_symbols:
            by_market.setdefault(infer_market_from_symbol(sym), []).append(sym)

        all_parts: list[pl.DataFrame] = []
        for market, m_symbols in by_market.items():
            buckets = {self.bucket_for_symbol(s) for s in m_symbols}
            for attempt in range(_COMPACTION_RETRY_LIMIT):
                try:
                    tier_files: list[tuple[int, Path]] = []

                    for _sym, lp in self._legacy_adapter.existing_files(m_symbols, market, tf):
                        tier_files.append((0, lp))

                    cold_tf_dir = self.cold_dir / market.value / tf.value
                    if cold_tf_dir.is_dir():
                        start_yr = start_date.year if start_date is not None else None
                        end_yr = end_date.year if end_date is not None else None
                        for year_dir in sorted(cold_tf_dir.iterdir()):
                            if not year_dir.is_dir():
                                continue
                            ym = _YEAR_DIR_RE.match(year_dir.name)
                            if ym:
                                yr = int(ym.group(1))
                                if start_yr is not None and yr < start_yr:
                                    continue
                                if end_yr is not None and yr > end_yr:
                                    continue
                            for bid in sorted(buckets):
                                bf = year_dir / f"bucket={bid:02d}.parquet"
                                if bf.is_file():
                                    tier_files.append((1, bf))

                    m_sym_set = set(m_symbols)
                    hot_tf_dir = self.hot_dir / market.value / tf.value
                    if hot_tf_dir.is_dir():
                        hot_files = sorted(
                            (p for p in hot_tf_dir.glob("daily_delta_*.parquet") if p.is_file()),
                            key=_hot_file_sort_key,
                        )
                        for idx, hp in enumerate(hot_files):
                            if self._file_may_match(hp, m_sym_set, start_date, end_date):
                                tier_files.append((2 + idx, hp))

                    if not tier_files:
                        break

                    lfs: list[pl.LazyFrame] = []
                    for order, p in tier_files:
                        lf = pl.scan_parquet(p).filter(pl.col("symbol").is_in(m_symbols))
                        schema = lf.collect_schema()
                        ts_dtype = schema.get("ts")
                        if start_date is not None:
                            lf = lf.filter(
                                pl.col("ts") >= _coerce_dt_for_dtype(start_date, ts_dtype)
                            )
                        if end_date is not None:
                            lf = lf.filter(
                                pl.col("ts") <= _coerce_dt_for_dtype(end_date, ts_dtype)
                            )
                        tz_casts: list[pl.Expr] = []
                        for dt_col in ("ts", "fetched_at"):
                            dt_t = schema.get(dt_col)
                            if isinstance(dt_t, pl.Datetime) and dt_t.time_zone is None:
                                tz_casts.append(
                                    pl.col(dt_col).cast(pl.Datetime("us")).dt.replace_time_zone("UTC")
                                )
                        if tz_casts:
                            lf = lf.with_columns(tz_casts)
                        lf = lf.with_columns(pl.lit(order, dtype=pl.Int64).alias("__tier_order"))
                        lfs.append(lf)

                    part_df = _collect_lazy_frames_chunked(lfs)
                    if not part_df.is_empty():
                        part_df = (
                            part_df.sort(["symbol", "ts", "__tier_order"])
                            .unique(subset=["symbol", "ts"], keep="last")
                            .drop("__tier_order")
                        )
                        all_parts.append(part_df)
                    break
                except FileNotFoundError:
                    if attempt + 1 >= _COMPACTION_RETRY_LIMIT:
                        raise
                    continue

        if not all_parts:
            empty_df = pl.DataFrame(schema=BAR_SCHEMA)
            if fields:
                keep_cols = [c for c in fields if c in empty_df.columns]
                return empty_df.select(keep_cols) if keep_cols else empty_df
            return empty_df

        merged = pl.concat(all_parts).sort(["symbol", "ts"])
        if fields:
            keep_cols = [c for c in fields if c in merged.columns]
            if keep_cols:
                merged = merged.select(keep_cols)
        return merged


__all__ = [
    "ParquetReadersMixin",
    "_LegacyProductionAdapter",
    "_collect_lazy_frames_chunked",
    "_hot_file_sort_key",
]
