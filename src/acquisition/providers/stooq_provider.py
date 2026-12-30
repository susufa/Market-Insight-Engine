"""
src/acquisition/providers/stooq_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Free public Stooq daily CSV backup provider delivering multi-active failover for
TW (Taiwan), JP (Japan), KR (South Korea), and US equities/indices whenever Yahoo
Finance is throttled, times out, or circuit-broken (`v0.9.9`).
"""

from __future__ import annotations

import io
import time
from datetime import UTC, datetime

import httpx
import pandas as pd

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from core.entities import Market, Security, Timeframe
from core.log_stream import sanitize_log_text
from core.network_proxy import send_with_pinned_ssrf_guard

_STOOQ_INDEX_MAP: dict[str, str] = {
    "TWII.TW": "^twii",
    "TAIEX.TW": "^twii",
    "N225.JP": "^nkx",
    "N225.T": "^nkx",
    "TOPX.JP": "^tpx",
    "KS11.KR": "^kospi",
    "KS11.KS": "^kospi",
    "KQ11.KR": "^kosdaq",
    "SPX.US": "^spx",
    "NDX.US": "^ndq",
    "DJI.US": "^dji",
}


def to_stooq_ticker(symbol: str) -> str:
    """Map canonical MIE symbol cleanly to Stooq ticker format."""
    clean = str(symbol or "").strip().upper()
    if clean in _STOOQ_INDEX_MAP:
        return _STOOQ_INDEX_MAP[clean]
    if "." not in clean:
        return f"{clean.lower()}.us"
    stem, suffix = clean.rsplit(".", 1)
    if suffix in ("TW", "TWO"):
        return f"{stem.lower()}.tw"
    if suffix in ("T", "JP"):
        return f"{stem.lower()}.jp"
    if suffix in ("KS", "KQ", "KR"):
        return f"{stem.lower()}.kr"
    if suffix in ("US", "NYSE", "NASDAQ", "N", "O"):
        return f"{stem.replace('.', '-').lower()}.us"
    raise ValueError(f"Unsupported Stooq symbol suffix for '{symbol}'.")


def parse_stooq_csv(csv_text: str) -> pd.DataFrame:
    """Parse Stooq daily OHLCV CSV (`Date,Open,High,Low,Close,Volume`)."""
    raw = str(csv_text or "").strip()
    if not raw or "No data" in raw or "Exceeded the daily hits limit" in raw:
        return pd.DataFrame()
    df = pd.read_csv(io.StringIO(raw))
    if df.empty or "Date" not in df.columns or "Close" not in df.columns:
        return pd.DataFrame()
    out = pd.DataFrame(
        {
            "date": pd.to_datetime(df["Date"], errors="coerce"),
            "open": pd.to_numeric(df["Open"], errors="coerce"),
            "high": pd.to_numeric(df["High"], errors="coerce"),
            "low": pd.to_numeric(df["Low"], errors="coerce"),
            "close": pd.to_numeric(df["Close"], errors="coerce"),
            "volume": pd.to_numeric(df["Volume"], errors="coerce").fillna(0.0)
            if "Volume" in df.columns
            else 0.0,
            "amount": 0.0,
        }
    )
    return out.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)


class StooqProvider(BaseProvider):
    """Backup CSV provider for TW / JP / KR / US daily historical bars."""

    def __init__(
        self,
        *,
        request_timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
        proxy_url: str | None = None,
    ) -> None:
        self._request_timeout = max(2.0, float(request_timeout))
        self._client = client
        self._proxy_url = proxy_url

    @property
    def provider_id(self) -> str:
        return "stooq"

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.TW, Market.JP, Market.KR, Market.US, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [Timeframe.D1]

    async def fetch_raw_bars(
        self,
        symbol: str,
        timeframe: Timeframe,
        start: datetime,
        end: datetime,
    ) -> RawProviderResponse:
        req_ts = datetime.now(UTC)
        t0 = time.perf_counter()
        if timeframe != Timeframe.D1:
            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=pd.DataFrame(),
                raw_payload_text="",
                source_id=self.provider_id,
                source_interface="stooq.csv",
                volume_unit=VolumeUnit.SHARE,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=False,
                error_message="StooqProvider supports 1d timeframe only.",
            )
        try:
            ticker = to_stooq_ticker(symbol)
            d1 = start.strftime("%Y%m%d")
            d2 = end.strftime("%Y%m%d")
            url = f"https://stooq.com/q/d/l/?s={ticker}&d1={d1}&d2={d2}&i=d"
            resp = await send_with_pinned_ssrf_guard(
                "GET",
                url,
                headers={"Accept": "text/csv,text/plain;q=0.9"},
                client=self._client,
                configured_proxy=self._proxy_url,
                timeout_seconds=self._request_timeout,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Stooq HTTP {resp.status_code}")
            df = parse_stooq_csv(resp.text)
            if df.empty:
                return RawProviderResponse(
                    symbol=symbol,
                    timeframe=timeframe,
                    raw_df=pd.DataFrame(),
                    raw_payload_text=resp.text[:512],
                    source_id=self.provider_id,
                    source_interface="stooq.csv",
                    volume_unit=VolumeUnit.SHARE,
                    request_ts=req_ts,
                    response_ts=datetime.now(UTC),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    success=False,
                    error_message=f"Stooq returned empty data for {symbol} ({ticker}).",
                )
            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=df,
                raw_payload_text=df.to_json(orient="records", date_format="iso"),
                source_id=self.provider_id,
                source_interface="stooq.csv",
                volume_unit=VolumeUnit.SHARE,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=True,
                error_message="",
            )
        except Exception as exc:
            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=pd.DataFrame(),
                raw_payload_text="",
                source_id=self.provider_id,
                source_interface="stooq.csv",
                volume_unit=VolumeUnit.SHARE,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=False,
                error_message=sanitize_log_text(str(exc) or type(exc).__name__),
            )

    async def fetch_security_list(self, market: Market) -> list[Security]:
        return []

    async def check_health(self) -> bool:
        return True
