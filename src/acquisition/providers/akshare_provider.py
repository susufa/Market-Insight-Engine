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
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.catalog_seed import clean_security_display_name
from config import get_settings
from core.entities import AssetType, ListingStatus, Market, Security, Timeframe
from core.exceptions import (
    DataSourceRateLimitError,
    DataSourceSchemaChangedError,
    DataSourceUnavailableError,
)
from core.market_profile import is_index_symbol, normalize_symbol

logger = logging.getLogger("AKShareProvider")
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_AK_INTRADAY_PERIOD_MAP: dict[Timeframe, str] = {
    Timeframe.M1: "1",
    Timeframe.M5: "5",
    Timeframe.M15: "15",
    Timeframe.M30: "30",
    Timeframe.M60: "60",
    Timeframe.H1: "60",
}

_EM_COOLING_LOCK = threading.Lock()
_EM_PUSH2_COOLING_UNTIL: float = 0.0
_EM_PUSH2_LAST_REASON: str = ""


def _resolve_em_cooldown_seconds(override: float | None = None) -> float:
    if override is not None:
        return max(0.0, float(override))
    try:
        return max(0.0, float(get_settings().acq_em_cooldown_seconds))
    except Exception:
        return 300.0


def trigger_eastmoney_cooldown(seconds: float | None = None, reason: str = "") -> float:
    """Place process-wide EastMoney `push2` endpoints into temporary circuit-breaker cooldown."""
    global _EM_PUSH2_COOLING_UNTIL, _EM_PUSH2_LAST_REASON
    dur = _resolve_em_cooldown_seconds(seconds)
    until = time.monotonic() + dur
    with _EM_COOLING_LOCK:
        _EM_PUSH2_COOLING_UNTIL = max(_EM_PUSH2_COOLING_UNTIL, until)
        if reason:
            _EM_PUSH2_LAST_REASON = reason[:240]
        return max(0.0, _EM_PUSH2_COOLING_UNTIL - time.monotonic())


def is_eastmoney_in_cooldown() -> tuple[bool, float, str]:
    """Return `(active, remaining_seconds, last_reason)` for EastMoney `push2` cooldown."""
    now = time.monotonic()
    with _EM_COOLING_LOCK:
        rem = _EM_PUSH2_COOLING_UNTIL - now
        if rem > 0:
            return True, rem, _EM_PUSH2_LAST_REASON
        return False, 0.0, ""


def reset_eastmoney_cooldown() -> None:
    """Clear EastMoney `push2` circuit-breaker cooldown (primarily for deterministic tests)."""
    global _EM_PUSH2_COOLING_UNTIL, _EM_PUSH2_LAST_REASON
    with _EM_COOLING_LOCK:
        _EM_PUSH2_COOLING_UNTIL = 0.0
        _EM_PUSH2_LAST_REASON = ""


def _is_eastmoney_func(func: Callable[..., Any]) -> bool:
    name = str(getattr(func, "__name__", "")).lower()
    return (
        name.endswith("_em")
        or "_em_" in name
        or any(
            tok in name
            for tok in ("index_zh_a_hist", "index_zh_hist", "stock_zh_a_hist", "stock_hk_hist")
        )
    )


def _is_em_disconnect_or_rate_limit(exc: Exception) -> bool:
    if isinstance(exc, DataSourceRateLimitError):
        return True
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(
        tok in msg
        for tok in (
            "remotedisconnected",
            "connection aborted",
            "connectionreseterror",
            "remote end closed",
            "incompleteread",
            "429",
            "too many requests",
            "临时限流",
            "断开了连接",
            "push2",
        )
    )


def _filter_df_by_date_range(df: Any, start: datetime, end: datetime) -> pd.DataFrame:
    """Slice raw DataFrame rows cleanly to `[start.date(), end.date()]` when date col exists."""
    if df is None or getattr(df, "empty", True):
        return pd.DataFrame()
    out = df.copy()
    date_col = next((c for c in ("date", "日期", "trade_date", "ts") if c in out.columns), None)
    if date_col is None:
        return out
    parsed = pd.to_datetime(out[date_col], errors="coerce")
    mask = parsed.notna() & (parsed.dt.date >= start.date()) & (parsed.dt.date <= end.date())
    return out.loc[mask].reset_index(drop=True)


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
        return [Market.CN_A, Market.CN_HK, Market.US, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [
            Timeframe.M1,
            Timeframe.M5,
            Timeframe.M15,
            Timeframe.M30,
            Timeframe.M60,
            Timeframe.H1,
            Timeframe.D1,
        ]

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
        is_em = _is_eastmoney_func(func)
        if is_em:
            em_active, em_rem, em_reason = is_eastmoney_in_cooldown()
            if em_active:
                raise DataSourceRateLimitError(
                    self.provider_id,
                    retry_after=em_rem,
                ) if not em_reason else DataSourceUnavailableError(
                    self.provider_id,
                    f"EastMoney push2 circuit-breaker active ({em_rem:.0f}s left): {em_reason}",
                )
        else:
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
                if is_em and _is_em_disconnect_or_rate_limit(e):
                    cooldown_left = trigger_eastmoney_cooldown(reason=err_msg or type(e).__name__)
                    logger.warning(
                        "EastMoney endpoint %s tripped push2 circuit-breaker (%.0fs cooldown): %s",
                        getattr(func, "__name__", str(func)),
                        cooldown_left,
                        err_msg or type(e).__name__,
                    )
                    raise DataSourceUnavailableError(
                        self.provider_id,
                        f"EastMoney rate-limited/disconnected ({err_msg or type(e).__name__}); "
                        f"cooldown {cooldown_left:.0f}s engaged",
                    ) from e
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
                if code.upper().startswith(("SH", "SZ", "BJ")) or "." in code:
                    canonical_symbol = normalize_symbol(code)
                else:
                    idx_code = code.zfill(6)
                    if idx_code.startswith("000"):
                        canonical_symbol = f"{idx_code}.SH"
                    elif idx_code.startswith("399"):
                        canonical_symbol = f"{idx_code}.SZ"
                    elif idx_code.startswith("899"):
                        canonical_symbol = f"{idx_code}.BJ"
                    else:
                        canonical_symbol = f"{idx_code}.INDEX"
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
            return await self._fetch_intraday_raw_bars(symbol, timeframe, start, end)

        import akshare as ak

        code, exchange = normalize_symbol_parts(symbol)
        start_str = start.strftime("%Y%m%d")
        end_str = end.strftime("%Y%m%d")
        t0 = time.perf_counter()
        req_ts = datetime.now(UTC)

        source_interface = ""
        volume_unit = VolumeUnit.SHARE
        df: pd.DataFrame | None = None
        is_idx = is_index_symbol(symbol)
        sub_errors: list[str] = []

        if exchange in ("US", "NASDAQ", "NYSE", "N", "O") or (
            is_idx and exchange == "US"
        ):
            if is_idx:
                raise DataSourceUnavailableError(
                    self.provider_id,
                    f"US benchmark index {symbol} is handled by YahooFinanceProvider (not AKShare)",
                )
            us_fn = getattr(ak, "stock_us_daily", None)
            if us_fn is None:
                raise DataSourceUnavailableError(
                    self.provider_id, f"Sina stock_us_daily unavailable for {symbol}"
                )
            source_interface = "akshare:stock_us_daily"
            volume_unit = VolumeUnit.SHARE
            sina_us_sym = code.replace("-", ".").upper()
            raw_us_df = await self._execute_with_retry(us_fn, symbol=sina_us_sym, adjust="")
            df = _filter_df_by_date_range(raw_us_df, start, end)
            if df.empty:
                sub_errors.append(f"stock_us_daily returned 0 rows for {symbol}")
        elif exchange == "HK" and not is_idx:
            # Prefer Sina HK daily (`stock_hk_daily`) first to bypass EastMoney push2 limits;
            # fall back to EastMoney `stock_hk_hist` only if Sina fails and push2 is healthy.
            volume_unit = VolumeUnit.SHARE
            hk_code_5 = code.zfill(5)
            sina_hk_fn = getattr(ak, "stock_hk_daily", None)
            if sina_hk_fn is not None:
                try:
                    source_interface = "akshare:stock_hk_daily"
                    raw_hk = await self._execute_with_retry(
                        sina_hk_fn, symbol=hk_code_5, adjust=""
                    )
                    df = _filter_df_by_date_range(raw_hk, start, end)
                    if df.empty:
                        sub_errors.append(f"stock_hk_daily returned 0 rows for {symbol}")
                except Exception as sina_err:
                    sub_errors.append(f"stock_hk_daily failed: {sina_err}")
                    logger.warning("Sina stock_hk_daily failed for %s (%s)", symbol, sina_err)
            else:
                sub_errors.append("stock_hk_daily not available in akshare")

            if (df is None or df.empty):
                em_active, em_rem, _ = is_eastmoney_in_cooldown()
                hk_em_fn = getattr(ak, "stock_hk_hist_em", getattr(ak, "stock_hk_hist", None))
                if not em_active and hk_em_fn is not None:
                    try:
                        source_interface = "akshare:stock_hk_hist"
                        df = await self._execute_with_retry(
                            hk_em_fn,
                            symbol=hk_code_5,
                            period="daily",
                            start_date=start_str,
                            end_date=end_str,
                            adjust="",
                        )
                        if df is None or df.empty:
                            sub_errors.append(f"stock_hk_hist returned 0 rows for {symbol}")
                    except Exception as em_hk_err:
                        sub_errors.append(f"stock_hk_hist failed: {em_hk_err}")
                elif em_active:
                    sub_errors.append(f"stock_hk_hist skipped (push2 cooldown {em_rem:.0f}s)")
                if (df is None or df.empty) and sub_errors:
                    raise DataSourceUnavailableError(
                        self.provider_id, "; ".join(sub_errors)
                    )
        elif is_idx:
            # Strict index isolation: NEVER route indices to stock endpoints (`stock_zh_a_hist`).
            if exchange == "HK":
                raise DataSourceUnavailableError(
                    self.provider_id,
                    f"HK index {symbol} is handled by YahooFinanceProvider (not AKShare)",
                )
            volume_unit = VolumeUnit.LOT
            idx_fn = getattr(ak, "index_zh_hist_em", getattr(ak, "index_zh_a_hist", None))
            idx_prefix = "sz" if exchange == "SZ" else "bj" if exchange == "BJ" else "sh"
            # Heterogeneous cross-source index failover: Sina `stock_zh_index_daily` (NOT _em)
            sina_idx_fn = getattr(ak, "stock_zh_index_daily", None)
            em_active, em_rem, _ = is_eastmoney_in_cooldown()
            if not em_active and idx_fn is not None:
                try:
                    source_interface = "akshare:index_zh_a_hist"
                    df = await self._execute_with_retry(
                        idx_fn,
                        symbol=code,
                        period="daily",
                        start_date=start_str,
                        end_date=end_str,
                    )
                    if df is None or df.empty:
                        sub_errors.append(f"index_zh_a_hist returned 0 rows for {symbol}")
                except (DataSourceSchemaChangedError, DataSourceRateLimitError) as crit:
                    sub_errors.append(f"index_zh_a_hist rate-limit/schema: {crit}")
                    raise
                except Exception as exc:
                    if _is_em_disconnect_or_rate_limit(exc):
                        trigger_eastmoney_cooldown(reason=str(exc) or type(exc).__name__)
                    sub_errors.append(f"index_zh_a_hist: {exc}")
                    logger.warning(
                        "Primary EastMoney index endpoint failed for %s (%s); "
                        "failing over to Sina stock_zh_index_daily.",
                        symbol,
                        exc,
                    )
            elif em_active:
                sub_errors.append(f"index_zh_a_hist skipped (push2 cooldown {em_rem:.0f}s)")

            if (df is None or df.empty) and sina_idx_fn is not None:
                try:
                    source_interface = "akshare:stock_zh_index_daily"
                    volume_unit = VolumeUnit.SHARE
                    self._cooling_until = 0.0
                    raw_sina_idx = await self._execute_with_retry(
                        sina_idx_fn,
                        symbol=f"{idx_prefix}{code}",
                    )
                    df = _filter_df_by_date_range(raw_sina_idx, start, end)
                    if df.empty:
                        sub_errors.append(f"stock_zh_index_daily returned 0 rows for {symbol}")
                except (DataSourceSchemaChangedError, DataSourceRateLimitError):
                    raise
                except Exception as idx_fallback_err:
                    sub_errors.append(f"stock_zh_index_daily: {idx_fallback_err}")
                    raise DataSourceUnavailableError(
                        self.provider_id,
                        f"Index endpoints unavailable for {symbol}: {'; '.join(sub_errors)}",
                    ) from idx_fallback_err
            elif df is None and idx_fn is None and sina_idx_fn is None:
                raise DataSourceUnavailableError(
                    self.provider_id, f"Index hist functions not found in akshare for {symbol}"
                )
            elif (df is None or df.empty) and sub_errors:
                raise DataSourceUnavailableError(self.provider_id, "; ".join(sub_errors))
        else:
            # Genuine CN_A equity (000001.SZ Ping An Bank, 600519.SH Moutai, etc.)
            if exchange not in ("SH", "SZ", "BJ", ""):
                raise DataSourceUnavailableError(
                    self.provider_id,
                    f"Exchange '{exchange}' for equity {symbol} is not supported by AKShare CN_A.",
                )
            em_fn = getattr(ak, "stock_zh_a_hist_em", getattr(ak, "stock_zh_a_hist", None))
            sina_fn = getattr(ak, "stock_zh_a_hist_sina", getattr(ak, "stock_zh_a_daily", None))
            em_active, em_rem, _ = is_eastmoney_in_cooldown()
            if not em_active and em_fn is not None:
                try:
                    source_interface = "akshare:stock_zh_a_hist"
                    volume_unit = VolumeUnit.LOT
                    df = await self._execute_with_retry(
                        em_fn,
                        symbol=code,
                        period="daily",
                        start_date=start_str,
                        end_date=end_str,
                        adjust="",
                    )
                    if df is None or df.empty:
                        sub_errors.append(f"stock_zh_a_hist returned 0 rows for {symbol}")
                except (DataSourceSchemaChangedError, DataSourceRateLimitError):
                    raise
                except Exception as em_err:
                    sub_errors.append(f"stock_zh_a_hist: {em_err}")
                    logger.warning(
                        "Primary EastMoney 'stock_zh_a_hist' unavailable for %s (%s). "
                        "Attempting secondary failover to Sina 'stock_zh_a_daily'",
                        symbol,
                        em_err,
                    )
            elif em_active:
                sub_errors.append(f"stock_zh_a_hist skipped (push2 cooldown {em_rem:.0f}s)")

            if df is None or df.empty:
                self._cooling_until = 0.0
                source_interface = "akshare:stock_zh_a_daily"
                volume_unit = VolumeUnit.SHARE
                is_sh = exchange == "SH" or (exchange == "" and code.startswith("6"))
                sina_code = f"sh{code}" if is_sh else f"sz{code}"
                if sina_fn is None:
                    raise DataSourceUnavailableError(
                        self.provider_id,
                        "; ".join(sub_errors) if sub_errors else "Sina hist function not found",
                    )
                raw_sina_eq = await self._execute_with_retry(
                    sina_fn,
                    symbol=sina_code,
                    adjust="",
                )
                df = _filter_df_by_date_range(raw_sina_eq, start, end)
                if df.empty:
                    sub_errors.append(f"stock_zh_a_daily returned 0 rows for {symbol}")

        t1 = time.perf_counter()
        resp_ts = datetime.now(UTC)
        latency = (t1 - t0) * 1000.0

        if df is None:
            df = pd.DataFrame()

        raw_payload = df.to_json(orient="split", date_format="iso") if not df.empty else ""
        err_msg = ""
        if df.empty:
            err_msg = (
                "; ".join(sub_errors)
                if sub_errors
                else f"{source_interface or 'akshare'} returned 0 rows for {symbol}"
            )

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
            error_message=err_msg,
            metadata={"row_count": len(df)},
        )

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
                if raw_code.upper().startswith(("SH", "SZ", "BJ")) or "." in raw_code:
                    canonical_sym = normalize_symbol(raw_code)
                else:
                    idx_code = raw_code.zfill(6)
                    if idx_code.startswith("399"):
                        canonical_sym = f"{idx_code}.SZ"
                    elif idx_code.startswith("899"):
                        canonical_sym = f"{idx_code}.BJ"
                    elif idx_code.startswith("000"):
                        # SSE composite indices use 000xxx.SH (never confuse with 000001.SZ bank!)
                        canonical_sym = f"{idx_code}.SH"
                    else:
                        canonical_sym = f"{idx_code}.INDEX"
            else:
                # CN_A stock snapshot: 000001 -> 000001.SZ (Ping An Bank), never 000001.SH
                code = raw_code.zfill(6)
                _, ex = normalize_symbol_parts(code)
                canonical_sym = f"{code}.{ex}" if ex else code
                if is_index_symbol(canonical_sym):
                    continue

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
