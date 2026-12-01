"""
src/acquisition/providers/akshare_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
AKShare data provider implementation adhering to single-responsibility principle:
retrieves raw market payloads without performing normalization or cleaning.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

import pandas as pd

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.catalog_seed import clean_security_display_name
from core.entities import AssetType, ListingStatus, Market, Security, Timeframe
from core.exceptions import (
    DataSourceRateLimitError,
    DataSourceSchemaChangedError,
    DataSourceUnavailableError,
)

logger = logging.getLogger("AKShareProvider")


def normalize_symbol_parts(symbol: str) -> tuple[str, str]:
    """Split canonical symbol into (code, market_or_exchange)."""
    clean = symbol.upper().strip()
    if "." in clean:
        parts = clean.split(".", 1)
        return parts[0], parts[1]

    if re.match(r"^6\d{5}$", clean):
        return clean, "SH"
    if re.match(r"^(00|30)\d{4}$", clean):
        return clean, "SZ"
    if re.match(r"^(4|8|92)\d{4,5}$", clean):
        return clean, "BJ"
    if re.match(r"^\d{5}$", clean):
        return clean, "HK"
    return clean, ""


class AsyncRateLimiter:
    """Token-bucket / minimum-interval rate limiter."""

    def __init__(
        self,
        requests_per_second: float = 3.0,
        min_interval_seconds: float | None = None,
    ) -> None:
        base_interval = 1.0 / max(requests_per_second, 0.1)
        if min_interval_seconds is not None and min_interval_seconds > 0:
            self.min_interval = max(base_interval, float(min_interval_seconds))
        else:
            self.min_interval = base_interval
        self._last_call = 0.0
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            now = time.monotonic()
            elapsed = now - self._last_call
            if elapsed < self.min_interval:
                await asyncio.sleep(self.min_interval - elapsed)
            self._last_call = time.monotonic()


class AKShareProvider(BaseProvider):
    """
    AKShare market data provider.
    Focuses exclusively on fetching raw responses from external endpoints.
    """

    def __init__(
        self,
        requests_per_second: float = 2.0,
        min_request_interval_seconds: float = 0.25,
        max_retries: int = 3,
        request_timeout: float = 15.0,
        cooling_seconds: float = 60.0,
    ) -> None:
        self._rate_limiter = AsyncRateLimiter(
            requests_per_second=requests_per_second,
            min_interval_seconds=min_request_interval_seconds,
        )
        self._max_retries = max_retries
        self._timeout = request_timeout
        self._cooling_seconds = cooling_seconds
        self._cooling_until: float = 0.0

    @property
    def supports_market_snapshot(self) -> bool:
        return True

    @property
    def provider_id(self) -> str:
        return "akshare"

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.CN_A, Market.CN_HK, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [Timeframe.D1]

    async def _execute_with_retry(
        self,
        func: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """Execute a blocking AKShare call with rate limiting, timeouts, and retries."""
        return await self._execute_with_retry_timeout(None, func, *args, **kwargs)

    async def _execute_with_retry_timeout(
        self,
        timeout_seconds: float | None,
        func: Callable[..., Any],
        *args: Any,
        **kwargs: Any,
    ) -> Any:
        """Execute a blocking AKShare call with optional timeout override and retries."""
        now = time.monotonic()
        if now < self._cooling_until:
            wait_rem = self._cooling_until - now
            raise DataSourceRateLimitError(
                self.provider_id,
                retry_after=wait_rem,
            )

        effective_timeout = self._timeout if timeout_seconds is None else float(timeout_seconds)
        last_error: Exception | None = None
        for attempt in range(1, self._max_retries + 1):
            await self._rate_limiter.acquire()
            try:
                loop = asyncio.get_running_loop()
                return await asyncio.wait_for(
                    loop.run_in_executor(None, lambda: func(*args, **kwargs)),
                    timeout=effective_timeout,
                )
            except TimeoutError as te:
                last_error = te
                logger.warning(
                    "AKShare call %s timed out (attempt %d/%d)",
                    getattr(func, "__name__", str(func)),
                    attempt,
                    self._max_retries,
                )
            except Exception as e:
                last_error = e
                err_msg = str(e)
                if "429" in err_msg or "Too Many Requests" in err_msg:
                    self._cooling_until = time.monotonic() + self._cooling_seconds
                    raise DataSourceRateLimitError(
                        self.provider_id, retry_after=self._cooling_seconds
                    ) from e
                if "临时限流" in err_msg or "断开了连接" in err_msg:
                    raise DataSourceUnavailableError(self.provider_id, err_msg) from e
                logger.warning(
                    "AKShare call %s failed (attempt %d/%d): %s",
                    getattr(func, "__name__", str(func)),
                    attempt,
                    self._max_retries,
                    e,
                )

            if attempt < self._max_retries:
                await asyncio.sleep(0.5 * (2 ** (attempt - 1)))

        raw_err = str(last_error) if last_error else "Max retries exceeded"
        if isinstance(last_error, (ConnectionError, TimeoutError, OSError)):
            raise DataSourceUnavailableError(self.provider_id, raw_err) from last_error
        raise DataSourceUnavailableError(self.provider_id, raw_err)

    async def check_health(self) -> bool:
        """Lightweight connectivity probe."""
        try:
            import akshare as ak

            check_fn = getattr(
                ak, "calendar_trade_date_hist_sina", getattr(ak, "tool_trade_date_hist_sina", None)
            )
            if check_fn is None:
                return False
            df = await self._execute_with_retry(check_fn)
            return df is not None and not df.empty
        except Exception as exc:
            logger.warning("AKShare health check failed: %s", exc)
            return False

    @staticmethod
    def _parse_cn_a_security_df(df: Any) -> list[Security]:
        """Parse CN_A code/name dataframe supporting both `code`/`name` and Chinese headers."""
        if df is None or getattr(df, "empty", True):
            return []
        cols = {str(col).strip(): col for col in df.columns}
        code_col = cols.get("code") or cols.get("代码")
        name_col = cols.get("name") or cols.get("名称")
        if code_col is None or name_col is None:
            return []

        securities: list[Security] = []
        seen: set[str] = set()
        for _, row in df.iterrows():
            raw_code = str(row[code_col]).strip()
            if not raw_code or raw_code.lower() == "nan":
                continue
            code = raw_code.zfill(6)
            _, ex = normalize_symbol_parts(code)
            canonical_symbol = f"{code}.{ex}" if ex else code
            raw_name = str(row[name_col])
            name = clean_security_display_name(raw_name, canonical_symbol) or canonical_symbol
            if canonical_symbol in seen:
                continue
            seen.add(canonical_symbol)
            securities.append(
                Security(
                    symbol=canonical_symbol,
                    name=name,
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                )
            )
        return securities

    async def fetch_security_list(self, market: Market) -> list[Security]:
        """Fetch active securities list for given market."""
        if market not in self.supported_markets:
            raise ValueError(f"Market '{market}' is not supported by {self.provider_id}")

        import akshare as ak

        securities: list[Security] = []

        if market == Market.CN_A:
            list_timeout = max(self._timeout, 25.0)
            code_name_fn = getattr(ak, "stock_info_a_code_name", None)
            if code_name_fn is None:
                raise DataSourceUnavailableError(
                    self.provider_id,
                    "AKShare stock_info_a_code_name is unavailable; falling back to BaoStock.",
                )
            try:
                df = await self._execute_with_retry_timeout(list_timeout, code_name_fn)
                securities = self._parse_cn_a_security_df(df)
            except DataSourceRateLimitError:
                raise
            except Exception as exc:
                raise DataSourceUnavailableError(
                    self.provider_id,
                    f"Fast CN_A catalog stock_info_a_code_name failed: {exc}",
                ) from exc

            if not securities:
                raise DataSourceUnavailableError(
                    self.provider_id,
                    "AKShare stock_info_a_code_name returned empty catalog.",
                )
            return securities

        elif market == Market.CN_HK:
            df = await self._execute_with_retry_timeout(
                max(self._timeout, 45.0), ak.stock_hk_spot_em
            )
            if df is None or df.empty:
                return []
            for _, row in df.iterrows():
                code = str(row["代码"]).strip()
                name = str(row["名称"]).strip()
                securities.append(
                    Security(
                        symbol=f"{code}.HK",
                        name=name,
                        market=Market.CN_HK,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        currency="HKD",
                    )
                )

        elif market == Market.INDEX:
            df = await self._execute_with_retry(ak.stock_zh_index_spot_em)
            if df is None or df.empty:
                return []
            for _, row in df.iterrows():
                code = str(row["代码"]).strip()
                name = str(row["名称"]).strip()
                _, ex = normalize_symbol_parts(code)
                canonical_symbol = f"{code}.{ex}" if ex else f"{code}.INDEX"
                securities.append(
                    Security(
                        symbol=canonical_symbol,
                        name=name,
                        market=Market.INDEX,
                        asset_type=AssetType.INDEX,
                        listing_status=ListingStatus.LISTED,
                        currency="CNY",
                    )
                )

        return securities

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        """
        Fetch raw bar data from AKShare without performing normalization.
        Declares exact raw VolumeUnit for BarNormalizer processing.
        """
        if timeframe != Timeframe.D1:
            raise ValueError(f"Timeframe '{timeframe}' is not supported by AKShareProvider")

        import akshare as ak

        code, exchange = normalize_symbol_parts(symbol)
        start_str = start.strftime("%Y%m%d")
        end_str = end.strftime("%Y%m%d")
        t0 = time.perf_counter()
        req_ts = datetime.now(UTC)

        source_interface = ""
        volume_unit = VolumeUnit.SHARE
        df: pd.DataFrame | None = None

        if exchange == "HK":
            source_interface = "akshare:stock_hk_hist"
            # EastMoney HK returns volume in individual shares
            volume_unit = VolumeUnit.SHARE
            hk_fn = getattr(ak, "stock_hk_hist_em", getattr(ak, "stock_hk_hist", None))
            if hk_fn is None:
                raise DataSourceUnavailableError(
                    self.provider_id, "HK hist function not found in akshare"
                )
            df = await self._execute_with_retry(
                hk_fn,
                symbol=code,
                period="daily",
                start_date=start_str,
                end_date=end_str,
                adjust="",
            )
        elif exchange == "INDEX" or symbol.endswith(".INDEX"):
            source_interface = "akshare:index_zh_a_hist"
            # EastMoney A-share index returns volume in hands/lots
            volume_unit = VolumeUnit.LOT
            idx_fn = getattr(ak, "index_zh_hist_em", getattr(ak, "index_zh_a_hist", None))
            if idx_fn is None:
                raise DataSourceUnavailableError(
                    self.provider_id, "Index hist function not found in akshare"
                )
            df = await self._execute_with_retry(
                idx_fn,
                symbol=code,
                period="daily",
                start_date=start_str,
                end_date=end_str,
            )
        else:
            # A-Share: Try EastMoney primary first; on outage/limit failover to Sina daily
            em_fn = getattr(ak, "stock_zh_a_hist_em", getattr(ak, "stock_zh_a_hist", None))
            sina_fn = getattr(ak, "stock_zh_a_hist_sina", getattr(ak, "stock_zh_a_daily", None))
            try:
                source_interface = "akshare:stock_zh_a_hist"
                # EastMoney stock_zh_a_hist returns volume in LOTS (手)
                volume_unit = VolumeUnit.LOT
                if em_fn is None:
                    raise DataSourceUnavailableError(
                        self.provider_id, "EastMoney hist function not found"
                    )
                df = await self._execute_with_retry(
                    em_fn,
                    symbol=code,
                    period="daily",
                    start_date=start_str,
                    end_date=end_str,
                    adjust="",
                )
            except (DataSourceUnavailableError, Exception) as em_err:
                if isinstance(em_err, (DataSourceSchemaChangedError, DataSourceRateLimitError)):
                    raise

                logger.warning(
                    "Primary EastMoney 'stock_zh_a_hist' unavailable for %s (%s). "
                    "Attempting secondary failover to Sina 'stock_zh_a_daily'",
                    symbol,
                    em_err,
                )
                self._cooling_until = 0.0
                source_interface = "akshare:stock_zh_a_daily"
                # Sina stock_zh_a_daily returns volume in SHARES (股)
                volume_unit = VolumeUnit.SHARE
                is_sh = exchange == "SH" or code.startswith("6")
                sina_code = f"sh{code}" if is_sh else f"sz{code}"
                if sina_fn is None:
                    raise DataSourceUnavailableError(
                        self.provider_id, "Sina hist function not found"
                    ) from em_err
                df = await self._execute_with_retry(
                    sina_fn,
                    symbol=sina_code,
                    adjust="",
                )

        t1 = time.perf_counter()
        resp_ts = datetime.now(UTC)
        latency = (t1 - t0) * 1000.0

        if df is None:
            df = pd.DataFrame()

        raw_payload = df.to_json(orient="split", date_format="iso") if not df.empty else ""

        return RawProviderResponse(
            symbol=symbol.upper().strip(),
            timeframe=timeframe,
            raw_df=df,
            raw_payload_text=raw_payload,
            source_id=self.provider_id,
            source_interface=source_interface,
            volume_unit=volume_unit,
            request_ts=req_ts,
            response_ts=resp_ts,
            latency_ms=latency,
            success=not df.empty,
            metadata={"row_count": len(df)},
        )

    async def fetch_market_daily_snapshot(
        self,
        market: Market,
        trade_date: datetime,
    ) -> list[RawProviderResponse]:
        """
        Fast-lane market-wide daily snapshot pull using a single bulk request.
        Maps EastMoney spot columns into daily OHLCV RawProviderResponse frames.
        """
        import akshare as ak

        t0 = time.perf_counter()
        req_ts = datetime.now(UTC)

        if market == Market.CN_A:
            spot_fn = getattr(ak, "stock_zh_a_spot_em", None)
            source_interface = "akshare:stock_zh_a_spot_em"
            volume_unit = VolumeUnit.LOT
        elif market == Market.CN_HK:
            spot_fn = getattr(ak, "stock_hk_spot_em", None)
            source_interface = "akshare:stock_hk_spot_em"
            volume_unit = VolumeUnit.SHARE
        elif market == Market.INDEX:
            spot_fn = getattr(ak, "stock_zh_index_spot_em", None)
            source_interface = "akshare:stock_zh_index_spot_em"
            volume_unit = VolumeUnit.LOT
        else:
            return []

        if spot_fn is None:
            raise DataSourceUnavailableError(
                self.provider_id, f"Market snapshot function unavailable for {market.value}"
            )

        df = await self._execute_with_retry_timeout(max(self._timeout, 45.0), spot_fn)
        t1 = time.perf_counter()
        resp_ts = datetime.now(UTC)
        latency = (t1 - t0) * 1000.0

        if df is None or df.empty:
            return []

        date_str = trade_date.astimezone(UTC).strftime("%Y-%m-%d")
        responses: list[RawProviderResponse] = []
        for _, row in df.iterrows():
            raw_code = str(row.get("代码", "")).strip()
            if not raw_code or raw_code.lower() == "nan":
                continue
            if market == Market.CN_HK:
                canonical_sym = f"{raw_code.zfill(5)}.HK"
            elif market == Market.INDEX:
                _, ex = normalize_symbol_parts(raw_code)
                canonical_sym = f"{raw_code}.{ex}" if ex else f"{raw_code}.INDEX"
            else:
                code = raw_code.zfill(6)
                _, ex = normalize_symbol_parts(code)
                canonical_sym = f"{code}.{ex}" if ex else code

            try:
                close_v = float(row.get("最新价", row.get("收盘", 0.0)))
                open_v = float(row.get("今开", row.get("开盘", close_v)))
                high_v = float(row.get("最高", max(open_v, close_v)))
                low_v = float(row.get("最低", min(open_v, close_v)))
                vol_v = float(row.get("成交量", 0.0))
                amt_v = float(row.get("成交额", 0.0))
            except (TypeError, ValueError):
                continue

            if not (close_v > 0 and open_v > 0 and high_v > 0 and low_v > 0 and vol_v >= 0):
                continue
            if any(pd.isna(v) for v in (close_v, open_v, high_v, low_v, vol_v, amt_v)):
                continue

            bar_df = pd.DataFrame(
                [
                    {
                        "date": date_str,
                        "open": open_v,
                        "high": high_v,
                        "low": low_v,
                        "close": close_v,
                        "volume": vol_v,
                        "amount": amt_v,
                    }
                ]
            )
            responses.append(
                RawProviderResponse(
                    symbol=canonical_sym,
                    timeframe=Timeframe.D1,
                    raw_df=bar_df,
                    raw_payload_text="",
                    source_id=self.provider_id,
                    source_interface=source_interface,
                    volume_unit=volume_unit,
                    request_ts=req_ts,
                    response_ts=resp_ts,
                    latency_ms=latency,
                    success=True,
                    metadata={"row_count": 1, "fast_lane_snapshot": True},
                )
            )
        return responses
