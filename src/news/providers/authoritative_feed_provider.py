"""
src/news/providers/authoritative_feed_provider.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Keyless curated AI industry & central bank/regulatory official RSS/Atom adapter
(`authoritative_feeds`).

Uses safe XML parsing with explicit XXE/DOCTYPE/ENTITY rejection (`_assert_safe_xml`)
so standard-library `xml.etree.ElementTree` cannot resolve external entities or
suffer XML entity expansion attacks.
"""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

from core.exceptions import DataSourceUnavailableError
from news.entities import NewsArticle, NewsCategory
from news.governance import (
    AUTHORITATIVE_FEED_SOURCES,
    AuthoritativeFeedSpec,
    SymbolMentionLinker,
    assert_authoritative_provider,
)
from news.providers.base import (
    BaseNewsProvider,
    clean_html_snippet,
    parse_utc_datetime,
)

_UNSAFE_XML_DECL_RE = re.compile(r"<!\s*(?:DOCTYPE|ENTITY)\b", flags=re.IGNORECASE)


def _assert_safe_xml(xml_text: str) -> None:
    """Reject DOCTYPE/ENTITY declarations to prevent XXE & XML bomb attacks."""
    if _UNSAFE_XML_DECL_RE.search(xml_text):
        raise ValueError("Unsafe XML document containing DOCTYPE or ENTITY declaration.")


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower() if "}" in tag else tag.lower()


def _child_text(node: ET.Element, *names: str) -> str:
    wanted = {n.lower() for n in names}
    for child in node:
        if _local_name(child.tag) in wanted:
            txt = "".join(child.itertext()).strip()
            if txt:
                return txt
    return ""


def _atom_link(entry: ET.Element) -> str:
    fallback = ""
    for child in entry:
        if _local_name(child.tag) != "link":
            continue
        href = str(child.attrib.get("href") or "").strip()
        if href:
            rel = str(child.attrib.get("rel") or "alternate").strip().lower()
            if rel in ("", "alternate"):
                return href
            if not fallback:
                fallback = href
        elif child.text and child.text.strip():
            return child.text.strip()
    return fallback


class AuthoritativeFeedProvider(BaseNewsProvider):
    """Curated keyless RSS/Atom adapter for official AI & central bank feeds."""

    def __init__(
        self,
        feeds: tuple[AuthoritativeFeedSpec, ...] = AUTHORITATIVE_FEED_SOURCES,
        *,
        timeout_seconds: float = 10.0,
        max_retries: int = 1,
    ) -> None:
        super().__init__(timeout_seconds=timeout_seconds, max_retries=max_retries)
        self._feeds = feeds

    @property
    def provider_id(self) -> str:
        return "authoritative_feeds"

    @property
    def display_name(self) -> str:
        return "Authoritative AI & Central Bank Direct Feeds"

    @property
    def requires_api_key(self) -> bool:
        return False

    @property
    def supported_categories(self) -> tuple[NewsCategory, ...]:
        return ("ai", "geopolitics", "finance")

    def parse_feed_xml(
        self,
        xml_text: str,
        feed: AuthoritativeFeedSpec,
        *,
        linker: SymbolMentionLinker | None = None,
    ) -> list[NewsArticle]:
        """Parse RSS 2.0 or Atom XML text securely into validated `NewsArticle` records."""
        assert_authoritative_provider(self.provider_id, url=feed.url)
        _assert_safe_xml(xml_text)
        root = ET.fromstring(xml_text.strip())
        root_name = _local_name(root.tag)

        entries: list[ET.Element] = []
        if root_name == "rss" or root_name == "rdf":
            for node in root.iter():
                if _local_name(node.tag) == "item":
                    entries.append(node)
        elif root_name == "feed":
            entries = [child for child in root if _local_name(child.tag) == "entry"]
        else:
            for node in root.iter():
                if _local_name(node.tag) in ("item", "entry"):
                    entries.append(node)

        articles: list[NewsArticle] = []
        now_utc = datetime.now(UTC)
        for node in entries:
            title = clean_html_snippet(_child_text(node, "title"), max_len=240)
            link = _child_text(node, "link") or _atom_link(node)
            summary = clean_html_snippet(
                _child_text(node, "description", "summary", "content", "encoded")
            )
            pub_raw = _child_text(
                node, "pubdate", "published", "updated", "date", "dc:date"
            )
            pub_dt = parse_utc_datetime(pub_raw) or now_utc
            if not title or not link:
                continue

            article = self._finalize_article(
                title=title,
                summary=summary,
                published_at=pub_dt,
                source_name=feed.source_name,
                raw_url=link,
                language=feed.language,
                default_category=feed.category,
                default_tier=feed.source_tier,
                existing_symbols=feed.default_symbols,
                linker=linker,
            )
            if article is not None:
                articles.append(article)
        return articles

    async def _fetch_single_feed(
        self,
        feed: AuthoritativeFeedSpec,
        *,
        proxy_url: str | None,
        linker: SymbolMentionLinker | None,
    ) -> list[NewsArticle]:
        resp = await self._request_with_retry(feed.url, proxy_url=proxy_url)
        return self.parse_feed_xml(resp.text, feed, linker=linker)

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
        enabled_subfeeds: list[str] | None = None,
    ) -> list[NewsArticle]:
        _ = api_key
        allowed_cats = set(categories) if categories else None
        subfeed_set = (
            {s.strip() for s in enabled_subfeeds if s.strip()} if enabled_subfeeds else None
        )

        active_feeds = [
            f
            for f in self._feeds
            if (subfeed_set is None or f.feed_id in subfeed_set)
            and (allowed_cats is None or f.category in allowed_cats or f.category == "finance")
        ]
        if not active_feeds:
            if subfeed_set is not None:
                return []
            active_feeds = list(self._feeds)

        results = await asyncio.gather(
            *(
                self._fetch_single_feed(feed, proxy_url=proxy_url, linker=linker)
                for feed in active_feeds
            ),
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
                f"All authoritative direct feeds failed: {errors[0]}",
            )

        req_syms = {s.strip().upper() for s in (symbols or []) if s.strip()}
        combined.sort(key=lambda a: a.published_at, reverse=True)
        out: list[NewsArticle] = []
        seen_hashes: set[str] = set()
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
            out.append(art)
            if len(out) >= limit:
                break
        return out
