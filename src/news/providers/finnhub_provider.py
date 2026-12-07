"""
src/news/providers/finnhub_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Finnhub Market & Company News adapter (`finnhub`).

Requires a user-supplied free or paid Finnhub API key saved locally under
`data/config/news_providers.json` (or `MIE_FINNHUB_API_KEY`). Passes the token
via the `X-Finnhub-Token` HTTP header to avoid placing credentials in URLs.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from core.exceptions import DataSourceUnavailableError
from news.entities import NewsArticle, NewsCategory
from news.governance import SymbolMentionLinker
from news.providers.base import (
    BaseNewsProvider,
    clean_html_snippet,
    parse_utc_datetime,
)

_FINNHUB_MARKET_NEWS_URL = "https://finnhub.io/api/v1/news"
_FINNHUB_COMPANY_NEWS_URL = "https://finnhub.io/api/v1/company-news"


def to_finnhub_symbol(canonical_symbol: str) -> str:
    """Convert MIE canonical ticker (`NVDA.US`, `00700.HK`) to Finnhub API symbol."""
    clean = str(canonical_symbol or "").strip().upper()
    if "." not in clean:
        return clean
    stem, suffix = clean.rsplit(".", 1)
    if suffix == "US":
        return stem
    if suffix == "HK" and stem.isdigit():
        trimmed = stem.lstrip("0") or "0"
        return f"{trimmed.zfill(4)}.HK"
    if suffix == "SH":
        return f"{stem}.SS"
    return clean


class FinnhubNewsProvider(BaseNewsProvider):
    """Structured US/global market news adapter backed by Finnhub API."""

    @property
    def provider_id(self) -> str:
        return "finnhub"

    @property
    def display_name(self) -> str:
        return "Finnhub Market & Company News"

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
                "Finnhub API key is not configured.",
            )

        headers = {"X-Finnhub-Token": clean_key}
        raw_items: list[tuple[dict[str, Any], tuple[str, ...]]] = []

        target_symbols = [s.strip().upper() for s in (symbols or []) if s.strip()][:5]
        if target_symbols:
            end_dt = datetime.now(UTC)
            start_dt = since or (end_dt - timedelta(days=7))
            from_str = start_dt.strftime("%Y-%m-%d")
            to_str = end_dt.strftime("%Y-%m-%d")
            for sym in target_symbols:
                resp = await self._request_with_retry(
                    _FINNHUB_COMPANY_NEWS_URL,
                    params={
                        "symbol": to_finnhub_symbol(sym),
                        "from": from_str,
                        "to": to_str,
                    },
                    headers=headers,
                    proxy_url=proxy_url,
                )
                payload = resp.json()
                if isinstance(payload, list):
                    for item in payload:
                        if isinstance(item, dict):
                            raw_items.append((item, (sym,)))
        else:
            resp = await self._request_with_retry(
                _FINNHUB_MARKET_NEWS_URL,
                params={"category": "general"},
                headers=headers,
                proxy_url=proxy_url,
            )
            payload = resp.json()
            if isinstance(payload, list):
                for item in payload:
                    if isinstance(item, dict):
                        raw_items.append((item, ()))

        allowed_cats = set(categories) if categories else None
        out: list[NewsArticle] = []
        seen_hashes: set[str] = set()
        for item, base_syms in raw_items:
            pub_dt = parse_utc_datetime(item.get("datetime"))
            if pub_dt is None:
                continue
            if since is not None and pub_dt < since:
                continue
            title = str(item.get("headline") or "").strip()
            raw_url = str(item.get("url") or "").strip()
            source_name = str(item.get("source") or "Finnhub").strip()
            if not title or not raw_url:
                continue
            summary = clean_html_snippet(str(item.get("summary") or ""))
            related_raw = str(item.get("related") or "").strip()
            hint_syms = list(base_syms)
            if related_raw:
                for tok in related_raw.split(","):
                    cleaned_tok = tok.strip().upper()
                    if cleaned_tok:
                        hint_syms.append(cleaned_tok)

            article = self._finalize_article(
                title=title,
                summary=summary,
                published_at=pub_dt,
                source_name=source_name,
                raw_url=raw_url,
                language="en",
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
