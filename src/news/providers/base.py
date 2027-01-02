"""
src/news/providers/base.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified abstract base class and shared HTTP/retry/proxy/redaction primitives for
authoritative direct news adapters (`0.7.1`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from abc import ABC, abstractmethod
from collections.abc import Iterable
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from config import get_settings
from core.exceptions import (
    DataSourceRateLimitError,
    DataSourceUnavailableError,
    InvalidRequestError,
)
from core.network_proxy import borrow_shared_async_client, send_with_ssrf_redirect_guard
from core.provider_config import load_provider_secrets, validate_external_api_url
from core.security import sanitize_public_error
from news.entities import NewsArticle, NewsCategory, SourceTier
from news.governance import (
    SymbolMentionLinker,
    assert_authoritative_provider,
    classify_news_category,
    validate_news_article,
)

logger = logging.getLogger(__name__)

_URL_SECRET_QUERY_RE = re.compile(
    r"([?&](?:token|apikey|api_key|api_token|key|secret|password)=)([^&\s'\"]+)",
    flags=re.IGNORECASE,
)

_TIER1_WIRE_NAMES: tuple[str, ...] = (
    "reuters",
    "bloomberg",
    "wsj",
    "wall street journal",
    "cnbc",
    "financial times",
    "ft",
    "associated press",
    "ap news",
    "dow jones",
    "barron",
    "财联社",
    "cailianpress",
    "cls",
    "新华社",
    "xinhua",
)

_TIER1_OFFICIAL_NAMES: tuple[str, ...] = (
    "federal reserve",
    "u.s. sec",
    "sec ",
    "european central bank",
    "ecb",
    "hkma",
    "pboc",
    "人民银行",
    "证监会",
    "上交所",
    "深交所",
    "北交所",
    "hkex",
)


def redact_url_secrets(text: str) -> str:
    """Scrub secret query parameters (`token`, `apikey`, `api_token`) plus error credentials."""
    if not text:
        return ""
    scrubbed = _URL_SECRET_QUERY_RE.sub(r"\1***REDACTED***", str(text))
    return sanitize_public_error(scrubbed)


def infer_source_tier(source_name: str, *, default: SourceTier = "tier2_financial") -> SourceTier:
    """Map an authentic media publisher name into a standard MIE `SourceTier`."""
    lower = str(source_name or "").strip().lower()
    if any(tok in lower for tok in _TIER1_OFFICIAL_NAMES):
        return "tier1_official"
    if any(tok in lower for tok in _TIER1_WIRE_NAMES):
        return "tier1_wire"
    return default


def parse_utc_datetime(
    raw: Any,
    *,
    default_tz: ZoneInfo | None = None,
) -> datetime | None:
    """
    Parse Unix timestamps, RFC 2822 strings, Alpha Vantage timestamps (`YYYYMMDDTHHMMSS`),
    or ISO-8601 strings cleanly into timezone-aware UTC `datetime`.
    """
    if raw is None or raw == "":
        return None
    tz_fallback = default_tz or UTC

    if isinstance(raw, datetime):
        dt = raw if raw.tzinfo is not None else raw.replace(tzinfo=tz_fallback)
        return dt.astimezone(UTC)

    if isinstance(raw, (int, float)):
        ts = float(raw)
        if ts > 1e12:
            ts /= 1000.0
        if ts <= 0:
            return None
        return datetime.fromtimestamp(ts, tz=UTC)

    text = str(raw).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return parse_utc_datetime(float(text), default_tz=default_tz)

    # Alpha Vantage compact format: 20261206T140000
    m_av = re.fullmatch(r"(\d{4})(\d{2})(\d{2})T(\d{2})(\d{2})(\d{2})", text)
    if m_av:
        dt = datetime(
            int(m_av.group(1)),
            int(m_av.group(2)),
            int(m_av.group(3)),
            int(m_av.group(4)),
            int(m_av.group(5)),
            int(m_av.group(6)),
            tzinfo=UTC,
        )
        return dt

    iso_candidate = f"{text[:-1]}+00:00" if text.endswith("Z") else text
    with contextlib.suppress(ValueError):
        dt = datetime.fromisoformat(iso_candidate)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=tz_fallback)
        return dt.astimezone(UTC)

    with contextlib.suppress(Exception):
        dt = parsedate_to_datetime(text)
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=tz_fallback)
            return dt.astimezone(UTC)

    return None


def resolve_effective_proxy(explicit_proxy: str | None = None) -> str | None:
    """Resolve optional HTTP/HTTPS proxy honoring explicit override > Settings > provider_config."""
    if explicit_proxy and explicit_proxy.strip():
        return explicit_proxy.strip()
    try:
        settings = get_settings()
        if settings.proxy_url and settings.proxy_url.strip():
            return settings.proxy_url.strip()
        secrets = load_provider_secrets(settings)
        if secrets.network.https_proxy:
            return secrets.network.https_proxy
        if secrets.network.http_proxy:
            return secrets.network.http_proxy
        if secrets.yahoo.proxy_url:
            return secrets.yahoo.proxy_url
    except (OSError, ValueError, RuntimeError) as exc:
        logger.debug("News proxy settings lookup skipped: %s", type(exc).__name__)
    return None


def clean_html_snippet(text: str, *, max_len: int = 800) -> str:
    """Unescape HTML entities first, then strip all HTML tags safely (`NWS-01`)."""
    if not text:
        return ""
    import html as _html  # noqa: PLC0415

    decoded = str(text)
    for _ in range(2):
        unescaped = _html.unescape(decoded)
        if unescaped == decoded:
            break
        decoded = unescaped
    stripped = re.sub(r"<[^>]+>", " ", decoded)
    # Strip any residual unclosed angle brackets to neutralize partial tags.
    stripped = stripped.replace("<", " ").replace(">", " ")
    normalized = " ".join(stripped.split()).strip()
    if len(normalized) > max_len:
        return f"{normalized[:max_len - 1].rstrip()}…"
    return normalized


class BaseNewsProvider(ABC):
    """
    Unified contract for authoritative direct news adapters (`0.7.1`).

    Enforces whitelist governance, strict secret redaction, `MIE_PROXY_URL`
    pass-through, exponential backoff retries, and normalized `NewsArticle`
    outputs.
    """

    def __init__(
        self,
        *,
        timeout_seconds: float = 12.0,
        max_retries: int = 2,
        user_agent: str = "MarketInsightEngine/0.7.1 (+https://github.com)",
    ) -> None:
        self._timeout = max(2.0, float(timeout_seconds))
        self._max_retries = max(0, int(max_retries))
        self._user_agent = user_agent

    @property
    @abstractmethod
    def provider_id(self) -> str:
        """Unique authoritative provider identifier."""

    @property
    @abstractmethod
    def display_name(self) -> str:
        """Human-readable label for UI/diagnostics."""

    @property
    @abstractmethod
    def requires_api_key(self) -> bool:
        """True if provider requires a user-supplied local API key."""

    @property
    @abstractmethod
    def supported_categories(self) -> tuple[NewsCategory, ...]:
        """Supported normalized news topic buckets."""

    @abstractmethod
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
        """Fetch, normalize, and link authoritative articles without hitting search engines."""

    async def _request_with_retry(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        proxy_url: str | None = None,
        allow_not_modified: bool = False,
    ) -> httpx.Response:
        """
        Execute GET request with smart domestic-direct / overseas-proxy routing,
        exponential backoff, and fail-closed URL secret redaction on error paths.
        """
        assert_authoritative_provider(self.provider_id, url=url)
        effective_proxy = resolve_effective_proxy(proxy_url)
        merged_headers = {
            "User-Agent": self._user_agent,
            "Accept": (
                "application/json, application/rss+xml, application/atom+xml, "
                "application/xml, text/xml;q=0.9, */*;q=0.8"
            ),
            **(headers or {}),
        }

        last_exc: Exception | None = None
        for attempt in range(self._max_retries + 1):
            try:
                async with borrow_shared_async_client(
                    url, effective_proxy, timeout_seconds=float(self._timeout)
                ) as client:
                    resp = await send_with_ssrf_redirect_guard(
                        client,
                        "GET",
                        url,
                        params=params,
                        headers=merged_headers,
                        url_validator=validate_external_api_url,
                    )
                if allow_not_modified and resp.status_code == 304:
                    return resp
                if resp.status_code in (429, 566, 567):
                    raw_ra = resp.headers.get("Retry-After")
                    retry_after = 60.0
                    if raw_ra:
                        with contextlib.suppress(ValueError):
                            retry_after = max(1.0, float(raw_ra))
                    if attempt < self._max_retries:
                        await asyncio.sleep(min(4.0, 0.5 * (2**attempt)))
                        continue
                    raise DataSourceRateLimitError(self.provider_id, retry_after=retry_after)
                if resp.status_code in (401, 403):
                    raise DataSourceUnavailableError(
                        self.provider_id,
                        f"Upstream rejected credentials or access (HTTP {resp.status_code}).",
                    )
                if resp.status_code >= 500:
                    if attempt < self._max_retries:
                        await asyncio.sleep(min(4.0, 0.4 * (2**attempt)))
                        continue
                    raise DataSourceUnavailableError(
                        self.provider_id,
                        f"Upstream returned HTTP {resp.status_code}.",
                    )
                resp.raise_for_status()
                return resp
            except (DataSourceRateLimitError, DataSourceUnavailableError, InvalidRequestError):
                raise
            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(min(4.0, 0.4 * (2**attempt)))
                    continue
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    await asyncio.sleep(min(4.0, 0.4 * (2**attempt)))
                    continue

        safe_msg = redact_url_secrets(str(last_exc or "request failed"))
        raise DataSourceUnavailableError(self.provider_id, safe_msg)

    def _finalize_article(
        self,
        *,
        title: str,
        summary: str,
        published_at: datetime,
        source_name: str,
        raw_url: str,
        language: str,
        default_category: NewsCategory = "finance",
        default_tier: SourceTier = "tier2_financial",
        existing_symbols: Iterable[str] = (),
        linker: SymbolMentionLinker | None = None,
    ) -> NewsArticle | None:
        """Build, classify, symbol-link, and validate a canonical `NewsArticle` safely."""
        try:
            active_linker = linker or SymbolMentionLinker(include_builtin_seed=True)
            linked_symbols = active_linker.extract_symbols(
                title,
                summary,
                existing_symbols=list(existing_symbols),
            )
            cat = classify_news_category(title, summary, default=default_category)
            tier = infer_source_tier(source_name, default=default_tier)
            article = NewsArticle(
                title=title,
                summary=summary,
                published_at=published_at,
                source_name=source_name,
                source_tier=tier,
                category=cat,
                related_symbols=linked_symbols,
                raw_url=raw_url,
                provider_id=self.provider_id,
                language=language,
            )
            return validate_news_article(article)
        except Exception:
            return None

    def _require_api_key(self, api_key: str | None, label: str) -> str:
        """Return a trimmed API key or raise `DataSourceUnavailableError`."""
        clean_key = str(api_key or "").strip()
        if not clean_key:
            raise DataSourceUnavailableError(
                self.provider_id,
                f"{label} API key is not configured.",
            )
        return clean_key

    def _start_collection(
        self,
        *,
        since: datetime | None,
        categories: list[NewsCategory] | None,
        limit: int,
        linker: SymbolMentionLinker | None,
    ) -> _NewsArticleCollector:
        return _NewsArticleCollector(
            self,
            since=since,
            categories=categories,
            limit=limit,
            linker=linker,
        )


class _NewsArticleCollector:
    """Per-call item validator, normalizer, category filter, and URL-hash deduper."""

    def __init__(
        self,
        provider: BaseNewsProvider,
        *,
        since: datetime | None,
        categories: list[NewsCategory] | None,
        limit: int,
        linker: SymbolMentionLinker | None,
    ) -> None:
        self._provider = provider
        self._since = (
            since.replace(tzinfo=UTC)
            if since is not None and since.tzinfo is None
            else (since.astimezone(UTC) if since is not None else None)
        )
        self._allowed_cats = set(categories) if categories else None
        self._limit = limit
        self._linker = linker
        self._seen_hashes: set[str] = set()
        self.articles: list[NewsArticle] = []

    def add(
        self,
        item: Any,
        *,
        time_key: str,
        title_key: str,
        default_source: str,
        summary_keys: tuple[str, ...] = ("summary",),
        language: str = "en",
        default_category: NewsCategory = "finance",
        default_tier: SourceTier = "tier2_financial",
        existing_symbols: Iterable[str] = (),
    ) -> bool:
        """Normalize and append one raw item; return True once `limit` is reached."""
        if self._limit <= 0:
            return True
        if not isinstance(item, dict):
            return False
        pub_dt = parse_utc_datetime(item.get(time_key))
        if pub_dt is None or (self._since is not None and pub_dt < self._since):
            return False
        title = str(item.get(title_key) or "").strip()
        raw_url = str(item.get("url") or "").strip()
        if not title or not raw_url:
            return False
        raw_summary: Any = ""
        for key in summary_keys:
            val = item.get(key)
            if val is not None and str(val).strip():
                raw_summary = val
                break
        article = self._provider._finalize_article(
            title=title,
            summary=clean_html_snippet(str(raw_summary or "")),
            published_at=pub_dt,
            source_name=str(item.get("source") or default_source).strip(),
            raw_url=raw_url,
            language=language,
            default_category=default_category,
            default_tier=default_tier,
            existing_symbols=existing_symbols,
            linker=self._linker,
        )
        if (
            article is None
            or (self._allowed_cats is not None and article.category not in self._allowed_cats)
            or article.url_hash in self._seen_hashes
        ):
            return False
        self._seen_hashes.add(article.url_hash)
        self.articles.append(article)
        return len(self.articles) >= self._limit
