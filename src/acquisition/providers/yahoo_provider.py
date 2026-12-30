"""
src/acquisition/providers/yahoo_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Yahoo Finance data provider (`yfinance`) for US, HK, global benchmark indices,
and blue-chip fallback, featuring lossless bidirectional ticker mapping,
exponential backoff with jitter, and optional HTTP/HTTPS proxy pass-through.
"""

from __future__ import annotations

import asyncio
import logging
import os
import random
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.providers.health import get_provider_rate_limiter
from config import get_settings
from core.entities import Market, Timeframe
from core.exceptions import (
    DataSourceRateLimitError,
    DataSourceUnavailableError,
)
from core.executors import run_in_io_executor
from core.market_profile import (
    get_market_profile,
    infer_exchange_code,
    infer_listing_region,
    is_index_symbol,
    to_exchange_trade_date,
)
from core.security import validate_symbol

logger = logging.getLogger("YahooFinanceProvider")

_CANONICAL_TO_YAHOO_INDEX: dict[str, str] = {
    "HSI.HK": "^HSI",
    "HSTECH.HK": "^HSTECH",
    "SPX.US": "^GSPC",
    "NDX.US": "^NDX",
    "DJI.US": "^DJI",
    "IXIC.US": "^IXIC",
    "N225.JP": "^N225",
    "TOPX.JP": "^TOPX",
    "KS11.KR": "^KS11",
    "KQ11.KR": "^KQ11",
    "TWII.TW": "^TWII",
    "000001.SH": "000001.SS",
    "000300.SH": "000300.SS",
    "399001.SZ": "399001.SZ",
    "399006.SZ": "399006.SZ",
}

_INDEX_ALIAS_TO_YAHOO: dict[str, str] = {
    "N225.T": "^N225",
    "KS11.KS": "^KS11",
    "TAIEX.TW": "^TWII",
}

_YAHOO_TO_CANONICAL_INDEX: dict[str, str] = {
    v.upper(): k for k, v in _CANONICAL_TO_YAHOO_INDEX.items()
}

_SUPPORTED_SEARCH_YAHOO_SUFFIXES = frozenset(
    {"HK", "TW", "TWO", "T", "KS", "KQ", "SS", "SZ", "BJ"}
)

_YAHOO_FX_PAIRS: dict[str, str] = {
    "CNY": "USDCNY=X",
    "HKD": "USDHKD=X",
    "TWD": "USDTWD=X",
    "JPY": "USDJPY=X",
    "KRW": "USDKRW=X",
}

_PROXY_ENV_LOCK = threading.Lock()


def to_yahoo_ticker(symbol: str) -> str:
    """
    Convert canonical MIE symbol into a lossless Yahoo Finance ticker.

    Examples:
    - `00700.HK` -> `0700.HK`
    - `09988.HK` -> `9988.HK`
    - `12345.HK` -> `12345.HK`
    - `HSI.HK` -> `^HSI`, `HSTECH.HK` -> `^HSTECH`
    - `AAPL.US` -> `AAPL`, `BRK.B.US` -> `BRK-B`
    - `SPX.US` -> `^GSPC`, `NDX.US` -> `^NDX`, `DJI.US` -> `^DJI`
    - `000001.SH` -> `000001.SS`, `399001.SZ` -> `399001.SZ`
    """
    clean = str(symbol or "").strip().upper()
    if not clean:
        raise ValueError("Symbol must be a non-empty string.")
    if clean in _CANONICAL_TO_YAHOO_INDEX:
        return _CANONICAL_TO_YAHOO_INDEX[clean]
    if clean in _INDEX_ALIAS_TO_YAHOO:
        return _INDEX_ALIAS_TO_YAHOO[clean]

    if "." not in clean:
        return clean

    stem, suffix = clean.rsplit(".", 1)
    if suffix == "HK":
        if re.fullmatch(r"\d+", stem):
            stripped = stem.lstrip("0") or "0"
            yf_code = stripped.zfill(4) if len(stripped) <= 4 else stripped
            return f"{yf_code}.HK"
        return f"{stem}.HK"
    if suffix in ("US", "NASDAQ", "NYSE", "N", "O"):
        return stem.replace(".", "-")
    if suffix == "SH":
        return f"{stem}.SS"
    if suffix in ("SZ", "TW", "TWO", "T", "KS", "KQ"):
        return f"{stem}.{suffix}"
    if suffix == "BJ":
        return f"{stem}.BJ"
    return clean


def from_yahoo_ticker(yahoo_ticker: str) -> str:
    """Convert Yahoo Finance ticker back to MIE canonical `CODE.EXCHANGE` format."""
    raw = str(yahoo_ticker or "").strip().upper()
    if not raw:
        raise ValueError("Yahoo ticker must be a non-empty string.")
    if raw in _YAHOO_TO_CANONICAL_INDEX:
        return _YAHOO_TO_CANONICAL_INDEX[raw]
    if raw.endswith(".HK"):
        code_part = raw[:-3]
        if re.fullmatch(r"\d{1,5}", code_part):
            return f"{code_part.zfill(5)}.HK"
        return raw
    if raw.endswith(".SS"):
        return f"{raw[:-3]}.SH"
    if "." in raw:
        return raw
    # Bare Yahoo ticker (US stock): convert BRK-B -> BRK.B.US
    return f"{raw.replace('-', '.')}.US"


class YahooFinanceProvider(BaseProvider):
    """
    Asynchronous Yahoo Finance provider backed by `yfinance`, supporting
    US equities/ADRs, HKEX equities, global indices, QFQ (`auto_adjust=True`),
    exponential backoff + jitter, and configurable HTTP/HTTPS proxy pass-through.
    """

    def __init__(
        self,
        *,
        requests_per_second: float = 1.5,
        min_request_interval_seconds: float = 0.25,
        max_retries: int = 3,
        request_timeout: float = 20.0,
        proxy_url: str | None = None,
    ) -> None:
        self._rate_limiter = get_provider_rate_limiter(
            "yahoo",
            requests_per_second=requests_per_second,
            min_interval_seconds=min_request_interval_seconds,
        )
        self._max_retries = max(1, int(max_retries))
        self._timeout = max(3.0, float(request_timeout))
        self._proxy_url = (proxy_url or "").strip() or None

    @property
    def provider_id(self) -> str:
        return "yahoo"

    @property
    def supported_markets(self) -> list[Market]:
        return [
            Market.US,
            Market.CN_HK,
            Market.TW,
            Market.JP,
            Market.KR,
            Market.INDEX,
            Market.CN_A,
        ]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [
            Timeframe.D1,
            Timeframe.M1,
            Timeframe.M5,
            Timeframe.M15,
            Timeframe.M30,
            Timeframe.M60,
            Timeframe.H1,
        ]

    def resolve_proxy_url(self) -> str | None:
        """Resolve effective HTTP/HTTPS proxy from instance arg, settings, or env."""
        if self._proxy_url:
            return self._proxy_url
        try:
            cfg = get_settings()
            if cfg.proxy_url and cfg.proxy_url.strip():
                return cfg.proxy_url.strip()
        except (OSError, ValueError, RuntimeError) as exc:
            logger.debug("Yahoo proxy settings lookup failed: %s", exc)
        for env_key in ("MIE_PROXY_URL", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            val = os.getenv(env_key, "").strip()
            if val:
                return val
        return None

    def _import_yf(self) -> Any:
        try:
            import yfinance as yf

            return yf
        except ImportError as exc:
            raise DataSourceUnavailableError(
                self.provider_id,
                "yfinance package is not installed in the active Python environment.",
            ) from exc

    async def check_health(self) -> bool:
        """Verify yfinance is importable and resolves basic metadata/ticker cleanly."""
        try:
            yf = self._import_yf()
        except DataSourceUnavailableError:
            return False

        def _probe() -> bool:
            proxy = self.resolve_proxy_url()
            with _PROXY_ENV_LOCK:
                if proxy:
                    net_cfg = getattr(getattr(yf, "config", None), "network", None)
                    if net_cfg is not None and hasattr(net_cfg, "proxy"):
                        net_cfg.proxy = proxy
                    elif hasattr(yf, "set_config"):
                        yf.set_config(proxy=proxy)
                hist = yf.Ticker("^GSPC").history(period="5d", interval="1d")
                return hist is not None and not hist.empty

        try:
            return bool(
                await asyncio.wait_for(
                    run_in_io_executor(_probe),
                    timeout=self._timeout,
                )
            )
        except Exception as exc:
            logger.warning("YahooFinanceProvider health check failed: %s", exc)
            return False

    async def fetch_security_list(self, market: Market) -> list[Any]:
        """Return empty list cleanly (built-in global catalog seed supplies HK/US universe)."""
        _ = market
        return []

    async def fetch_intraday_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        *,
        days: int | None = None,
        auto_adjust: bool = False,
    ) -> RawProviderResponse:
        """Fetch intraday minute bars (`1m/5m/15m/30m/60m`) honoring Yahoo window caps."""
        if not timeframe.is_intraday():
            raise ValueError(f"Expected intraday timeframe, got {timeframe.value!r}")
        max_days = 5 if timeframe == Timeframe.M1 else (30 if days is None else min(days, 59))
        end_dt = datetime.now(UTC)
        start_dt = end_dt - timedelta(days=max(1, max_days))
        return await self.fetch_raw_bars(
            symbol=symbol,
            timeframe=timeframe,
            start=start_dt,
            end=end_dt,
            auto_adjust=auto_adjust,
        )

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
        *,
        auto_adjust: bool = False,
    ) -> RawProviderResponse:
        """
        Fetch OHLCV daily or intraday bars from Yahoo Finance with exchange-local alignment,
        exponential backoff + jitter, and proxy pass-through.
        """
        if timeframe not in self.supported_timeframes:
            raise ValueError(f"Timeframe '{timeframe}' is not supported by YahooFinanceProvider")

        yf_interval_map = {
            Timeframe.D1: "1d",
            Timeframe.M1: "1m",
            Timeframe.M5: "5m",
            Timeframe.M15: "15m",
            Timeframe.M30: "30m",
            Timeframe.M60: "60m",
            Timeframe.H1: "60m",
        }
        yf_interval = yf_interval_map[timeframe]

        yf = self._import_yf()
        canonical = symbol.upper().strip()
        yf_ticker = to_yahoo_ticker(canonical)
        region = infer_listing_region(canonical)
        profile = get_market_profile(region)
        t0 = time.perf_counter()
        req_ts = datetime.now(UTC)

        effective_start = start
        if timeframe == Timeframe.M1:
            effective_start = max(start, end - timedelta(days=7))
        elif timeframe in (Timeframe.M5, Timeframe.M15, Timeframe.M30):
            effective_start = max(start, end - timedelta(days=59))
        elif timeframe in (Timeframe.M60, Timeframe.H1):
            effective_start = max(start, end - timedelta(days=720))
        if (end - effective_start).days < 1:
            effective_start = end - timedelta(days=2)

        # Yahoo `end` is exclusive; pad +2 days to include target `end.date()`.
        start_str = effective_start.strftime("%Y-%m-%d")
        end_str = (end + timedelta(days=2)).strftime("%Y-%m-%d")
        proxy = self.resolve_proxy_url()

        def _fetch_sync() -> pd.DataFrame:
            with _PROXY_ENV_LOCK:
                if proxy:
                    net_cfg = getattr(getattr(yf, "config", None), "network", None)
                    if net_cfg is not None and hasattr(net_cfg, "proxy"):
                        net_cfg.proxy = proxy
                    elif hasattr(yf, "set_config"):
                        yf.set_config(proxy=proxy)
                ticker_obj = yf.Ticker(yf_ticker)
                raw_hist = ticker_obj.history(
                    start=start_str,
                    end=end_str,
                    interval=yf_interval,
                    auto_adjust=auto_adjust,
                    actions=False,
                )
            return raw_hist if raw_hist is not None else pd.DataFrame()

        last_err: Exception | None = None
        raw_df = pd.DataFrame()
        for attempt in range(1, self._max_retries + 1):
            await self._rate_limiter.acquire()
            try:
                raw_df = await asyncio.wait_for(
                    run_in_io_executor(_fetch_sync),
                    timeout=self._timeout,
                )
                break
            except Exception as exc:
                last_err = exc
                msg = str(exc)
                if "429" in msg or "Too Many Requests" in msg or "Rate" in msg:
                    backoff = min(10.0, (0.8 * (2 ** (attempt - 1))) + random.uniform(0.1, 0.5))
                    if attempt >= self._max_retries:
                        raise DataSourceRateLimitError(self.provider_id, retry_after=30.0) from exc
                else:
                    backoff = min(6.0, (0.4 * (2 ** (attempt - 1))) + random.uniform(0.05, 0.3))
                    if attempt >= self._max_retries:
                        reason_tail = msg or type(exc).__name__
                        raise DataSourceUnavailableError(
                            self.provider_id,
                            f"Yahoo Finance fetch failed for {canonical} ({yf_ticker}): "
                            f"{reason_tail}",
                        ) from exc
                logger.warning(
                    "Yahoo Finance attempt %d/%d failed for %s (%s); retrying in %.2fs",
                    attempt,
                    self._max_retries,
                    canonical,
                    yf_ticker,
                    backoff,
                )
                await asyncio.sleep(backoff)

        norm_df = self._normalize_yf_dataframe(
            raw_df,
            region=region,
            start=effective_start,
            end=end,
            timeframe=timeframe,
        )
        t1 = time.perf_counter()
        resp_ts = datetime.now(UTC)
        latency = (t1 - t0) * 1000.0
        raw_payload = (
            norm_df.to_json(orient="split", date_format="iso") if not norm_df.empty else ""
        )
        last_trade_date = str(norm_df["date"].iloc[-1]) if not norm_df.empty else None
        err_msg = ""
        empty_window = bool(norm_df.empty and last_err is None)
        if norm_df.empty:
            err_msg = (
                f"Yahoo Finance returned 0 bars for {canonical} ({yf_ticker}) "
                f"between {start_str} and {end_str}"
            )
            if last_err is not None:
                err_msg = f"{err_msg}: {last_err}"

        return RawProviderResponse(
            symbol=canonical,
            timeframe=timeframe,
            raw_df=norm_df,
            raw_payload_text=raw_payload,
            source_id=self.provider_id,
            source_interface=(
                f"yfinance:ticker_history_{'qfq' if auto_adjust else 'raw'}"
                if timeframe == Timeframe.D1
                else f"yfinance:ticker_history_{timeframe.value}_{'qfq' if auto_adjust else 'raw'}"
            ),
            volume_unit=VolumeUnit.SHARE,
            request_ts=req_ts,
            response_ts=resp_ts,
            latency_ms=latency,
            success=not norm_df.empty,
            error_message=err_msg,
            metadata={
                "row_count": len(norm_df),
                "empty_window": empty_window,
                "yahoo_ticker": yf_ticker,
                "region": region,
                "currency": profile.currency,
                "exchange_tz": profile.timezone,
                "last_trade_date": last_trade_date,
                "proxy_used": bool(proxy),
                "auto_adjust": auto_adjust,
            },
        )

    @staticmethod
    def _normalize_yf_dataframe(
        df: pd.DataFrame,
        *,
        region: str,
        start: datetime,
        end: datetime,
        timeframe: Timeframe = Timeframe.D1,
    ) -> pd.DataFrame:
        """Standardize yfinance history output into BarNormalizer-compatible OHLCV columns."""
        if df is None or df.empty:
            return pd.DataFrame()

        work = df.copy()
        if isinstance(work.columns, pd.MultiIndex):
            work.columns = [str(c[0]) for c in work.columns]
        else:
            work.columns = [str(c) for c in work.columns]

        rename_ci = {c: c.strip().lower() for c in work.columns}
        work = work.rename(columns=rename_ci)

        if "close" not in work.columns:
            return pd.DataFrame()

        # Extract DatetimeIndex or date/datetime column
        if "date" in work.columns:
            raw_dates = work["date"].tolist()
        elif "datetime" in work.columns:
            raw_dates = work["datetime"].tolist()
        else:
            raw_dates = work.index.tolist()

        ex_tz = ZoneInfo(get_market_profile(region).timezone)
        trade_dates: list[str] = []
        is_intra = timeframe.is_intraday()
        for idx_val in raw_dates:
            try:
                ts_val = idx_val.to_pydatetime() if hasattr(idx_val, "to_pydatetime") else idx_val
                if is_intra:
                    if isinstance(ts_val, str):
                        parsed_dt = datetime.fromisoformat(ts_val.replace("Z", "+00:00"))
                    else:
                        parsed_dt = ts_val
                    if parsed_dt.tzinfo is None:
                        parsed_dt = parsed_dt.replace(tzinfo=ex_tz)
                    trade_dates.append(
                        parsed_dt.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S+00:00")
                    )
                else:
                    trade_dates.append(to_exchange_trade_date(ts_val, region))
            except Exception:
                raw_s = str(idx_val)
                trade_dates.append(raw_s if is_intra else raw_s[:10])

        work = work.reset_index(drop=True)
        work["date"] = trade_dates

        for col in ("open", "high", "low", "close"):
            if col in work.columns:
                work[col] = pd.to_numeric(work[col], errors="coerce")
            else:
                work[col] = work["close"]

        if "volume" in work.columns:
            work["volume"] = pd.to_numeric(work["volume"], errors="coerce").fillna(0.0)
        else:
            work["volume"] = 0.0

        work = work.dropna(subset=["open", "high", "low", "close"])
        work = work[work["close"] > 0].copy()
        if work.empty:
            return pd.DataFrame()

        if "amount" in work.columns:
            work["amount"] = pd.to_numeric(work["amount"], errors="coerce").fillna(
                work["close"] * work["volume"]
            )
        else:
            work["amount"] = (work["close"] * work["volume"]).astype(float)

        if is_intra:
            start_key = start.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S+00:00")
            end_key = (end + timedelta(days=1)).astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S+00:00")
            work = work[(work["date"] >= start_key) & (work["date"] <= end_key)]
        else:
            start_s = start.date().isoformat()
            end_s = end.date().isoformat()
            work = work[(work["date"] >= start_s) & (work["date"] <= end_s)]
        work = work.drop_duplicates(subset=["date"], keep="last").sort_values("date")
        return work[["date", "open", "high", "low", "close", "volume", "amount"]].reset_index(
            drop=True
        )

    @staticmethod
    def _apply_yf_proxy(yf_mod: Any, proxy: str | None) -> None:
        if not proxy:
            return
        net_cfg = getattr(getattr(yf_mod, "config", None), "network", None)
        if net_cfg is not None and hasattr(net_cfg, "proxy"):
            net_cfg.proxy = proxy
        elif hasattr(yf_mod, "set_config"):
            yf_mod.set_config(proxy=proxy)

    @staticmethod
    def _map_search_quote(raw_quote: dict[str, Any]) -> dict[str, Any] | None:
        yf_sym = str(raw_quote.get("symbol") or "").strip().upper()
        if not yf_sym or "=" in yf_sym:
            return None
        quote_type = str(raw_quote.get("quoteType") or "EQUITY").strip().upper()
        if quote_type not in ("EQUITY", "ETF", "INDEX", ""):
            return None

        if "." in yf_sym:
            suffix = yf_sym.rsplit(".", 1)[-1]
            if suffix not in _SUPPORTED_SEARCH_YAHOO_SUFFIXES:
                return None
        elif yf_sym.startswith("^") and yf_sym not in _YAHOO_TO_CANONICAL_INDEX:
            return None

        try:
            canonical = validate_symbol(from_yahoo_ticker(yf_sym))
        except Exception:
            return None

        region = infer_listing_region(canonical)
        profile = get_market_profile(region)
        exchange = infer_exchange_code(canonical)
        is_idx = is_index_symbol(canonical) or quote_type == "INDEX"
        asset_type = "index" if is_idx else ("etf" if quote_type == "ETF" else "stock")
        market = (
            Market.INDEX
            if is_idx
            else (
                Market.CN_HK
                if region == "HK"
                else (
                    Market.US
                    if region == "US"
                    else (
                        Market.TW
                        if region == "TW"
                        else (
                            Market.JP
                            if region == "JP"
                            else (Market.KR if region == "KR" else Market.CN_A)
                        )
                    )
                )
            )
        )
        short_name = str(raw_quote.get("shortname") or "").strip()
        long_name = str(raw_quote.get("longname") or "").strip()
        disp = short_name or long_name or canonical
        en_name = long_name or short_name or disp
        return {
            "symbol": canonical,
            "name": disp,
            "en_name": en_name,
            "region": region,
            "exchange": exchange,
            "currency": profile.currency,
            "market": market.value,
            "asset_type": asset_type,
            "quote_type": quote_type or "EQUITY",
        }

    async def search_securities(self, query: str, max_results: int = 12) -> list[dict[str, Any]]:
        """Search global equities/ETFs/indices via yfinance.Search with ticker probe fallback."""
        clean_q = str(query or "").strip()
        if not clean_q:
            return []
        yf = self._import_yf()
        proxy = self.resolve_proxy_url()
        capped = max(1, min(int(max_results), 30))

        def _search_sync() -> list[dict[str, Any]]:
            with _PROXY_ENV_LOCK:
                self._apply_yf_proxy(yf, proxy)
                items: list[dict[str, Any]] = []
                search_cls = getattr(yf, "Search", None)
                if callable(search_cls):
                    try:
                        s_obj = search_cls(clean_q, max_results=capped)
                        raw_quotes = getattr(s_obj, "quotes", None) or []
                        for q in raw_quotes:
                            if isinstance(q, dict):
                                mapped = self._map_search_quote(q)
                                if mapped is not None:
                                    items.append(mapped)
                    except Exception as exc:
                        logger.debug("yfinance.Search failed for %r: %s", clean_q, exc)

                # If search returned nothing and query looks like an exact ticker, probe fast_info
                if not items and re.fullmatch(r"[A-Za-z0-9._^-]{1,16}", clean_q):
                    cand_yf = clean_q.upper()
                    try:
                        if "." in cand_yf and cand_yf.rsplit(".", 1)[-1] == "US":
                            cand_yf = cand_yf.rsplit(".", 1)[0]
                        tk = yf.Ticker(cand_yf)
                        fi = getattr(tk, "fast_info", None)
                        last_px = fi.get("lastPrice") if fi is not None else None
                        if last_px is not None:
                            mapped = self._map_search_quote(
                                {
                                    "symbol": cand_yf,
                                    "shortname": cand_yf,
                                    "longname": cand_yf,
                                    "quoteType": "EQUITY",
                                }
                            )
                            if mapped is not None:
                                items.append(mapped)
                    except (KeyError, TypeError, ValueError, OSError, RuntimeError) as exc:
                        logger.debug("Yahoo fallback symbol probe skipped for %s: %s", cand_yf, exc)
                return items

        await self._rate_limiter.acquire()
        raw_items = await asyncio.wait_for(
            run_in_io_executor(_search_sync),
            timeout=self._timeout,
        )
        deduped: dict[str, dict[str, Any]] = {}
        for item in raw_items:
            deduped.setdefault(item["symbol"], item)
        return list(deduped.values())[:capped]

    async def fetch_fx_spots(self) -> dict[str, float]:
        """Fetch USD-based FX spot rates (CNY, HKD, TWD, JPY, KRW) from Yahoo Finance."""
        yf = self._import_yf()
        proxy = self.resolve_proxy_url()

        def _fetch_fx_sync() -> dict[str, float]:
            with _PROXY_ENV_LOCK:
                self._apply_yf_proxy(yf, proxy)
                rates: dict[str, float] = {"USD": 1.0}
                tickers_str = " ".join(_YAHOO_FX_PAIRS.values())
                try:
                    data = yf.download(
                        tickers_str,
                        period="5d",
                        interval="1d",
                        progress=False,
                        threads=False,
                    )
                    if data is not None and not data.empty:
                        has_cols = hasattr(data, "columns") and "Close" in data.columns
                        close_part = data["Close"] if has_cols else data
                        for cur, pair in _YAHOO_FX_PAIRS.items():
                            try:
                                series = (
                                    close_part[pair]
                                    if hasattr(close_part, "columns") and pair in close_part.columns
                                    else None
                                )
                                if series is not None:
                                    valid = series.dropna()
                                    if not valid.empty:
                                        val = float(valid.iloc[-1])
                                        if val > 0:
                                            rates[cur] = round(val, 6)
                            except Exception:
                                continue
                except Exception as exc:
                    logger.debug("Yahoo FX batch download fallback triggered: %s", exc)

                for cur, pair in _YAHOO_FX_PAIRS.items():
                    if cur in rates:
                        continue
                    try:
                        hist = yf.Ticker(pair).history(period="5d", interval="1d", actions=False)
                        if hist is not None and not hist.empty and "Close" in hist.columns:
                            valid = hist["Close"].dropna()
                            if not valid.empty:
                                val = float(valid.iloc[-1])
                                if val > 0:
                                    rates[cur] = round(val, 6)
                    except Exception:
                        continue
                return rates

        await self._rate_limiter.acquire()
        return await asyncio.wait_for(
            run_in_io_executor(_fetch_fx_sync),
            timeout=self._timeout,
        )
