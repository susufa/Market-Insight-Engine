"""
src/acquisition/providers/baostock_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
BaoStock historical market data provider adapter (CN_A & INDEX daily bars).
Designed for slow-lane cold-start historical backfills and secondary failover.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.catalog_seed import clean_security_display_name
from acquisition.providers.akshare_provider import normalize_symbol_parts
from acquisition.providers.health import get_provider_rate_limiter
from core.entities import AssetType, ListingStatus, Market, Security, Timeframe
from core.exceptions import DataSourceUnavailableError
from core.executors import run_in_io_executor

logger = logging.getLogger("BaoStockProvider")


def to_baostock_code(symbol: str) -> str:
    """
    Convert canonical symbol (`000001.SH`, `000001.SZ`, `600519.SH`) to BaoStock code.
    Respects explicit exchange suffix first so `000001.SH` -> `sh.000001` (index)
    and `000001.SZ` -> `sz.000001` (stock) never collide.
    """
    code, ex = normalize_symbol_parts(symbol)
    if ex == "SH":
        return f"sh.{code}"
    if ex == "SZ":
        return f"sz.{code}"
    if ex == "BJ":
        return f"bj.{code}"
    if code.startswith(("6", "5", "9")):
        return f"sh.{code}"
    if code.startswith(("0", "3", "2")):
        return f"sz.{code}"
    if code.startswith(("4", "8")):
        return f"bj.{code}"
    return f"sh.{code}"


_BS_SESSION_LOCK = threading.Lock()
_BS_LOGGED_IN: bool = False
_BS_HEALTHY: bool = False


def close_shared_baostock_session() -> None:
    """Log out and reset any active process-wide BaoStock socket session."""
    global _BS_LOGGED_IN, _BS_HEALTHY
    with _BS_SESSION_LOCK:
        if _BS_LOGGED_IN:
            with contextlib.suppress(Exception):
                import baostock as bs  # noqa: PLC0415

                bs.logout()
        _BS_LOGGED_IN = False
        _BS_HEALTHY = False


class BaoStockProvider(BaseProvider):
    """
    BaoStock daily historical provider.
    Uses thread-safe async executor with conservative rate-limiting and safe persistent
    login session reuse (invalidated & recreated cleanly on error or timeout).
    """

    def __init__(
        self,
        requests_per_second: float = 1.5,
        min_request_interval_seconds: float = 0.25,
        max_retries: int = 3,
        request_timeout: float = 20.0,
    ) -> None:
        self._rate_limiter = get_provider_rate_limiter(
            "baostock",
            requests_per_second=requests_per_second,
            min_interval_seconds=min_request_interval_seconds,
        )
        self._max_retries = max_retries
        self._timeout = request_timeout
        self._exec_lock = asyncio.Lock()

    def _ensure_session_unlocked(self, bs: Any) -> None:
        global _BS_LOGGED_IN, _BS_HEALTHY
        with _BS_SESSION_LOCK:
            if _BS_LOGGED_IN and _BS_HEALTHY:
                return
            if _BS_LOGGED_IN:
                with contextlib.suppress(Exception):
                    bs.logout()
                _BS_LOGGED_IN = False
            login_res = bs.login()
            if getattr(login_res, "error_code", "1") != "0":
                _BS_LOGGED_IN = False
                _BS_HEALTHY = False
                raise DataSourceUnavailableError(
                    self.provider_id,
                    f"BaoStock login failed: {getattr(login_res, 'error_msg', 'unknown error')}",
                )
            _BS_LOGGED_IN = True
            _BS_HEALTHY = True

    @staticmethod
    def _invalidate_session(bs: Any | None = None) -> None:
        global _BS_LOGGED_IN, _BS_HEALTHY
        with _BS_SESSION_LOCK:
            _BS_HEALTHY = False
            if _BS_LOGGED_IN and bs is not None:
                with contextlib.suppress(Exception):
                    bs.logout()
            _BS_LOGGED_IN = False

    @property
    def provider_id(self) -> str:
        return "baostock"

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.CN_A, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [
            Timeframe.D1,
            Timeframe.M5,
            Timeframe.M15,
            Timeframe.M30,
            Timeframe.M60,
            Timeframe.H1,
        ]

    def _import_bs(self) -> Any:
        try:
            import baostock as bs

            return bs
        except ImportError as exc:
            raise DataSourceUnavailableError(
                self.provider_id,
                "BaoStock package ('baostock') is not installed in current Python environment.",
            ) from exc

    async def check_health(self) -> bool:
        """Verify BaoStock importability and socket login/logout handshake."""
        try:
            bs = self._import_bs()
        except DataSourceUnavailableError:
            return False

        def _probe() -> bool:
            try:
                self._ensure_session_unlocked(bs)
                return True
            except Exception:
                self._invalidate_session(bs)
                return False

        try:
            async with self._exec_lock:
                return await asyncio.wait_for(
                    run_in_io_executor(_probe),
                    timeout=self._timeout,
                )
        except Exception as exc:
            self._invalidate_session(bs)
            logger.warning("BaoStock health check failed: %s", exc)
            return False

    async def fetch_security_list(self, market: Market) -> list[Security]:
        """Fetch CN_A stock catalog via BaoStock `query_stock_basic`."""
        if market not in self.supported_markets:
            raise ValueError(f"Market '{market}' is not supported by {self.provider_id}")
        bs = self._import_bs()

        def _query() -> list[dict[str, str]]:
            self._ensure_session_unlocked(bs)
            rs = bs.query_stock_basic()
            if getattr(rs, "error_code", "1") != "0":
                self._invalidate_session(bs)
                raise DataSourceUnavailableError(
                    self.provider_id,
                    f"BaoStock query_stock_basic failed: {getattr(rs, 'error_msg', 'unknown')}",
                )
            rows: list[dict[str, str]] = []
            while rs.next():
                row = rs.get_row_data()
                if len(row) >= 6:
                    rows.append(
                        {
                            "code": str(row[0]),
                            "code_name": str(row[1]),
                            "ipoDate": str(row[2]),
                            "outDate": str(row[3]),
                            "type": str(row[4]),
                            "status": str(row[5]),
                        }
                    )
            return rows

        await self._rate_limiter.acquire()
        async with self._exec_lock:
            try:
                rows = await asyncio.wait_for(
                    run_in_io_executor(_query),
                    timeout=max(self._timeout, 45.0),
                )
            except TimeoutError:
                self._invalidate_session(bs)
                raise

        out: list[Security] = []
        for item in rows:
            raw_code = item["code"].strip()
            if "." not in raw_code:
                continue
            prefix, ticker = raw_code.split(".", 1)
            canonical = f"{ticker.zfill(6)}.{prefix.upper()}"
            listed_dt: datetime | None = None
            if item["ipoDate"]:
                try:
                    listed_dt = datetime.fromisoformat(item["ipoDate"]).replace(tzinfo=UTC)
                except ValueError:
                    listed_dt = None
            asset_type = AssetType.INDEX if item["type"] == "2" else AssetType.STOCK
            if market == Market.CN_A and asset_type != AssetType.STOCK:
                continue
            if market == Market.INDEX and asset_type != AssetType.INDEX:
                continue
            clean_name = clean_security_display_name(item["code_name"], canonical) or canonical
            out.append(
                Security(
                    symbol=canonical,
                    name=clean_name,
                    market=market,
                    asset_type=asset_type,
                    listing_status=(
                        ListingStatus.LISTED if item["status"] == "1" else ListingStatus.DELISTED
                    ),
                    listed_date=listed_dt,
                    currency="CNY",
                )
            )
        return out

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        """Fetch raw daily or intraday OHLCV bars from BaoStock (reported in SHARES)."""
        freq_map = {
            Timeframe.D1: "d",
            Timeframe.M5: "5",
            Timeframe.M15: "15",
            Timeframe.M30: "30",
            Timeframe.M60: "60",
            Timeframe.H1: "60",
        }
        if timeframe not in freq_map:
            raise ValueError(f"Timeframe '{timeframe}' is not supported by BaoStockProvider")

        freq = freq_map[timeframe]
        is_intra = timeframe.is_intraday()
        bs = self._import_bs()
        bs_code = to_baostock_code(symbol)
        start_str = start.strftime("%Y-%m-%d")
        end_str = end.strftime("%Y-%m-%d")
        t0 = time.perf_counter()
        req_ts = datetime.now(UTC)
        cn_tz = ZoneInfo("Asia/Shanghai")

        def _query_bars() -> pd.DataFrame:
            self._ensure_session_unlocked(bs)
            fields = (
                "date,time,open,high,low,close,volume,amount"
                if is_intra
                else "date,open,high,low,close,volume,amount"
            )
            rs = bs.query_history_k_data_plus(
                bs_code,
                fields,
                start_date=start_str,
                end_date=end_str,
                frequency=freq,
                adjustflag="3",
            )
            if getattr(rs, "error_code", "1") != "0":
                err_msg = getattr(rs, "error_msg", "unknown")
                self._invalidate_session(bs)
                raise DataSourceUnavailableError(
                    self.provider_id,
                    f"BaoStock query failed for {symbol}: {err_msg}",
                )
            records: list[list[Any]] = []
            while rs.next():
                records.append(rs.get_row_data())
            if not records:
                return pd.DataFrame()
            df = pd.DataFrame(records, columns=rs.fields)
            if is_intra and "time" in df.columns:
                # BaoStock minute `time` format: YYYYMMDDHHMMSSfff in Asia/Shanghai
                utc_stamps: list[str] = []
                for row_d, row_t in zip(df["date"].tolist(), df["time"].tolist(), strict=False):
                    t_digits = "".join(ch for ch in str(row_t) if ch.isdigit())
                    if len(t_digits) >= 14:
                        local_dt = datetime.strptime(t_digits[:14], "%Y%m%d%H%M%S").replace(
                            tzinfo=cn_tz
                        )
                    elif len(t_digits) >= 12:
                        local_dt = datetime.strptime(t_digits[:12], "%Y%m%d%H%M").replace(
                            tzinfo=cn_tz
                        )
                    else:
                        local_dt = datetime.strptime(str(row_d)[:10], "%Y-%m-%d").replace(
                            tzinfo=cn_tz
                        )
                    utc_stamps.append(
                        local_dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S+00:00")
                    )
                df["date"] = utc_stamps
            for col in ("open", "high", "low", "close", "volume", "amount"):
                if col in df.columns:
                    df[col] = pd.to_numeric(df[col], errors="coerce")
            return df.dropna(subset=["close", "volume"])

        last_err: Exception | None = None
        df = pd.DataFrame()
        for attempt in range(1, self._max_retries + 1):
            await self._rate_limiter.acquire()
            try:
                async with self._exec_lock:
                    df = await asyncio.wait_for(
                        run_in_io_executor(_query_bars),
                        timeout=self._timeout,
                    )
                break
            except TimeoutError as te:
                last_err = te
                self._invalidate_session(bs)
                if attempt >= self._max_retries:
                    raise DataSourceUnavailableError(
                        self.provider_id,
                        f"BaoStock fetch timed out for {symbol}: {last_err}",
                    ) from te
                await asyncio.sleep(0.5 * (2 ** (attempt - 1)))
            except Exception as exc:
                last_err = exc
                self._invalidate_session(bs)
                if attempt >= self._max_retries:
                    raise DataSourceUnavailableError(
                        self.provider_id,
                        f"BaoStock fetch failed for {symbol}: {last_err}",
                    ) from exc
                await asyncio.sleep(0.5 * (2 ** (attempt - 1)))

        t1 = time.perf_counter()
        resp_ts = datetime.now(UTC)
        raw_payload = df.to_json(orient="split", date_format="iso") if not df.empty else ""
        return RawProviderResponse(
            symbol=symbol.upper().strip(),
            timeframe=timeframe,
            raw_df=df,
            raw_payload_text=raw_payload,
            source_id=self.provider_id,
            source_interface=(
                "baostock:query_history_k_data_plus"
                if timeframe == Timeframe.D1
                else f"baostock:query_history_{freq}m"
            ),
            volume_unit=VolumeUnit.SHARE,
            request_ts=req_ts,
            response_ts=resp_ts,
            latency_ms=(t1 - t0) * 1000.0,
            success=not df.empty,
            metadata={"row_count": len(df)},
        )
