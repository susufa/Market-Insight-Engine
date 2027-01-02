"""
src/news/providers/alphavantage_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Alpha Vantage `NEWS_SENTIMENT` authoritative financial/tech news adapter.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core.exceptions import DataSourceRateLimitError, DataSourceUnavailableError
from news.entities import NewsArticle, NewsCategory
from news.governance import SymbolMentionLinker
from news.providers.base import BaseNewsProvider

_AV_ENDPOINT = "https://www.alphavantage.co/query"


def _to_av_ticker(canonical_symbol: str) -> str:
    clean = str(canonical_symbol or "").strip().upper()
    if clean.endswith(".US"):
        return clean[:-3]
    return clean


class AlphaVantageNewsProvider(BaseNewsProvider):
    """Structured financial & tech sentiment feed backed by Alpha Vantage API."""

    @property
    def provider_id(self) -> str:
        return "alphavantage"

    @property
    def display_name(self) -> str:
        return "Alpha Vantage News & Sentiment"

    @property
    def requires_api_key(self) -> bool:
        return True

    @property
    def supported_categories(self) -> tuple[NewsCategory, ...]:
        return ("finance", "ai", "geopolitics")

    async def fetch_news(
        self,
        *,
        symbols: list[str] | None = None,
        categories: list[NewsCategory] | None = None,
        since: datetime | None = None,
        limit: int = 50,
        api_key: str | None = None,
        proxy_url: str | None = None,
        linker: SymbolMentionLinker | None = None,
    ) -> list[NewsArticle]:
        clean_key = self._require_api_key(api_key, "Alpha Vantage")

        params: dict[str, Any] = {
            "function": "NEWS_SENTIMENT",
            "sort": "LATEST",
            "limit": max(1, min(100, int(limit))),
            "apikey": clean_key,
        }
        if symbols:
            av_tickers = [_to_av_ticker(s) for s in symbols if s.strip()][:5]
            if av_tickers:
                params["tickers"] = ",".join(av_tickers)
        if since is not None:
            params["time_from"] = since.strftime("%Y%m%dT%H%M")
        if categories and len(categories) == 1:
            if categories[0] == "ai":
                params["topics"] = "technology"
            elif categories[0] == "geopolitics":
                params["topics"] = "economy_macro"

        resp = await self._request_with_retry(
            _AV_ENDPOINT,
            params=params,
            proxy_url=proxy_url,
        )
        payload = resp.json()
        if isinstance(payload, dict) and ("Note" in payload or "Information" in payload):
            if "rate limit" in str(payload.get("Information", "")).lower() or "Note" in payload:
                raise DataSourceRateLimitError(self.provider_id, retry_after=60.0)
            raise DataSourceUnavailableError(
                self.provider_id,
                str(payload.get("Error Message") or "Alpha Vantage returned informational error."),
            )
        if isinstance(payload, dict) and "Error Message" in payload:
            raise DataSourceUnavailableError(self.provider_id, str(payload["Error Message"]))

        feed = payload.get("feed", []) if isinstance(payload, dict) else []
        collector = self._start_collection(
            since=since, categories=categories, limit=limit, linker=linker
        )

        for item in feed:
            if not isinstance(item, dict):
                continue
            hint_syms: list[str] = []
            for ts_item in item.get("ticker_sentiment") or []:
                if isinstance(ts_item, dict):
                    tk = str(ts_item.get("ticker") or "").strip().upper()
                    if tk and not tk.startswith(("CRYPTO:", "FOREX:")):
                        hint_syms.append(f"{tk}.US" if "." not in tk else tk)

            topics_list = [
                str(tp.get("topic") or "").lower()
                for tp in (item.get("topics") or [])
                if isinstance(tp, dict)
            ]
            default_cat: NewsCategory = "finance"
            if any("macro" in t or "fiscal" in t for t in topics_list):
                default_cat = "geopolitics"
            elif any("technology" in t for t in topics_list):
                default_cat = "ai"

            if collector.add(
                item,
                time_key="time_published",
                title_key="title",
                default_source="Alpha Vantage",
                default_category=default_cat,
                existing_symbols=hint_syms,
            ):
                break
        return collector.articles
