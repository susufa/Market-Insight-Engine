"""
src/news/providers/marketaux_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Marketaux global structured financial news adapter (`marketaux`).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from core.exceptions import DataSourceUnavailableError
from news.entities import NewsArticle, NewsCategory
from news.governance import SymbolMentionLinker
from news.providers.base import (
    BaseNewsProvider,
    clean_html_snippet,
    parse_utc_datetime,
)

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
        clean_key = str(api_key or "").strip()
        if not clean_key:
            raise DataSourceUnavailableError(
                self.provider_id,
                "Marketaux API key is not configured.",
            )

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

        allowed_cats = set(categories) if categories else None
        out: list[NewsArticle] = []
        seen_hashes: set[str] = set()

        for item in rows:
            if not isinstance(item, dict):
                continue
            pub_dt = parse_utc_datetime(item.get("published_at"))
            if pub_dt is None:
                continue
            if since is not None and pub_dt < since:
                continue
            title = str(item.get("title") or "").strip()
            raw_url = str(item.get("url") or "").strip()
            source_name = str(item.get("source") or "Marketaux").strip()
            if not title or not raw_url:
                continue
            summary = clean_html_snippet(
                str(item.get("description") or item.get("snippet") or "")
            )

            hint_syms: list[str] = []
            for ent in item.get("entities") or []:
                if isinstance(ent, dict):
                    sym = str(ent.get("symbol") or "").strip().upper()
                    if sym:
                        hint_syms.append(f"{sym}.US" if "." not in sym else sym)

            article = self._finalize_article(
                title=title,
                summary=summary,
                published_at=pub_dt,
                source_name=source_name,
                raw_url=raw_url,
                language=str(item.get("language") or "en").lower(),
                default_category="finance",
                default_tier="tier2_financial",
                existing_symbols=hint_syms,
                linker=linker,
            )
            if article is None:
                continue
            if allowed_cats is not None and article.category not in allowed_cats:
                continue
            if article.url_hash in seen_hashes:
                continue
            seen_hashes.add(article.url_hash)
            out.append(article)
            if len(out) >= limit:
                break
        return out
