"""
src/news/providers/marketaux_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Marketaux global structured financial news adapter (`marketaux`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from news.entities import NewsArticle, NewsCategory
from news.governance import SymbolMentionLinker
from news.providers.base import BaseNewsProvider

_MARKETAUX_ENDPOINT = "https://api.marketaux.com/v1/news/all"


def _to_marketaux_symbol(canonical_symbol: str) -> str:
    clean = str(canonical_symbol or "").strip().upper()
    if clean.endswith(".US"):
        return clean[:-3]
    return clean


class MarketauxNewsProvider(BaseNewsProvider):
    """Structured global equity/entity news adapter backed by Marketaux API."""

    @property
    def provider_id(self) -> str:
        return "marketaux"

    @property
    def display_name(self) -> str:
        return "Marketaux Global Finance News"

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
        clean_key = self._require_api_key(api_key, "Marketaux")

        params: dict[str, Any] = {
            "api_token": clean_key,
            "filter_entities": "true",
            "language": "en",
            "limit": max(1, min(50, int(limit))),
        }
        if symbols:
            mx_syms = [_to_marketaux_symbol(s) for s in symbols if s.strip()][:5]
            if mx_syms:
                params["symbols"] = ",".join(mx_syms)
        if since is not None:
            params["published_after"] = since.strftime("%Y-%m-%dT%H:%M")

        resp = await self._request_with_retry(
            _MARKETAUX_ENDPOINT,
            params=params,
            proxy_url=proxy_url,
        )
        payload = resp.json()
        rows = payload.get("data", []) if isinstance(payload, dict) else []

        collector = self._start_collection(
            since=since, categories=categories, limit=limit, linker=linker
        )

        for item in rows:
            if not isinstance(item, dict):
                continue
            hint_syms: list[str] = []
            for ent in item.get("entities") or []:
                if isinstance(ent, dict):
                    sym = str(ent.get("symbol") or "").strip().upper()
                    if sym:
                        hint_syms.append(f"{sym}.US" if "." not in sym else sym)

            if collector.add(
                item,
                time_key="published_at",
                title_key="title",
                default_source="Marketaux",
                summary_keys=("description", "snippet"),
                language=str(item.get("language") or "en").lower(),
                existing_symbols=hint_syms,
            ):
                break
        return collector.articles
