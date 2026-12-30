"""
src/acquisition/normalizer.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Single-responsibility engine for data cleaning, volume normalization,
VWAP sanity checking, and deterministic MarketBar assembly.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime

import numpy as np
import pandas as pd

from acquisition.base import RawProviderResponse, VolumeNormalizationSpec, VolumeUnit
from core.entities import AdjustType, DataOrigin, MarketBar
from core.exceptions import DataQualityError, DataSourceSchemaChangedError

logger = logging.getLogger("BarNormalizer")


class BarNormalizer:
    """
    Standardizes raw provider responses into verified, normalized MarketBars.
    Strictly owns volume conversion logic and prevents double conversion.
    """

    @staticmethod
    def _parse_timestamps_vectorized(series: pd.Series) -> pd.Series:
        """Parse string / date / datetime column into UTC-aware pandas timestamps vectorially."""
        if pd.api.types.is_datetime64_any_dtype(series):
            if series.dt.tz is None:
                return series.dt.tz_localize(UTC)
            return series.dt.tz_convert(UTC)
        cleaned = series.astype(str).str.strip()
        return pd.to_datetime(cleaned, utc=True, format="mixed")

    @classmethod
    def normalize_and_validate(
        cls,
        raw_response: RawProviderResponse,
        expected_symbol: str,
        start: datetime,
        end: datetime,
    ) -> tuple[list[MarketBar], VolumeNormalizationSpec]:
        """
        Normalize raw provider dataframe into validated MarketBar entities.

        Uses vectorized Pandas/NumPy column transforms and batch digesting rather than
        per-row `iterrows()` + per-row SHA-256 calls while preserving full validation parity.
        """
        df = raw_response.raw_df
        if df is None or df.empty:
            empty_spec = VolumeNormalizationSpec(
                raw_volume=0.0,
                raw_volume_unit=raw_response.volume_unit,
                normalized_volume=0.0,
                unit_conversion_factor=100.0 if raw_response.volume_unit == VolumeUnit.LOT else 1.0,
                vwap_ratio=1.0,
                is_validated=True,
            )
            return [], empty_spec

        column_map = {
            "date": "ts",
            "日期": "ts",
            "open": "open",
            "开盘": "open",
            "high": "high",
            "最高": "high",
            "low": "low",
            "最低": "low",
            "close": "close",
            "收盘": "close",
            "volume": "volume",
            "成交量": "volume",
            "amount": "amount",
            "成交额": "amount",
        }

        work_df = df.copy()
        matched_cols = {k: v for k, v in column_map.items() if k in work_df.columns}
        if matched_cols:
            work_df = work_df.rename(columns=matched_cols)

        required = ["ts", "open", "high", "low", "close", "volume", "amount"]
        missing = [col for col in required if col not in work_df.columns]
        if missing:
            raise DataSourceSchemaChangedError(
                raw_response.source_id,
                f"Missing required columns in raw response for {expected_symbol}: {missing}",
            )

        unit = raw_response.volume_unit
        if unit == VolumeUnit.LOT:
            factor = 100.0
        elif unit == VolumeUnit.SHARE:
            factor = 1.0
        else:
            raise ValueError(f"Unsupported volume unit: {unit}")

        open_all = pd.to_numeric(work_df["open"], errors="coerce").to_numpy(dtype=np.float64)
        high_all = pd.to_numeric(work_df["high"], errors="coerce").to_numpy(dtype=np.float64)
        low_all = pd.to_numeric(work_df["low"], errors="coerce").to_numpy(dtype=np.float64)
        close_all = pd.to_numeric(work_df["close"], errors="coerce").to_numpy(dtype=np.float64)
        vol_all = pd.to_numeric(work_df["volume"], errors="coerce").to_numpy(dtype=np.float64)
        amt_all = pd.to_numeric(work_df["amount"], errors="coerce").to_numpy(dtype=np.float64)

        total_raw_vol = float(np.nansum(vol_all))
        total_amount = float(np.nansum(amt_all))
        avg_close = float(np.nanmean(close_all)) if len(close_all) > 0 else 1.0

        vwap_ratio = 1.0
        if total_raw_vol > 0 and total_amount > 0 and avg_close > 0:
            raw_ratio = total_amount / (total_raw_vol * avg_close)
            if unit == VolumeUnit.LOT:
                vwap_ratio = raw_ratio / 100.0
                if raw_ratio < 2.0:
                    logger.warning(
                        "Volume unit anomaly for %s: declared LOT but raw_ratio=%.2f < 2.0!",
                        expected_symbol,
                        raw_ratio,
                    )
            else:
                vwap_ratio = raw_ratio
                if raw_ratio > 50.0:
                    logger.warning(
                        "Volume unit anomaly for %s: declared SHARE but raw_ratio=%.2f > 50.0!",
                        expected_symbol,
                        raw_ratio,
                    )

        canonical_sym = expected_symbol.upper().strip()
        start_utc = start.replace(tzinfo=UTC) if start.tzinfo is None else start.astimezone(UTC)
        end_utc = end.replace(tzinfo=UTC) if end.tzinfo is None else end.astimezone(UTC)

        ts_utc = cls._parse_timestamps_vectorized(work_df["ts"])
        start_ts = pd.Timestamp(start_utc)
        end_ts = pd.Timestamp(end_utc)
        in_window = (ts_utc >= start_ts) & (ts_utc <= end_ts)

        if not bool(in_window.any()):
            return [], VolumeNormalizationSpec(
                raw_volume=total_raw_vol,
                raw_volume_unit=unit,
                normalized_volume=total_raw_vol * factor,
                normalized_volume_unit=VolumeUnit.SHARE,
                unit_conversion_factor=factor,
                vwap_ratio=vwap_ratio,
                is_validated=True,
            )

        mask = in_window.to_numpy(dtype=bool)
        ts_filtered = ts_utc.iloc[mask]
        open_f = open_all[mask].copy()
        high_f = high_all[mask].copy()
        low_f = low_all[mask].copy()
        close_f = close_all[mask].copy()
        vol_f = vol_all[mask].copy()
        amt_f = amt_all[mask].copy()

        # Chronological stable sort across columns
        ts_ns = ts_filtered.astype("int64").to_numpy()
        order = np.argsort(ts_ns, kind="mergesort")
        ts_sorted = ts_filtered.iloc[order]
        open_f = open_f[order]
        high_f = high_f[order]
        low_f = low_f[order]
        close_f = close_f[order]
        vol_f = vol_f[order]
        amt_f = amt_f[order]
        ts_ns = ts_ns[order]

        # Vectorized NaN / Inf check (ACQ-01)
        nan_mask = (
            ~np.isfinite(open_f)
            | ~np.isfinite(high_f)
            | ~np.isfinite(low_f)
            | ~np.isfinite(close_f)
        )
        if bool(nan_mask.any()):
            bad_i = int(np.flatnonzero(nan_mask)[0])
            raise DataQualityError(
                canonical_sym,
                f"Non-numeric or non-finite OHLC at {ts_sorted.iloc[bad_i]}: "
                f"O={open_f[bad_i]}, H={high_f[bad_i]}, L={low_f[bad_i]}, C={close_f[bad_i]}",
            )

        neg_mask = (open_f < 0) | (high_f < 0) | (low_f < 0) | (close_f < 0)
        if bool(neg_mask.any()):
            bad_i = int(np.flatnonzero(neg_mask)[0])
            raise DataQualityError(
                canonical_sym,
                f"Negative price at {ts_sorted.iloc[bad_i].to_pydatetime()}: "
                f"O={open_f[bad_i]}, H={high_f[bad_i]}, L={low_f[bad_i]}, C={close_f[bad_i]}",
            )

        nonpos_mask = (open_f <= 0) | (high_f <= 0) | (low_f <= 0) | (close_f <= 0)
        if bool(nonpos_mask.any()):
            bad_i = int(np.flatnonzero(nonpos_mask)[0])
            raise DataQualityError(
                canonical_sym,
                f"Non-positive price at {ts_sorted.iloc[bad_i].to_pydatetime()}: "
                f"O={open_f[bad_i]}, H={high_f[bad_i]}, L={low_f[bad_i]}, C={close_f[bad_i]}",
            )

        if bool(np.isinf(vol_f).any()) or bool(np.isinf(amt_f).any()):
            bad_i = int(np.flatnonzero(np.isinf(vol_f) | np.isinf(amt_f))[0])
            raise DataQualityError(
                canonical_sym,
                f"Non-finite volume/amount at {ts_sorted.iloc[bad_i]}: "
                f"V={vol_f[bad_i]}, A={amt_f[bad_i]}",
            )
        np.nan_to_num(vol_f, copy=False, nan=0.0)
        np.nan_to_num(amt_f, copy=False, nan=0.0)
        np.maximum(vol_f, 0.0, out=vol_f)
        np.maximum(amt_f, 0.0, out=amt_f)

        norm_vol = vol_f * factor
        zv_mask = norm_vol <= 0.0
        if bool(zv_mask.any()):
            norm_vol[zv_mask] = 0.0
            amt_f[zv_mask] = 0.0
            # Preserve real OHLC for zero-volume index bars (ACQ-03).
            from core.market_profile import is_index_symbol  # noqa: PLC0415

            if not is_index_symbol(canonical_sym):
                open_f[zv_mask] = close_f[zv_mask]
                high_f[zv_mask] = close_f[zv_mask]
                low_f[zv_mask] = close_f[zv_mask]

        geom_bad = (high_f < np.maximum(open_f, close_f) - 1e-9) | (
            low_f > np.minimum(open_f, close_f) + 1e-9
        )
        if bool(geom_bad.any()):
            bad_i = int(np.flatnonzero(geom_bad)[0])
            raise DataQualityError(
                canonical_sym,
                f"OHLC geometry violation at {ts_sorted.iloc[bad_i].to_pydatetime()}: "
                f"O={open_f[bad_i]}, H={high_f[bad_i]}, L={low_f[bad_i]}, C={close_f[bad_i]}",
            )

        # Single batch-level SHA-256 fingerprint across packed numerical columns
        hasher = hashlib.sha256()
        hasher.update(canonical_sym.encode("utf-8"))
        for arr in (ts_ns, open_f, high_f, low_f, close_f, norm_vol, amt_f):
            hasher.update(np.ascontiguousarray(arr).tobytes())
        batch_prefix = hasher.hexdigest()[:10]

        origin = (
            DataOrigin.SYNTHETIC_TEST
            if raw_response.source_id == "mock"
            else DataOrigin.REAL_PROVIDER
        )
        tf_val = raw_response.timeframe
        src_id = raw_response.source_id
        src_iface = raw_response.source_interface
        now_utc = datetime.now(UTC)

        dt_list = ts_sorted.dt.to_pydatetime()
        open_l = open_f.tolist()
        high_l = high_f.tolist()
        low_l = low_f.tolist()
        close_l = close_f.tolist()
        vol_l = norm_vol.tolist()
        amt_l = amt_f.tolist()

        bars = [
            MarketBar.model_construct(
                symbol=canonical_sym,
                timeframe=tf_val,
                adj_type=AdjustType.NONE,
                ts=dt_i.astimezone(UTC) if dt_i.tzinfo is not None else dt_i.replace(tzinfo=UTC),
                open=o_i,
                high=h_i,
                low=l_i,
                close=c_i,
                volume=v_i,
                amount=a_i,
                source_id=src_id,
                data_origin=origin,
                source_interface=src_iface,
                checksum=f"{batch_prefix}{idx:06x}",
                fetched_at=now_utc,
            )
            for idx, (dt_i, o_i, h_i, l_i, c_i, v_i, a_i) in enumerate(
                zip(dt_list, open_l, high_l, low_l, close_l, vol_l, amt_l, strict=True)
            )
        ]

        spec = VolumeNormalizationSpec(
            raw_volume=total_raw_vol,
            raw_volume_unit=unit,
            normalized_volume=total_raw_vol * factor,
            normalized_volume_unit=VolumeUnit.SHARE,
            unit_conversion_factor=factor,
            vwap_ratio=vwap_ratio,
            is_validated=True,
        )
        return bars, spec
