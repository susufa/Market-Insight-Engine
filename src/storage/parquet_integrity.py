"""
storage/parquet_integrity.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Vectorized revision detection, checksum verification, disk quota guard,
quarantine routing, storage telemetry, and intraday pruning (`v0.10.2`).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import zlib
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import polars as pl
import pyarrow.parquet as pq

from config import get_settings
from core.entities import DataQualityReport, DataRevisionRecord, MarketBar, Timeframe
from core.security import resolve_safe_path, validate_symbol
from storage._parquet_typing import ParquetMixinBase

logger = logging.getLogger(__name__)

_YEAR_DIR_RE = re.compile(r"^year=(\d{4})$")
_BUCKET_FILE_RE = re.compile(r"^bucket=(\d+)\.parquet$")


def detect_revision_vectorized(
    symbol: str,
    timeframe: Timeframe,
    existing_df: pl.DataFrame,
    incoming_df: pl.DataFrame,
) -> DataRevisionRecord | None:
    """
    Compare overlapping timestamps using a Polars vectorized join (`v0.10.2`),
    materializing at most 10 sample diff rows to Python dicts.
    """
    if existing_df.is_empty() or incoming_df.is_empty():
        return None
    old_proj = existing_df.select(["ts", "close", "volume"]).unique(subset=["ts"], keep="last")
    new_proj = incoming_df.select(["ts", "close", "volume"]).unique(subset=["ts"], keep="last")
    joined = old_proj.join(new_proj, on="ts", how="inner", suffix="_new").sort("ts")
    if joined.is_empty():
        return None

    diff_df = joined.filter(
        ((pl.col("close").cast(pl.Float64) - pl.col("close_new").cast(pl.Float64)).abs() > 1e-4)
        | ((pl.col("volume").cast(pl.Float64) - pl.col("volume_new").cast(pl.Float64)).abs() > 1e-4)
    )
    diff_count = diff_df.height
    if diff_count == 0:
        return None

    diff_samples: list[dict[str, str]] = [
        {
            "ts": str(r["ts"]),
            "old_close": str(r["close"]),
            "new_close": str(r["close_new"]),
            "old_volume": str(r["volume"]),
            "new_volume": str(r["volume_new"]),
        }
        for r in diff_df.head(10).to_dicts()
    ]

    old_fp_src = "|".join(
        f"{c}:{v}"
        for c, v in zip(joined["close"].to_list(), joined["volume"].to_list(), strict=False)
    )
    new_fp_src = "|".join(
        f"{c}:{v}"
        for c, v in zip(
            joined["close_new"].to_list(), joined["volume_new"].to_list(), strict=False
        )
    )
    old_fp = hashlib.sha256(old_fp_src.encode()).hexdigest()[:16]
    new_fp = hashlib.sha256(new_fp_src.encode()).hexdigest()[:16]
    logger.warning(
        "Historical bar revision detected for %s (%s): %d bars modified",
        symbol,
        timeframe.value,
        diff_count,
    )
    return DataRevisionRecord(
        symbol=symbol,
        timeframe=timeframe,
        revised_ts_count=diff_count,
        sample_diffs=diff_samples,
        old_fingerprint=old_fp,
        new_fingerprint=new_fp,
        reason="historical_bar_revision_detected",
    )


class DiskQuotaExceededError(RuntimeError):
    """Raised when disk usage remains at or above the hard quota threshold (`HTTP 507`)."""

    def __init__(
        self,
        *,
        used_pct: float,
        hard_pct: float,
        free_mb: float,
        quota_gb: float,
    ) -> None:
        self.used_pct = used_pct
        self.hard_pct = hard_pct
        self.free_mb = free_mb
        self.quota_gb = quota_gb
        super().__init__(
            f"Disk quota exceeded: {used_pct:.1f}% >= {hard_pct:.1f}% "
            f"(free {free_mb:.1f} MB / quota {quota_gb:.2f} GB). Run storage cleanup first."
        )


def calculate_file_checksums(path: Path) -> tuple[str, str]:
    """Calculate (crc32_hex, sha256_hex) for a given file."""
    crc = 0
    sha256 = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            crc = zlib.crc32(chunk, crc)
            sha256.update(chunk)
    return f"{crc & 0xFFFFFFFF:08x}", sha256.hexdigest()


class ParquetIntegrityMixin(ParquetMixinBase):
    """Integrity, quarantine, quota, and telemetry mixin for `ParquetStorageManager`."""

    def _count_parquet_files_in(self, directory: Path) -> int:
        if not directory.is_dir():
            return 0
        return sum(1 for p in directory.rglob("*.parquet") if p.is_file())

    def _count_parquet_files(self) -> int:
        return (
            self._count_parquet_files_in(self.hot_dir)
            + self._count_parquet_files_in(self.cold_dir)
            + self._count_parquet_files_in(self.production_dir)
        )

    def _is_hdd_profile(self) -> bool:
        try:
            return get_settings().effective_storage_io_profile == "hdd"
        except Exception:
            return False

    @staticmethod
    def _dir_size_bytes(directory: Path, pattern: str = "*.parquet") -> tuple[int, int]:
        if not directory.is_dir():
            return 0, 0
        count = 0
        total = 0
        for p in directory.rglob(pattern):
            try:
                if p.is_file():
                    count += 1
                    total += p.stat().st_size
            except OSError:
                continue
        return count, total

    def get_storage_stats(
        self,
        *,
        meta_db_path: Path | None = None,
        raw_dir: Path | None = None,
        models_dir: Path | None = None,
        intraday_dir: Path | None = None,
    ) -> dict[str, Any]:
        """Compute physical file counts, sizes (MB), and full-scope disk quota consumption."""
        hot_files, hot_bytes = self._dir_size_bytes(self.hot_dir)
        cold_files, cold_bytes = self._dir_size_bytes(self.cold_dir)
        leg_files, leg_bytes = self._dir_size_bytes(self.production_dir)

        data_root_guess = self.parquet_dir.parent
        eff_intraday_dir = intraday_dir or self.intraday_dir
        eff_raw_dir = raw_dir or (data_root_guess / "raw")
        eff_models_dir = models_dir or (data_root_guess / "models")
        intraday_files, intraday_bytes = self._dir_size_bytes(eff_intraday_dir, pattern="*.parquet")
        raw_files, raw_bytes = self._dir_size_bytes(eff_raw_dir, pattern="*")
        models_files, models_bytes = self._dir_size_bytes(eff_models_dir, pattern="*")

        meta_bytes = 0
        if meta_db_path is not None:
            for suffix in ("", "-wal", "-shm"):
                p = Path(f"{meta_db_path}{suffix}")
                if p.is_file():
                    meta_bytes += p.stat().st_size

        daily_bytes = hot_bytes + cold_bytes + leg_bytes
        total_bytes = daily_bytes + intraday_bytes + raw_bytes + models_bytes + meta_bytes

        def to_mb(b: int) -> float:
            return round(b / (1024.0 * 1024.0), 4)

        return {
            "hot_files": hot_files,
            "hot_size_mb": to_mb(hot_bytes),
            "cold_files": cold_files,
            "cold_size_mb": to_mb(cold_bytes),
            "legacy_files": leg_files,
            "legacy_size_mb": to_mb(leg_bytes),
            "daily_size_mb": to_mb(daily_bytes),
            "intraday_files": intraday_files,
            "intraday_size_mb": to_mb(intraday_bytes),
            "raw_files": raw_files,
            "raw_size_mb": to_mb(raw_bytes),
            "models_files": models_files,
            "models_size_mb": to_mb(models_bytes),
            "sqlite_size_mb": to_mb(meta_bytes),
            "total_parquet_files": hot_files + cold_files + leg_files + intraday_files,
            "total_size_mb": to_mb(total_bytes),
            "total_size_gb": round(total_bytes / (1024.0**3), 6),
        }

    def iter_tiered_symbol_stats(self) -> list[dict[str, Any]]:
        """Scan hot + cold Parquet files to rebuild per-(symbol, timeframe) coverage stats."""
        stats: list[dict[str, Any]] = []
        scopes: dict[Timeframe, list[Path]] = {}
        for root_dir in (self.cold_dir, self.hot_dir):
            if not root_dir.is_dir():
                continue
            for m_dir in root_dir.iterdir():
                if not m_dir.is_dir():
                    continue
                for tf_dir in m_dir.iterdir():
                    if not tf_dir.is_dir():
                        continue
                    try:
                        tf = Timeframe(tf_dir.name)
                    except ValueError:
                        continue
                    files = [p for p in tf_dir.rglob("*.parquet") if p.is_file()]
                    if files:
                        scopes.setdefault(tf, []).extend(files)

        for tf, files in scopes.items():
            # Scan per file so each symbol maps to a file that contains it (STG-01).
            per_symbol: dict[str, dict[str, Any]] = {}
            for fp in files:
                try:
                    file_summary = (
                        pl.scan_parquet(fp)
                        .group_by("symbol")
                        .agg(
                            [
                                pl.col("ts").min().alias("start_date"),
                                pl.col("ts").max().alias("end_date"),
                                pl.col("ts").n_unique().alias("row_count"),
                            ]
                        )
                        .collect()
                    )
                except Exception as exc:
                    logger.warning("Tiered symbol scan failed for %s (%s): %s", tf.value, fp, exc)
                    continue
                if file_summary.is_empty():
                    continue
                _, f_hash = calculate_file_checksums(fp)
                for row in file_summary.to_dicts():
                    sym_key = str(row["symbol"]).upper().strip()
                    s_min = row["start_date"]
                    s_max = row["end_date"]
                    r_cnt = int(row["row_count"])
                    existing = per_symbol.get(sym_key)
                    if existing is None:
                        per_symbol[sym_key] = {
                            "symbol": sym_key,
                            "timeframe": tf,
                            "start_date": s_min,
                            "end_date": s_max,
                            "row_count": r_cnt,
                            "file_path": fp,
                            "file_hash": f_hash,
                        }
                    else:
                        if s_min is not None and (
                            existing["start_date"] is None or s_min < existing["start_date"]
                        ):
                            existing["start_date"] = s_min
                        if s_max is not None and (
                            existing["end_date"] is None or s_max >= existing["end_date"]
                        ):
                            existing["end_date"] = s_max
                            existing["file_path"] = fp
                            existing["file_hash"] = f_hash
                        existing["row_count"] = int(existing["row_count"]) + r_cnt
            stats.extend(per_symbol.values())
        return stats

    def route_to_quarantine(
        self,
        bars: list[MarketBar],
        report: DataQualityReport,
    ) -> Path:
        """
        Save rejected dirty data into the quarantine zone along with
        its inspection report for auditability.
        """
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        symbol = validate_symbol(bars[0].symbol) if bars else "UNKNOWN"
        time_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        base_name = f"{symbol}_{time_tag}_{report.id.hex[:8]}"
        parquet_path = resolve_safe_path(self.quarantine_dir, f"{base_name}.parquet")
        report_path = resolve_safe_path(self.quarantine_dir, f"{base_name}.json")

        if bars:
            dicts = [
                {
                    "symbol": b.symbol,
                    "timeframe": b.timeframe.value,
                    "adj_type": b.adj_type.value,
                    "ts": b.ts,
                    "open": b.open,
                    "high": b.high,
                    "low": b.low,
                    "close": b.close,
                    "volume": b.volume,
                    "amount": b.amount,
                    "source_id": b.source_id,
                    "fetched_at": b.fetched_at,
                }
                for b in bars
            ]
            pl.DataFrame(dicts).write_parquet(parquet_path, compression="zstd")

        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report.model_dump(mode="json"), f, ensure_ascii=False, indent=2)

        return parquet_path

    def route_raw_to_quarantine(
        self,
        *,
        symbol: str,
        raw_df: Any,
        report: DataQualityReport,
        quarantine_id: str | None = None,
    ) -> tuple[Path | None, Path]:
        """
        Persist raw invalid acquisition rows (even when MarketBar construction fails)
        alongside the serialized DataQualityReport JSON in `quarantine/`.
        """
        self.quarantine_dir.mkdir(parents=True, exist_ok=True)
        clean_sym = validate_symbol(symbol)
        time_tag = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
        suffix = (quarantine_id or report.id.hex)[:8]
        base_name = f"{clean_sym}_{time_tag}_{suffix}"
        parquet_path = resolve_safe_path(self.quarantine_dir, f"{base_name}.parquet")
        report_path = resolve_safe_path(self.quarantine_dir, f"{base_name}.json")

        saved_parquet: Path | None = None
        if raw_df is not None:
            with contextlib.suppress(Exception):
                if isinstance(raw_df, pl.DataFrame) and not raw_df.is_empty():
                    raw_df.write_parquet(parquet_path, compression="zstd")
                    saved_parquet = parquet_path
                elif hasattr(raw_df, "empty") and not raw_df.empty:
                    pl.from_pandas(raw_df.astype(str)).write_parquet(
                        parquet_path, compression="zstd"
                    )
                    saved_parquet = parquet_path

        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(report.model_dump(mode="json"), f, ensure_ascii=False, indent=2)

        return saved_parquet, report_path

    def verify_file_integrity(self, symbol: str, timeframe: Timeframe) -> bool:
        """Verify on-disk readability and non-corrupt Parquet metadata across all tiers."""
        clean_symbol = validate_symbol(symbol)
        tier_files = self._collect_symbol_tier_files(clean_symbol, timeframe)
        if not tier_files:
            return False
        has_rows = False
        for _, path in tier_files:
            try:
                meta = pq.read_metadata(path)
                if meta.num_rows < 0:
                    return False
                cnt = (
                    pl.scan_parquet(path)
                    .filter(pl.col("symbol") == clean_symbol)
                    .select(pl.len())
                    .collect()
                    .item()
                )
                if cnt > 0:
                    has_rows = True
            except Exception:
                return False
        return has_rows

    def check_disk_quota_or_raise(
        self,
        *,
        quota_gb: float | None = None,
        hard_pct: float | None = None,
        used_bytes_override: int | None = None,
        emergency_cleanup: Callable[[], int] | None = None,
    ) -> dict[str, Any]:
        """
        Enforce disk quota hard limit (`HTTP 507 Insufficient Storage` on breach).

        When usage >= `hard_pct` (default 95%), runs `emergency_cleanup()` once;
        if still >= `hard_pct`, raises `DiskQuotaExceededError`.
        """
        cfg = get_settings()
        eff_quota_gb = max(0.001, float(quota_gb or cfg.storage_disk_quota_gb))
        eff_hard_pct = max(
            1.0,
            min(
                100.0,
                float(hard_pct if hard_pct is not None else cfg.storage_disk_quota_hard_pct),
            ),
        )
        quota_bytes = eff_quota_gb * (1024.0**3)

        def _measure() -> int:
            if used_bytes_override is not None:
                return max(0, int(used_bytes_override))
            _, b_all = self._dir_size_bytes(self.parquet_dir.parent, pattern="*")
            return b_all

        used_bytes = _measure()
        used_pct = (used_bytes / quota_bytes) * 100.0
        cleaned = False
        reclaimed = 0
        if used_pct >= eff_hard_pct and emergency_cleanup is not None:
            cleaned = True
            try:
                reclaimed = int(emergency_cleanup() or 0)
            except Exception:
                reclaimed = 0
            if used_bytes_override is not None:
                used_bytes = max(0, used_bytes - reclaimed)
            else:
                used_bytes = _measure()
            used_pct = (used_bytes / quota_bytes) * 100.0

        free_mb = max(0.0, (quota_bytes - used_bytes) / (1024.0 * 1024.0))
        if used_pct >= eff_hard_pct:
            raise DiskQuotaExceededError(
                used_pct=round(used_pct, 2),
                hard_pct=round(eff_hard_pct, 2),
                free_mb=round(free_mb, 2),
                quota_gb=round(eff_quota_gb, 3),
            )
        return {
            "ok": True,
            "used_pct": round(used_pct, 2),
            "hard_pct": round(eff_hard_pct, 2),
            "free_mb": round(free_mb, 2),
            "quota_gb": round(eff_quota_gb, 3),
            "emergency_cleanup_ran": cleaned,
            "reclaimed_bytes": reclaimed,
        }

    def prune_expired_intraday(
        self,
        *,
        reference_day: date | None = None,
        dry_run: bool = False,
    ) -> dict[str, Any]:
        """
        Enforce HDD-friendly rolling window retention for `parquet/intraday/`.

        Deletes daily intraday partitions (`day=YYYY-MM-DD.parquet`) strictly
        older than `reference_day - retention_days`.
        """
        anchor = reference_day or datetime.now(UTC).date()
        cutoff = anchor - timedelta(days=self.intraday_retention_days)
        cutoff_str = cutoff.isoformat()
        deleted_files = 0
        reclaimed_bytes = 0
        remaining_files = 0

        if not self.intraday_dir.is_dir():
            return {
                "deleted_files": 0,
                "reclaimed_bytes": 0,
                "cutoff_day": cutoff_str,
                "remaining_files": 0,
            }

        for p in sorted(self.intraday_dir.rglob("*.parquet")):
            if not p.is_file():
                continue
            m = re.fullmatch(r"day=(\d{4}-\d{2}-\d{2})\.parquet", p.name)
            if not m:
                remaining_files += 1
                continue
            file_day = datetime.strptime(m.group(1), "%Y-%m-%d").date()
            if file_day < cutoff:
                fsize = p.stat().st_size
                if not dry_run:
                    p.unlink()
                    parent = p.parent
                    while parent != self.intraday_dir and parent.exists():
                        if any(parent.iterdir()):
                            break
                        parent.rmdir()
                        parent = parent.parent
                deleted_files += 1
                reclaimed_bytes += fsize
            else:
                remaining_files += 1

        return {
            "deleted_files": deleted_files,
            "reclaimed_bytes": reclaimed_bytes,
            "cutoff_day": cutoff_str,
            "remaining_files": remaining_files,
        }

    def cleanup_temp_files(self) -> int:
        """Scan and remove leftover temporary .tmp files across all storage tiers."""
        count = 0
        for root_dir in (
            self.production_dir,
            self.staging_dir,
            self.hot_dir,
            self.cold_dir,
            self.intraday_dir,
        ):
            if not root_dir.exists():
                continue
            for p in root_dir.rglob("*.tmp"):
                try:
                    p.unlink()
                    count += 1
                except Exception as e:
                    logger.warning("Could not unlink temp file %s: %s", p, e)
        return count
