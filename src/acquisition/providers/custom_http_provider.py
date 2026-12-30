"""
src/acquisition/providers/custom_http_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Configurable HTTPS JSON/CSV market data provider (`v0.9.9`).

Security invariants:
- Every outbound request (including 3xx redirect hops) is strictly routed through
  `send_with_pinned_ssrf_guard`, preventing SSRF & DNS Rebinding attacks.
- Secrets (`token`, `custom_headers`) are never logged or leaked in error strings.
"""

from __future__ import annotations

import io
import json
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
import pandas as pd

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from core.entities import Market, Security, Timeframe
from core.log_stream import sanitize_log_text
from core.network_proxy import send_with_pinned_ssrf_guard

DEFAULT_FIELD_MAP: dict[str, str] = {
    "date": "date",
    "open": "open",
    "high": "high",
    "low": "low",
    "close": "close",
    "volume": "volume",
    "amount": "amount",
}


def _extract_json_path(obj: Any, dot_path: str) -> Any:
    cur = obj
    for part in (dot_path or "").split("."):
        key = part.strip()
        if not key:
            continue
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, list) and key.isdigit():
            idx = int(key)
            cur = cur[idx] if 0 <= idx < len(cur) else None
        else:
            return None
    return cur


class CustomHttpProvider(BaseProvider):
    """User-defined HTTPS template provider with JSON/CSV mapping & pinned SSRF guard."""

    def __init__(
        self,
        *,
        url_template: str | None = None,
        response_format: str = "json",
        data_path: str = "",
        field_map: dict[str, str] | None = None,
        custom_headers: dict[str, str] | None = None,
        token: str | None = None,
        request_timeout: float = 15.0,
        client: httpx.AsyncClient | None = None,
        proxy_url: str | None = None,
    ) -> None:
        self._url_template = (url_template or "").strip()
        fmt = (response_format or "json").strip().lower()
        self._response_format = fmt if fmt in ("json", "csv") else "json"
        self._data_path = (data_path or "").strip()
        merged_map = dict(DEFAULT_FIELD_MAP)
        if field_map:
            for k, v in field_map.items():
                if k and v:
                    merged_map[str(k).strip().lower()] = str(v).strip()
        self._field_map = merged_map
        self._custom_headers = dict(custom_headers or {})
        self._token = (token or "").strip()
        self._request_timeout = max(2.0, float(request_timeout))
        self._client = client
        self._proxy_url = proxy_url

    @property
    def provider_id(self) -> str:
        return "custom"

    @property
    def supported_markets(self) -> list[Market]:
        return [
            Market.CN_A,
            Market.CN_HK,
            Market.US,
            Market.TW,
            Market.JP,
            Market.KR,
            Market.INDEX,
        ]

    @property
    def supported_timeframes(self) -> list[Timeframe]:
        return [Timeframe.D1]

    def _build_url(self, symbol: str, start: datetime, end: datetime) -> str:
        if not self._url_template:
            raise RuntimeError("CustomHttpProvider url_template is not configured.")
        return (
            self._url_template.replace("{symbol}", quote(symbol.strip().upper(), safe="."))
            .replace("{start_date}", start.strftime("%Y-%m-%d"))
            .replace("{end_date}", end.strftime("%Y-%m-%d"))
        )

    def _build_headers(self) -> dict[str, str]:
        hdrs = dict(self._custom_headers)
        if self._token and not any(k.lower() == "authorization" for k in hdrs):
            hdrs["Authorization"] = f"Bearer {self._token}"
        hdrs.setdefault("Accept", "application/json, text/csv;q=0.9, */*;q=0.5")
        return hdrs

    def _parse_payload(self, text: str) -> pd.DataFrame:
        if self._response_format == "csv":
            raw_df = pd.read_csv(io.StringIO(text))
        else:
            parsed = json.loads(text)
            rows = _extract_json_path(parsed, self._data_path) if self._data_path else parsed
            if not isinstance(rows, list) or not rows:
                return pd.DataFrame()
            raw_df = pd.DataFrame(rows)

        if raw_df.empty:
            return pd.DataFrame()

        fm = self._field_map
        date_col = fm.get("date", "date")
        if date_col not in raw_df.columns:
            raise RuntimeError(f"Mapped date column '{date_col}' missing from custom payload.")

        out = pd.DataFrame(
            {
                "date": pd.to_datetime(raw_df[date_col], errors="coerce"),
                "open": pd.to_numeric(raw_df[fm.get("open", "open")], errors="coerce"),
                "high": pd.to_numeric(raw_df[fm.get("high", "high")], errors="coerce"),
                "low": pd.to_numeric(raw_df[fm.get("low", "low")], errors="coerce"),
                "close": pd.to_numeric(raw_df[fm.get("close", "close")], errors="coerce"),
                "volume": (
                    pd.to_numeric(raw_df[fm.get("volume", "volume")], errors="coerce").fillna(0.0)
                    if fm.get("volume", "volume") in raw_df.columns
                    else 0.0
                ),
                "amount": (
                    pd.to_numeric(raw_df[fm.get("amount", "amount")], errors="coerce").fillna(0.0)
                    if fm.get("amount", "amount") in raw_df.columns
                    else 0.0
                ),
            }
        )
        return out.dropna(subset=["date", "close"]).sort_values("date").reset_index(drop=True)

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
                source_interface="custom.http",
                volume_unit=VolumeUnit.SHARE,
                request_ts=req_ts,
                response_ts=datetime.now(UTC),
                latency_ms=(time.perf_counter() - t0) * 1000.0,
                success=False,
                error_message="CustomHttpProvider supports 1d timeframe only.",
            )
        try:
            url = self._build_url(symbol, start, end)
            resp = await send_with_pinned_ssrf_guard(
                "GET",
                url,
                headers=self._build_headers(),
                client=self._client,
                configured_proxy=self._proxy_url,
                timeout_seconds=self._request_timeout,
            )
            if resp.status_code != 200:
                raise RuntimeError(f"Custom HTTP {resp.status_code}")
            text = resp.text
            df = self._parse_payload(text)
            if df.empty:
                return RawProviderResponse(
                    symbol=symbol,
                    timeframe=timeframe,
                    raw_df=pd.DataFrame(),
                    raw_payload_text=text[:1024],
                    source_id=self.provider_id,
                    source_interface=f"custom.{self._response_format}",
                    volume_unit=VolumeUnit.SHARE,
                    request_ts=req_ts,
                    response_ts=datetime.now(UTC),
                    latency_ms=(time.perf_counter() - t0) * 1000.0,
                    success=False,
                    error_message=f"Custom endpoint returned empty rows for {symbol}.",
                )
            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=df,
                raw_payload_text=df.to_json(orient="records", date_format="iso"),
                source_id=self.provider_id,
                source_interface=f"custom.{self._response_format}",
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
                source_interface=f"custom.{self._response_format}",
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
        return bool(self._url_template)
