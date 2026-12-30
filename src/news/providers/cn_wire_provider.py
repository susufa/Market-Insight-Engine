"""
src/news/providers/cn_wire_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Keyless direct Chinese financial news wire adapter (`cn_finance_wire`).

Aggregates:
1. Cailianpress (财联社电报) direct telegraph endpoint (`tier1_wire`)
2. Sina Finance 7x24 live wire endpoint (`tier2_financial`)

Uses strict per-channel isolation (one upstream timeout/error never aborts
the sibling wire) and deliberately avoids EastMoney `push2` endpoints.
"""

from __future__ import annotations

import asyncio
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from core.exceptions import DataSourceUnavailableError
from news.entities import NewsArticle, NewsCategory
from news.governance import SymbolMentionLinker
from news.providers.base import (
    BaseNewsProvider,
    clean_html_snippet,
    parse_utc_datetime,
)

_CLS_TELEGRAPH_URL = "https://www.cls.cn/nodeapi/telegraphList"
_SINA_WIRE_URL = "https://zhibo.sina.com.cn/api/zhibo/feed"
_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")
_BRACKET_HEADLINE_RE = re.compile(r"^【([^】]{2,80})】\s*(.*)$", re.DOTALL)


def _extract_wire_headline(raw_title: str, body: str) -> str:
    """Extract a concise headline from wire text instead of duplicating a 120-char prefix."""
    clean_title = str(raw_title or "").strip()
    if clean_title and not (len(clean_title) >= 40 and body.startswith(clean_title)):
        return clean_title
    clean_body = str(body or "").strip()
    if not clean_body:
        return clean_title
    m = _BRACKET_HEADLINE_RE.match(clean_body)
    if m:
        return m.group(1).strip()
    if clean_title:
        return clean_title
    return clean_body[:60].rstrip() + ("…" if len(clean_body) > 60 else "")


def _extract_cls_symbols(item: dict[str, Any]) -> list[str]:
    symbols: list[str] = []
    for stock in item.get("stock_list") or []:
        if not isinstance(stock, dict):
            continue
        code = str(stock.get("StockID") or stock.get("stock_id") or "").strip().upper()
        if not code:
            continue
        if code.startswith(("SH", "SZ", "BJ")) and len(code) >= 8:
            symbols.append(f"{code[2:]}.{code[:2]}")
        elif code.endswith((".SH", ".SZ", ".BJ", ".HK", ".US")):
            symbols.append(code)
    return symbols


class ChineseFinanceWireProvider(BaseNewsProvider):
    """Keyless Chinese authoritative financial telegraph & wire adapter."""

    @property
    def provider_id(self) -> str:
        return "cn_finance_wire"

    @property
    def display_name(self) -> str:
        return "Chinese Finance Wire Direct (CLS / Sina 7x24)"

    @property
    def requires_api_key(self) -> bool:
        return False

    @property
    def supported_categories(self) -> tuple[NewsCategory, ...]:
        return ("finance", "ai", "geopolitics")

    async def _fetch_cls_telegraph(
        self,
        *,
        limit: int,
        proxy_url: str | None,
        linker: SymbolMentionLinker | None,
    ) -> list[NewsArticle]:
        resp = await self._request_with_retry(
            _CLS_TELEGRAPH_URL,
            params={
                "app": "CailianpressWeb",
                "os": "web",
                "sv": "7.7.5",
                "rn": max(10, min(50, int(limit))),
            },
            headers={"Referer": "https://www.cls.cn/telegraph"},
            proxy_url=proxy_url,
        )
        payload = resp.json()
        roll_data = (
            payload.get("data", {}).get("roll_data", [])
            if isinstance(payload, dict)
            else []
        )
        articles: list[NewsArticle] = []
        for item in roll_data:
            if not isinstance(item, dict):
                continue
            pub_dt = parse_utc_datetime(item.get("ctime"), default_tz=_SHANGHAI_TZ)
            if pub_dt is None:
                continue
            brief = clean_html_snippet(
                str(item.get("brief") or item.get("content") or "")
            )
            raw_title = _extract_wire_headline(str(item.get("title") or ""), brief)
            if not raw_title:
                continue
            item_id = str(item.get("id") or "").strip()
            raw_url = str(item.get("shareurl") or "").strip()
            if not raw_url and item_id:
                raw_url = f"https://www.cls.cn/detail/{item_id}"
            if not raw_url:
                continue

            article = self._finalize_article(
                title=raw_title,
                summary=brief,
                published_at=pub_dt,
                source_name="财联社",
                raw_url=raw_url,
                language="zh",
                default_category="finance",
                default_tier="tier1_wire",
                existing_symbols=_extract_cls_symbols(item),
                linker=linker,
            )
            if article is not None:
                articles.append(article)
        return articles

    async def _fetch_sina_7x24(
        self,
        *,
        limit: int,
        proxy_url: str | None,
        linker: SymbolMentionLinker | None,
    ) -> list[NewsArticle]:
        resp = await self._request_with_retry(
            _SINA_WIRE_URL,
            params={
                "page": 1,
                "page_size": max(10, min(50, int(limit))),
                "zhibo_id": 152,
                "type": 0,
            },
            headers={"Referer": "https://finance.sina.com.cn/7x24/"},
            proxy_url=proxy_url,
        )
        payload = resp.json()
        rows = (
            payload.get("result", {})
            .get("data", {})
            .get("feed", {})
            .get("list", [])
            if isinstance(payload, dict)
            else []
        )
        articles: list[NewsArticle] = []
        for item in rows:
            if not isinstance(item, dict):
                continue
            pub_dt = parse_utc_datetime(item.get("create_time"), default_tz=_SHANGHAI_TZ)
            if pub_dt is None:
                continue
            summary = clean_html_snippet(str(item.get("rich_text") or ""))
            if not summary:
                continue
            title = _extract_wire_headline(str(item.get("title") or ""), summary)
            item_id = str(item.get("id") or "").strip()
            raw_url = str(item.get("docurl") or "").strip()
            if not raw_url and item_id:
                raw_url = f"https://finance.sina.com.cn/7x24/?id={item_id}"
            if not raw_url:
                continue

            article = self._finalize_article(
                title=title,
                summary=summary,
                published_at=pub_dt,
                source_name="新浪财经",
                raw_url=raw_url,
                language="zh",
                default_category="finance",
                default_tier="tier2_financial",
                linker=linker,
            )
            if article is not None:
                articles.append(article)
        return articles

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
        _ = api_key  # keyless wire provider
        results = await asyncio.gather(
            self._fetch_cls_telegraph(limit=limit, proxy_url=proxy_url, linker=linker),
            self._fetch_sina_7x24(limit=limit, proxy_url=proxy_url, linker=linker),
            return_exceptions=True,
        )

        combined: list[NewsArticle] = []
        errors: list[str] = []
        for res in results:
            if isinstance(res, BaseException):
                errors.append(str(res))
                continue
            combined.extend(res)

        if not combined and len(errors) == len(results):
            raise DataSourceUnavailableError(
                self.provider_id,
                f"All Chinese finance wire sub-channels failed: {errors[0]}",
            )

        allowed_cats = set(categories) if categories else None
        req_syms = {s.strip().upper() for s in (symbols or []) if s.strip()}

        filtered: list[NewsArticle] = []
        seen_hashes: set[str] = set()
        combined.sort(key=lambda a: a.published_at, reverse=True)
        for art in combined:
            if since is not None and art.published_at < since:
                continue
            if allowed_cats is not None and art.category not in allowed_cats:
                continue
            if req_syms and not (req_syms & set(art.related_symbols)):
                continue
            if art.url_hash in seen_hashes:
                continue
            seen_hashes.add(art.url_hash)
            filtered.append(art)
            if len(filtered) >= limit:
                break
        return filtered
