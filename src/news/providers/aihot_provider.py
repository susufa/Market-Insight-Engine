"""
src/news/providers/aihot_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Authoritative anonymous read-only REST v1 adapter for `https://aihot.news` (`0.7.5`).

Compliance & domestic-direct safeguards:
- Routes directly over `aihot.news` (`resolve_httpx_proxy_kwargs`: `trust_env=False, proxy=None`).
- Sends compressed `Accept-Encoding: gzip, br;q=0.1` header (avoids 406 & uses stdlib gzip).
- Supports HTTP conditional caching via `ETag` + `If-None-Match` (`304 Not Modified` -> `[]`).
- Enforces >= 60s minimum poll interval throttle and honors `429 Retry-After` / `566` / `567`.
- Carries honest client `User-Agent` and preserves upstream attribution (`source.name` &
  canonical `links.original`, falling back cleanly to `links.aihot`).
"""

from __future__ import annotations

import importlib.util
import time
from datetime import UTC, datetime
from typing import Any

from core.exceptions import DataSourceRateLimitError
from core.version import APP_VERSION
from news.entities import NewsArticle, NewsCategory
from news.governance import SymbolMentionLinker
from news.providers.base import (
    BaseNewsProvider,
    clean_html_snippet,
    parse_utc_datetime,
)

AIHOT_ITEMS_URL = "https://aihot.news/api/v1/items"


def _supported_accept_encoding() -> str:
    """Advertise Brotli only when a Python Brotli decoder is available; else use gzip/deflate."""
    if importlib.util.find_spec("brotli") or importlib.util.find_spec("brotlicffi"):
        return "gzip, br"
    return "gzip, deflate"


class AIHotNewsProvider(BaseNewsProvider):
    """Keyless, domestic-direct curated AI industry news adapter (`aihot.news`)."""

    def __init__(
        self,
        *,
        timeout_seconds: float = 12.0,
        max_retries: int = 2,
        min_interval_seconds: float = 60.0,
        endpoint_url: str = AIHOT_ITEMS_URL,
    ) -> None:
        super().__init__(
            timeout_seconds=timeout_seconds,
            max_retries=max_retries,
            user_agent=f"MarketInsightEngine/{APP_VERSION}",
        )
        self._min_interval_seconds = max(0.0, float(min_interval_seconds))
        self._endpoint_url = endpoint_url
        self._cached_etag: str | None = None
        self._last_fetch_monotonic: float | None = None
        self._cooldown_until_monotonic: float = 0.0

    @property
    def provider_id(self) -> str:
        return "aihot"

    @property
    def display_name(self) -> str:
        return "AIHOT Selected AI News"

    @property
    def requires_api_key(self) -> bool:
        return False

    @property
    def supported_categories(self) -> tuple[NewsCategory, ...]:
        return ("ai", "finance", "geopolitics")

    def reset_throttle_state(self) -> None:
        """Reset in-memory ETag, poll timer, and rate-limit cooldown state."""
        self._cached_etag = None
        self._last_fetch_monotonic = None
        self._cooldown_until_monotonic = 0.0

    async def fetch_news(
        self,
        *,
        symbols: list[str] | None = None,
        categories: list[NewsCategory] | None = None,
        since: datetime | None = None,
        limit: int = 20,
        api_key: str | None = None,
        proxy_url: str | None = None,
        linker: SymbolMentionLinker | None = None,
    ) -> list[NewsArticle]:
        del api_key
        now_mono = time.monotonic()

        if now_mono < self._cooldown_until_monotonic:
            remaining = max(1.0, self._cooldown_until_monotonic - now_mono)
            raise DataSourceRateLimitError(self.provider_id, retry_after=remaining)

        if (
            self._min_interval_seconds > 0.0
            and self._last_fetch_monotonic is not None
            and (now_mono - self._last_fetch_monotonic) < self._min_interval_seconds
        ):
            # Respect >= 60s polling interval cleanly without burning upstream quota
            return []

        req_limit = max(1, min(50, int(limit or 20)))
        headers: dict[str, str] = {
            "Accept": "application/json",
            "Accept-Encoding": _supported_accept_encoding(),
            "User-Agent": self._user_agent,
        }
        if self._cached_etag:
            headers["If-None-Match"] = self._cached_etag

        try:
            resp = await self._request_with_retry(
                self._endpoint_url,
                params={"mode": "selected", "window": "24h", "limit": req_limit},
                headers=headers,
                proxy_url=proxy_url,
                allow_not_modified=True,
            )
        except DataSourceRateLimitError as exc:
            cooldown = float(exc.meta.get("retry_after") or 60.0)
            self._cooldown_until_monotonic = time.monotonic() + cooldown
            raise

        self._last_fetch_monotonic = time.monotonic()

        if resp.status_code == 304:
            return []

        new_etag = resp.headers.get("ETag") or resp.headers.get("etag")
        if new_etag and new_etag.strip():
            self._cached_etag = new_etag.strip()

        payload: Any = resp.json()
        raw_items = (
            payload.get("items")
            if isinstance(payload, dict)
            else (payload if isinstance(payload, list) else [])
        )
        if not isinstance(raw_items, list):
            return []

        active_linker = linker or SymbolMentionLinker(include_builtin_seed=True)
        sym_filter = {s.strip().upper() for s in (symbols or []) if s.strip()}
        cat_filter = set(categories or [])
        articles: list[NewsArticle] = []

        for item in raw_items:
            if not isinstance(item, dict):
                continue
            title = clean_html_snippet(str(item.get("title") or ""), max_len=280)
            if not title:
                continue

            raw_summary = (
                item.get("summary")
                or item.get("summary_zh")
                or item.get("reason")
                or item.get("excerpt")
                or ""
            )
            summary = clean_html_snippet(str(raw_summary), max_len=900)

            raw_links = item.get("links")
            links: dict[str, Any] = raw_links if isinstance(raw_links, dict) else {}
            raw_url = str(
                links.get("original")
                or links.get("aihot")
                or item.get("url")
                or ""
            ).strip()
            if not raw_url:
                continue

            src_obj = item.get("source")
            if isinstance(src_obj, dict):
                source_name = str(src_obj.get("name") or "AIHOT").strip() or "AIHOT"
            elif isinstance(src_obj, str) and src_obj.strip():
                source_name = src_obj.strip()
            else:
                source_name = "AIHOT"

            pub_dt = (
                parse_utc_datetime(
                    item.get("publishedAt")
                    or item.get("published_at")
                    or item.get("discoveredAt")
                    or item.get("created_at")
                )
                or datetime.now(UTC)
            )
            if since is not None and pub_dt < since:
                continue

            raw_lang = str(item.get("language") or "").strip().lower()
            has_cjk = any("\u4e00" <= ch <= "\u9fff" for ch in title)
            language = raw_lang or ("zh" if has_cjk else "en")

            article = self._finalize_article(
                title=title,
                summary=summary,
                published_at=pub_dt,
                source_name=source_name,
                raw_url=raw_url,
                language=language,
                default_category="ai",
                default_tier="tier2_industry",
                linker=active_linker,
            )
            if article is None:
                continue
            if cat_filter and article.category not in cat_filter:
                continue
            if sym_filter and not (sym_filter & set(article.related_symbols)):
                continue
            articles.append(article)
            if len(articles) >= req_limit:
                break

        return articles
