"""Intraday Sina/EastMoney minute bar fetching mixin for AKShareProvider."""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from acquisition.base import RawProviderResponse, VolumeUnit
from acquisition.providers.akshare_helpers import normalize_symbol_parts
from core.entities import Timeframe
from core.exceptions import DataSourceUnavailableError
from core.market_profile import is_index_symbol

logger = logging.getLogger(__name__)
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_AK_INTRADAY_PERIOD_MAP: dict[Timeframe, str] = {
    Timeframe.M1: "1",
    Timeframe.M5: "5",
    Timeframe.M15: "15",
    Timeframe.M30: "30",
    Timeframe.M60: "60",
    Timeframe.H1: "60",
}


class AKShareIntradayMixin:
    """Intraday minute-bar normalization and fetch helpers for `AKShareProvider`."""

    _timeout: float
    @property
    def provider_id(self) -> str:
        raise NotImplementedError

    async def _execute_with_retry_timeout(
        self, timeout_seconds: float | None, func: Any, *args: Any, **kwargs: Any
    ) -> Any: ...

    @staticmethod
    def _normalize_ak_intraday_df(
        df: pd.DataFrame,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        """Convert AKShare Sina/EM minute DataFrame (`Asia/Shanghai`) into normalized UTC schema."""
        if df is None or getattr(df, "empty", True):
            return pd.DataFrame()
        col_map = {
            "day": "ts",
            "时间": "ts",
            "datetime": "ts",
            "date": "ts",
            "开盘": "open",
            "收盘": "close",
            "最高": "high",
            "最低": "low",
            "成交量": "volume",
            "成交额": "amount",
        }
        work = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns}).copy()
        if "ts" not in work.columns or "close" not in work.columns:
            return pd.DataFrame()

        parsed = pd.to_datetime(work["ts"], errors="coerce")
        valid_mask = parsed.notna()
        if not bool(valid_mask.any()):
            return pd.DataFrame()
        work = work.loc[valid_mask].copy()
        parsed = parsed.loc[valid_mask]
        if parsed.dt.tz is None:
            parsed = parsed.dt.tz_localize(
                _SHANGHAI_TZ, ambiguous="infer", nonexistent="shift_forward"
            )
        parsed_utc = parsed.dt.tz_convert(UTC)

        start_utc = start if start.tzinfo else start.replace(tzinfo=UTC)
        end_utc = end if end.tzinfo else end.replace(tzinfo=UTC)
        if end_utc.hour == 0 and end_utc.minute == 0 and end_utc.second == 0:
            end_utc = end_utc.replace(hour=23, minute=59, second=59)

        range_mask = (parsed_utc >= start_utc) & (parsed_utc <= end_utc)
        if not bool(range_mask.any()):
            return pd.DataFrame()
        work = work.loc[range_mask].copy()
        parsed_utc = parsed_utc.loc[range_mask]

        out = pd.DataFrame()
        out["ts"] = parsed_utc.dt.strftime("%Y-%m-%d %H:%M:%S+00:00")
        for col in ("open", "high", "low", "close", "volume"):
            out[col] = pd.to_numeric(work[col], errors="coerce") if col in work.columns else 0.0
        if "amount" in work.columns:
            out["amount"] = pd.to_numeric(work["amount"], errors="coerce").fillna(0.0)
        else:
            out["amount"] = (out["close"].fillna(0.0) * out["volume"].fillna(0.0)).round(4)
        out = (
            out.dropna(subset=["open", "high", "low", "close"])
            .drop_duplicates(subset=["ts"], keep="last")
            .sort_values("ts")
            .reset_index(drop=True)
        )
        return out

    async def _fetch_intraday_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        """Fetch CN A-share / index intraday minute bars via Sina first, EastMoney fallback."""
        period = _AK_INTRADAY_PERIOD_MAP.get(timeframe)
        if not period:
            raise ValueError(f"Timeframe '{timeframe}' is not supported by AKShareProvider")

        import akshare as ak

        code, exchange = normalize_symbol_parts(symbol)
        if exchange not in {"SH", "SZ", "BJ"}:
            raise DataSourceUnavailableError(
                self.provider_id,
                f"AKShare intraday only supports CN symbols, got {symbol}",
            )

        sina_prefix = "bj" if exchange == "BJ" else ("sh" if exchange == "SH" else "sz")
        sina_symbol = f"{sina_prefix}{code}"
        t0 = time.perf_counter()
        req_ts = datetime.now(UTC)
        is_idx = is_index_symbol(symbol)
        sub_errors: list[str] = []
        raw_df = pd.DataFrame()
        source_interface = ""
        volume_unit = VolumeUnit.SHARE

        # 1. Primary CN minute route: Sina stock_zh_a_hist_min_sina (avoids push2 throttling)
        sina_func = getattr(
            ak, "stock_zh_a_hist_min_sina", getattr(ak, "stock_zh_a_minute", None)
        )
        if callable(sina_func):
            sina_name = str(getattr(sina_func, "__name__", "stock_zh_a_hist_min_sina"))
            try:
                sina_df = await self._execute_with_retry_timeout(
                    min(self._timeout, 12.0),
                    sina_func,
                    symbol=sina_symbol,
                    period=period,
                    adjust="",
                )
                norm_sina = self._normalize_ak_intraday_df(sina_df, start, end)
                if not norm_sina.empty:
                    raw_df = norm_sina
                    source_interface = f"ak.{sina_name}"
                else:
                    sub_errors.append(f"{sina_name}: empty rows")
            except Exception as exc:
                sub_errors.append(f"{sina_name}: {exc}")
                logger.debug("Sina minute fallback failed for %s (%s): %s", symbol, period, exc)

        # 2. Secondary CN route: EastMoney min endpoint (auto-skipped during cooldown)
        if raw_df.empty:
            em_func = (
                getattr(ak, "index_zh_hist_min_em", getattr(ak, "index_zh_a_hist_min_em", None))
                if is_idx
                else getattr(ak, "stock_zh_a_hist_min_em", None)
            )
            if callable(em_func):
                em_name = str(getattr(em_func, "__name__", "hist_min_em"))
                try:
                    start_sh = (
                        start if start.tzinfo else start.replace(tzinfo=UTC)
                    ).astimezone(_SHANGHAI_TZ)
                    end_sh = (
                        end if end.tzinfo else end.replace(tzinfo=UTC)
                    ).astimezone(_SHANGHAI_TZ)
                    kwargs: dict[str, Any] = {
                        "symbol": code,
                        "period": period,
                        "start_date": start_sh.strftime("%Y-%m-%d %H:%M:%S"),
                        "end_date": end_sh.strftime("%Y-%m-%d %H:%M:%S"),
                    }
                    if not is_idx:
                        kwargs["adjust"] = ""
                    em_df = await self._execute_with_retry_timeout(
                        min(self._timeout, 12.0),
                        em_func,
                        **kwargs,
                    )
                    norm_em = self._normalize_ak_intraday_df(em_df, start, end)
                    if not norm_em.empty:
                        raw_df = norm_em
                        source_interface = f"ak.{em_name}"
                        volume_unit = VolumeUnit.LOT
                    else:
                        sub_errors.append(f"{em_name}: empty rows")
                except Exception as exc:
                    sub_errors.append(f"{em_name}: {exc}")

        resp_ts = datetime.now(UTC)
        latency_ms = round((time.perf_counter() - t0) * 1000, 2)
        raw_payload = raw_df.to_json(orient="split", date_format="iso") if not raw_df.empty else ""
        err_msg = ""
        if raw_df.empty:
            err_msg = f"No intraday {period}m bars returned for {symbol}: {'; '.join(sub_errors)}"

        return RawProviderResponse(
            symbol=symbol.upper().strip(),
            timeframe=timeframe,
            raw_df=raw_df,
            raw_payload_text=raw_payload,
            source_id=self.provider_id,
            source_interface=source_interface or "akshare:intraday",
            volume_unit=volume_unit,
            request_ts=req_ts,
            response_ts=resp_ts,
            latency_ms=latency_ms,
            success=not raw_df.empty,
            error_message=err_msg,
            metadata={"row_count": len(raw_df)},
        )


__all__ = ["AKShareIntradayMixin"]
