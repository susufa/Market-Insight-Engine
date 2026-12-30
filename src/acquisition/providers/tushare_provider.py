"""
src/acquisition/providers/tushare_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Tushare Pro HTTP data provider (`https://api.tushare.pro`) supporting A-share
daily OHLCV (`daily`), adjustment factors (`adj_factor`), and catalog listing
(`stock_basic`) via the shared DNS-rebinding-safe HTTPS client (`v0.9.9`).
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime
from typing import Any

import httpx
import pandas as pd

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from core.entities import AssetType, ListingStatus, Market, Security, Timeframe
from core.log_stream import sanitize_log_text
from core.network_proxy import send_with_pinned_ssrf_guard

logger = logging.getLogger("TushareProvider")

TUSHARE_PRO_URL = "https://api.tushare.pro"


def to_tushare_code(symbol: str) -> str:
    """Convert canonical MIE symbol (e.g. `600519.SH`) to Tushare `ts_code`."""
    return str(symbol or "").strip().upper()


def parse_tushare_table(payload: dict[str, Any]) -> pd.DataFrame:
    """Parse standard Tushare Pro JSON envelope `{code, msg, data: {fields, items}}`."""
    code = int(payload.get("code", -1))
    if code != 0:
        msg = sanitize_log_text(str(payload.get("msg") or f"Tushare API error code={code}"))
        raise RuntimeError(msg)
    data = payload.get("data")
    if not isinstance(data, dict):
        return pd.DataFrame()
    fields = data.get("fields") or []
    items = data.get("items") or []
    if not fields or not items:
        return pd.DataFrame()
    return pd.DataFrame(items, columns=list(fields))


class TushareProvider(BaseProvider):
    """Tushare Pro HTTP adapter for CN_A / INDEX daily bars, adj factors & security list."""

    def __init__(
        self,
        *,
        token: str | None = None,
        request_timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
        proxy_url: str | None = None,
    ) -> None:
        self._token = (token or "").strip()
        self._request_timeout = max(2.0, float(request_timeout))
        self._client = client
        self._proxy_url = proxy_url

    @property
    def provider_id(self) -> str:
        return "tushare"

    @property
    def supported_markets(self) -> list[Market]:
        return [Market.CN_A, Market.INDEX]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [Timeframe.D1]

    @property
    def configured(self) -> bool:
        return bool(self._token)

    async def _post_api(
        self,
        api_name: str,
        params: dict[str, Any],
        fields: str = "",
    ) -> pd.DataFrame:
        if not self._token:
            raise RuntimeError("Tushare token is not configured.")
        body: dict[str, Any] = {
            "api_name": api_name,
            "token": self._token,
            "params": params,
        }
        if fields:
            body["fields"] = fields
        resp = await send_with_pinned_ssrf_guard(
            "POST",
            TUSHARE_PRO_URL,
            json_body=body,
            client=self._client,
            configured_proxy=self._proxy_url,
            timeout_seconds=self._request_timeout,
        )
        if resp.status_code != 200:
            raise RuntimeError(f"Tushare HTTP {resp.status_code}")
        payload = resp.json()
        if not isinstance(payload, dict):
            raise RuntimeError("Unexpected Tushare response envelope.")
        return parse_tushare_table(payload)

    async def fetch_adj_factors(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
    ) -> pd.DataFrame:
        """Fetch historical adjustment factors (`adj_factor`) for a CN_A security."""
        return await self._post_api(
            "adj_factor",
            {
                "ts_code": to_tushare_code(symbol),
                "start_date": start.strftime("%Y%m%d"),
                "end_date": end.strftime("%Y%m%d"),
            },
            fields="ts_code,trade_date,adj_factor",
        )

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
                source_interface="tushare.daily",
                volume_unit=VolumeUnit.LOT,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=False,
                error_message="TushareProvider supports 1d timeframe only.",
            )
        if not self._token:
            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=pd.DataFrame(),
                raw_payload_text="",
                source_id=self.provider_id,
                source_interface="tushare.daily",
                volume_unit=VolumeUnit.LOT,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=False,
                error_message="Tushare token not configured.",
            )

        try:
            ts_code = to_tushare_code(symbol)
            api_name = (
                "index_daily"
                if ts_code.startswith(("000001.SH", "000300.SH", "399"))
                else "daily"
            )
            df = await self._post_api(
                api_name,
                {
                    "ts_code": ts_code,
                    "start_date": start.strftime("%Y%m%d"),
                    "end_date": end.strftime("%Y%m%d"),
                },
                fields="ts_code,trade_date,open,high,low,close,vol,amount",
            )
            if df.empty:
                return RawProviderResponse(
                    symbol=symbol,
                    timeframe=timeframe,
                    raw_df=pd.DataFrame(),
                    raw_payload_text="[]",
                    source_id=self.provider_id,
                    source_interface=f"tushare.{api_name}",
                    volume_unit=VolumeUnit.LOT,
                    request_ts=req_ts,
                    response_ts=datetime.now(UTC),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    success=False,
                    error_message=f"Tushare returned empty bars for {symbol}.",
                )

            norm = pd.DataFrame(
                {
                    "date": pd.to_datetime(
                        df["trade_date"].astype(str), format="%Y%m%d", errors="coerce"
                    ),
                    "open": pd.to_numeric(df["open"], errors="coerce"),
                    "high": pd.to_numeric(df["high"], errors="coerce"),
                    "low": pd.to_numeric(df["low"], errors="coerce"),
                    "close": pd.to_numeric(df["close"], errors="coerce"),
                    "volume": pd.to_numeric(df["vol"], errors="coerce"),
                    "amount": pd.to_numeric(df["amount"], errors="coerce") * 1000.0,
                }
            ).dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)

            # Attach adj_factor metadata on equities best-effort
            adj_meta: dict[str, Any] = {}
            if api_name == "daily":
                try:
                    adj_df = await self.fetch_adj_factors(symbol, start, end)
                    if not adj_df.empty and "adj_factor" in adj_df.columns:
                        adj_meta["adj_factor_rows"] = int(len(adj_df))
                except Exception as adj_exc:
                    logger.debug("Optional adj_factor fetch skipped for %s: %s", symbol, adj_exc)

            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=norm,
                raw_payload_text=norm.to_json(orient="records", date_format="iso"),
                source_id=self.provider_id,
                source_interface=f"tushare.{api_name}",
                volume_unit=VolumeUnit.LOT,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=not norm.empty,
                error_message="",
                metadata=adj_meta,
            )
        except Exception as exc:
            err_msg = sanitize_log_text(str(exc) or type(exc).__name__)
            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=pd.DataFrame(),
                raw_payload_text="",
                source_id=self.provider_id,
                source_interface="tushare.daily",
                volume_unit=VolumeUnit.LOT,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=False,
                error_message=err_msg,
            )

    async def fetch_security_list(self, market: Market) -> list[Security]:
        if market != Market.CN_A or not self._token:
            return []
        try:
            df = await self._post_api(
                "stock_basic",
                {"exchange": "", "list_status": "L"},
                fields="ts_code,name,exchange,industry,list_date",
            )
            out: list[Security] = []
            for _, row in df.iterrows():
                sym = str(row.get("ts_code") or "").strip().upper()
                name = str(row.get("name") or sym).strip()
                if not sym:
                    continue
                out.append(
                    Security(
                        symbol=sym,
                        market=Market.CN_A,
                        region="CN",
                        exchange=str(row.get("exchange") or "SSE").strip().upper(),
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        name=name,
                        industry=str(row.get("industry") or "").strip(),
                        currency="CNY",
                    )
                )
            return out
        except Exception as exc:
            logger.warning("Tushare stock_basic failed: %s", sanitize_log_text(str(exc)))
            return []

    async def check_health(self) -> bool:
        if not self._token:
            return False
        try:
            df = await self._post_api("trade_cal", {"exchange": "SSE", "is_open": "1", "limit": 1})
            return not df.empty
        except Exception:
            return False
