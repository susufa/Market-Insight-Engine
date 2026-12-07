"""
src/news/entities.py
~~~~~~~~~~~~~~~~~~~~
Domain models and URL deduplication primitives for authoritative financial,
AI industry, and geopolitical/macro news articles (`0.7.1`).
"""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.market_profile import normalize_symbol
from core.security import validate_symbol

NewsCategory = Literal["finance", "ai", "geopolitics"]
SourceTier = Literal[
    "tier1_official",
    "tier1_wire",
    "tier2_financial",
    "tier2_industry",
]

VALID_NEWS_CATEGORIES: tuple[NewsCategory, ...] = ("finance", "ai", "geopolitics")
VALID_SOURCE_TIERS: tuple[SourceTier, ...] = (
    "tier1_official",
    "tier1_wire",
    "tier2_financial",
    "tier2_industry",
)

_TRACKING_QUERY_PARAMS = frozenset(
    {
        "fbclid",
        "gclid",
        "igshid",
        "mc_cid",
        "mc_eid",
        "ref",
        "ref_src",
        "spm",
        "wamid",
    }
)


def canonicalize_news_url(raw_url: str) -> str:
    """
    Canonicalize an HTTP/HTTPS article URL for stable cross-provider deduplication.

    Normalizes scheme/host casing, strips default ports (`:80`, `:443`), removes
    common tracking query parameters (`utm_*`, `fbclid`, `gclid`, etc.), drops
    fragments, and trims redundant trailing slashes on non-root paths.
    """
    cleaned = str(raw_url or "").strip()
    if not cleaned:
        raise ValueError("Article raw_url must be a non-empty string.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise ValueError("Article raw_url contains forbidden control characters.")

    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"Unsupported article URL scheme '{scheme}'; expected http/https.")
    if not parsed.hostname:
        raise ValueError("Article raw_url must contain a valid hostname.")

    hostname = parsed.hostname.lower()
    port = parsed.port
    if (scheme == "http" and port == 80) or (scheme == "https" and port == 443):
        port = None
    netloc = f"{hostname}:{port}" if port is not None else hostname

    path = parsed.path or "/"
    if len(path) > 1:
        path = path.rstrip("/") or "/"

    kept_params: list[tuple[str, str]] = []
    for key, val in parse_qsl(parsed.query, keep_blank_values=False):
        lower_key = key.lower()
        if lower_key.startswith("utm_") or lower_key in _TRACKING_QUERY_PARAMS:
            continue
        kept_params.append((key, val))
    kept_params.sort(key=lambda pair: (pair[0], pair[1]))
    query = urlencode(kept_params, doseq=True)

    return urlunsplit((scheme, netloc, path, query, ""))


def compute_url_hash(raw_url: str) -> str:
    """Return lowercase 64-char SHA-256 hex digest of the canonicalized `raw_url`."""
    canonical = canonicalize_news_url(raw_url)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def make_news_id(url_hash: str) -> str:
    """Derive deterministic `news_id` from a canonical URL SHA-256 digest."""
    clean_hash = str(url_hash or "").strip().lower()
    if len(clean_hash) < 20:
        raise ValueError("url_hash must be at least 20 hex characters.")
    return f"nws_{clean_hash[:24]}"


def normalize_related_symbols(symbols: list[str] | tuple[str, ...]) -> list[str]:
    """Canonicalize and deduplicate ticker references cleanly while preserving order."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in symbols:
        text = str(raw or "").strip().upper()
        if not text:
            continue
        try:
            canon = validate_symbol(normalize_symbol(text))
        except Exception:
            continue
        if canon not in seen:
            seen.add(canon)
            out.append(canon)
    return out


class NewsArticle(BaseModel):
    """Canonical standardized article entity across all authoritative news sources."""

    model_config = ConfigDict(frozen=True)

    news_id: str = Field(default="")
    url_hash: str = Field(default="")
    title: str
    summary: str = ""
    published_at: datetime
    source_name: str
    source_tier: SourceTier
    category: NewsCategory
    related_symbols: list[str] = Field(default_factory=list)
    raw_url: str
    provider_id: str
    language: str = ""

    @field_validator("title", "source_name", "provider_id", mode="before")
    @classmethod
    def _strip_required_text(cls, value: object) -> str:
        text = " ".join(str(value or "").split()).strip()
        if not text:
            raise ValueError("Field must be a non-empty string.")
        return text

    @field_validator("summary", "language", mode="before")
    @classmethod
    def _strip_optional_text(cls, value: object) -> str:
        return " ".join(str(value or "").split()).strip()

    @field_validator("raw_url", mode="before")
    @classmethod
    def _validate_raw_url(cls, value: object) -> str:
        cleaned = str(value or "").strip()
        canonicalize_news_url(cleaned)
        return cleaned

    @field_validator("published_at", mode="before")
    @classmethod
    def _normalize_published_utc(cls, value: object) -> datetime:
        if isinstance(value, datetime):
            dt = value
        elif isinstance(value, str):
            text = value.strip()
            if text.endswith("Z"):
                text = f"{text[:-1]}+00:00"
            dt = datetime.fromisoformat(text)
        else:
            raise ValueError("published_at must be a datetime or ISO-8601 string.")
        if dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt.astimezone(UTC)

    @field_validator("related_symbols", mode="before")
    @classmethod
    def _normalize_symbols(cls, value: object) -> list[str]:
        if not value:
            return []
        if isinstance(value, (list, tuple, set)):
            return normalize_related_symbols([str(item) for item in value])
        return normalize_related_symbols([str(value)])

    def model_post_init(self, __context: object) -> None:
        resolved_hash = self.url_hash.strip().lower() or compute_url_hash(self.raw_url)
        resolved_id = self.news_id.strip() or make_news_id(resolved_hash)
        object.__setattr__(self, "url_hash", resolved_hash)
        object.__setattr__(self, "news_id", resolved_id)
        object.__setattr__(self, "provider_id", self.provider_id.lower().strip())
        object.__setattr__(self, "language", self.language.lower().strip())


class ProviderSyncSummary(BaseModel):
    """Per-provider execution summary returned by `NewsService.sync_news`."""

    model_config = ConfigDict(frozen=True)

    provider_id: str
    display_name: str
    status: Literal["ok", "skipped", "error"]
    fetched: int = 0
    error: str | None = None


class NewsSyncResult(BaseModel):
    """Aggregate synchronous/on-demand news ingestion result payload."""

    model_config = ConfigDict(frozen=True)

    fetched: int = 0
    inserted: int = 0
    deduplicated: int = 0
    pruned: int = 0
    providers: list[ProviderSyncSummary] = Field(default_factory=list)
    synced_at: str
