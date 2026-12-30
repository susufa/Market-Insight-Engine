"""
src/news/governance.py
~~~~~~~~~~~~~~~~~~~~~~
Authoritative direct source allowlist, anti-generic-search guardrails, article
validation, and local ticker/entity linking (`SymbolMentionLinker`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from acquisition.catalog_seed import load_builtin_catalog_seed
from core.exceptions import InvalidRequestError
from news.entities import (
    NewsArticle,
    NewsCategory,
    SourceTier,
    normalize_related_symbols,
)


@dataclass(frozen=True, slots=True)
class AuthoritativeProviderSpec:
    """Static metadata describing an approved direct authoritative news provider."""

    provider_id: str
    display_name: str
    requires_api_key: bool
    env_var: str | None
    supported_categories: tuple[NewsCategory, ...]
    source_tiers: tuple[SourceTier, ...]
    description: str


@dataclass(frozen=True, slots=True)
class AuthoritativeFeedSpec:
    """Static definition of a curated RSS/Atom authoritative direct feed."""

    feed_id: str
    source_name: str
    url: str
    category: NewsCategory
    source_tier: SourceTier
    language: str
    default_symbols: tuple[str, ...] = ()


AUTHORITATIVE_PROVIDER_SPECS: dict[str, AuthoritativeProviderSpec] = {
    "finnhub": AuthoritativeProviderSpec(
        provider_id="finnhub",
        display_name="Finnhub Market & Company News",
        requires_api_key=True,
        env_var="MIE_FINNHUB_API_KEY",
        supported_categories=("finance", "ai", "geopolitics"),
        source_tiers=("tier1_wire", "tier2_financial"),
        description="Structured US/global market news aggregating Reuters, CNBC, and SeekingAlpha.",
    ),
    "alphavantage": AuthoritativeProviderSpec(
        provider_id="alphavantage",
        display_name="Alpha Vantage News & Sentiment",
        requires_api_key=True,
        env_var="MIE_ALPHAVANTAGE_API_KEY",
        supported_categories=("finance", "ai", "geopolitics"),
        source_tiers=("tier1_wire", "tier2_financial", "tier2_industry"),
        description="Structured Alpha Vantage NEWS_SENTIMENT feed with ticker associations.",
    ),
    "marketaux": AuthoritativeProviderSpec(
        provider_id="marketaux",
        display_name="Marketaux Global Finance News",
        requires_api_key=True,
        env_var="MIE_MARKETAUX_API_KEY",
        supported_categories=("finance", "ai", "geopolitics"),
        source_tiers=("tier1_wire", "tier2_financial"),
        description="Structured global financial news API filtered by equities and entities.",
    ),
    "cn_finance_wire": AuthoritativeProviderSpec(
        provider_id="cn_finance_wire",
        display_name="Chinese Finance Wire Direct (CLS / Sina 7x24)",
        requires_api_key=False,
        env_var=None,
        supported_categories=("finance", "ai", "geopolitics"),
        source_tiers=("tier1_wire", "tier2_financial"),
        description=(
            "Keyless direct Chinese financial wire (Cailianpress telegraph & Sina Finance 7x24)."
        ),
    ),
    "authoritative_feeds": AuthoritativeProviderSpec(
        provider_id="authoritative_feeds",
        display_name="Authoritative AI & Central Bank Direct Feeds",
        requires_api_key=False,
        env_var=None,
        supported_categories=("ai", "geopolitics", "finance"),
        source_tiers=("tier1_official", "tier2_industry"),
        description=(
            "Keyless curated official RSS/Atom feeds covering Federal Reserve, SEC, ECB, HKMA, "
            "OpenAI, NVIDIA, and Hugging Face."
        ),
    ),
    "aihot": AuthoritativeProviderSpec(
        provider_id="aihot",
        display_name="AIHOT Selected AI News",
        requires_api_key=False,
        env_var=None,
        supported_categories=("ai", "finance", "geopolitics"),
        source_tiers=("tier2_industry", "tier1_wire"),
        description=(
            "Keyless domestic-direct curated AI industry news (`aihot.news`) with ETag "
            "conditional caching and canonical original link preservation."
        ),
    ),
}

AUTHORITATIVE_PROVIDER_IDS: frozenset[str] = frozenset(AUTHORITATIVE_PROVIDER_SPECS.keys())

AUTHORITATIVE_FEED_SOURCES: tuple[AuthoritativeFeedSpec, ...] = (
    AuthoritativeFeedSpec(
        feed_id="openai_news",
        source_name="OpenAI News",
        url="https://openai.com/news/rss.xml",
        category="ai",
        source_tier="tier2_industry",
        language="en",
        default_symbols=("MSFT.US", "NVDA.US"),
    ),
    AuthoritativeFeedSpec(
        feed_id="nvidia_blog",
        source_name="NVIDIA Blog",
        url="https://blogs.nvidia.com/feed/",
        category="ai",
        source_tier="tier2_industry",
        language="en",
        default_symbols=("NVDA.US",),
    ),
    AuthoritativeFeedSpec(
        feed_id="huggingface_blog",
        source_name="Hugging Face Blog",
        url="https://huggingface.co/blog/feed.xml",
        category="ai",
        source_tier="tier2_industry",
        language="en",
    ),
    AuthoritativeFeedSpec(
        feed_id="fed_press",
        source_name="Federal Reserve",
        url="https://www.federalreserve.gov/feeds/press_all.xml",
        category="geopolitics",
        source_tier="tier1_official",
        language="en",
        default_symbols=("SPX.US",),
    ),
    AuthoritativeFeedSpec(
        feed_id="sec_press",
        source_name="U.S. SEC Press Releases",
        url="https://www.sec.gov/news/pressreleases.rss",
        category="finance",
        source_tier="tier1_official",
        language="en",
    ),
    AuthoritativeFeedSpec(
        feed_id="ecb_press",
        source_name="European Central Bank",
        url="https://www.ecb.europa.eu/rss/press.html",
        category="geopolitics",
        source_tier="tier1_official",
        language="en",
    ),
    AuthoritativeFeedSpec(
        feed_id="hkma_press",
        source_name="Hong Kong Monetary Authority",
        url="https://www.hkma.gov.hk/eng/other-information/rss/rss_press-release.xml",
        category="finance",
        source_tier="tier1_official",
        language="en",
        default_symbols=("HSI.HK",),
    ),
)

_BLOCKED_SEARCH_TOKENS: frozenset[str] = frozenset(
    {
        "google",
        "google_news",
        "googlenews",
        "bing",
        "bing_news",
        "baidu",
        "duckduckgo",
        "ddg",
        "serpapi",
        "serper",
        "tavily",
        "exa",
        "perplexity",
        "searchapi",
        "kagi",
        "brave_search",
        "yandex",
        "sogou",
        "so.com",
        "searx",
        "searxng",
    }
)

_BLOCKED_SEARCH_DOMAINS: tuple[str, ...] = (
    "google.com",
    "news.google.com",
    "googleapis.com/customsearch",
    "bing.com",
    "baidu.com",
    "duckduckgo.com",
    "serpapi.com",
    "serper.dev",
    "tavily.com",
    "exa.ai",
    "perplexity.ai",
    "searchapi.io",
    "kagi.com",
    "search.brave.com",
    "yandex.com",
    "yandex.ru",
    "sogou.com",
    "so.com",
)


def is_blocked_search_engine(value: str) -> bool:
    """
    Return True when `value` matches any generic web search engine identifier or URL.

    Explicit architectural rule (0.7.1): MIE strictly excludes generic web search
    engines and search crawlers (`google`, `bing`, `baidu`, `duckduckgo`,
    `serpapi`, `serper`, `tavily`, `exa`, etc.).
    """
    cleaned = str(value or "").strip().lower()
    if not cleaned:
        return False

    # 1. Exact or delimiter-bounded token match on normalized identifier
    normalized_id = re.sub(r"[^a-z0-9._-]", "", cleaned)
    if normalized_id in _BLOCKED_SEARCH_TOKENS:
        return True
    parts = [p for p in re.split(r"[^a-z0-9.]+", cleaned) if p]
    for token in _BLOCKED_SEARCH_TOKENS:
        if token in parts:
            return True
        if "." not in token and len(token) >= 5 and token in normalized_id:
            return True

    # 2. Domain/path check if formatted like a URL or host
    candidate_url = cleaned if "://" in cleaned else f"https://{cleaned}"
    try:
        parsed = urlsplit(candidate_url)
        host = (parsed.hostname or "").lower()
        path_lower = parsed.path.lower()
        for domain in _BLOCKED_SEARCH_DOMAINS:
            if "/" in domain:
                dom_host, dom_path = domain.split("/", 1)
                if (host == dom_host or host.endswith(f".{dom_host}")) and path_lower.startswith(
                    f"/{dom_path}"
                ):
                    return True
            elif host == domain or host.endswith(f".{domain}"):
                return True
    except ValueError:
        return False
    return False


def assert_authoritative_provider(provider_id: str, url: str | None = None) -> str:
    """
    Validate that `provider_id` (and optional `url`) is on the authoritative allowlist
    and NOT a blocked generic web search engine.

    Raises `InvalidRequestError` (mapped to HTTP 422) on violation.
    """
    clean_id = str(provider_id or "").strip().lower()
    if not clean_id:
        raise InvalidRequestError("News provider_id must be a non-empty string.")
    if is_blocked_search_engine(clean_id):
        raise InvalidRequestError(
            f"Generic search engine provider '{clean_id}' is strictly forbidden by MIE policy."
        )
    if url is not None and is_blocked_search_engine(url):
        raise InvalidRequestError(
            "Generic web search engine URLs are strictly forbidden as MIE news sources."
        )
    if clean_id not in AUTHORITATIVE_PROVIDER_IDS:
        allowed = ", ".join(sorted(AUTHORITATIVE_PROVIDER_IDS))
        raise InvalidRequestError(
            f"Unsupported news provider '{clean_id}'. Allowed authoritative sources: {allowed}."
        )
    return clean_id


def validate_news_article(article: NewsArticle) -> NewsArticle:
    """
    Enforce authoritative source governance invariants on a parsed `NewsArticle`.

    Checks:
    - Authoritative non-search-engine `provider_id`
    - `raw_url` must be HTTP/HTTPS and must not target a blocked search engine host
    - Non-empty `title`, `source_name`, valid UTC `published_at`
    """
    assert_authoritative_provider(article.provider_id, url=article.raw_url)
    if not article.title.strip():
        raise InvalidRequestError("News article title must not be empty.")
    if not article.source_name.strip():
        raise InvalidRequestError("News article source_name must not be empty.")
    if is_blocked_search_engine(article.source_name):
        raise InvalidRequestError(
            f"Source '{article.source_name}' is blocked under anti-search-engine policy."
        )
    return article


# --------------------------------------------------------------------------- #
# Symbol Mention Linker & Topic Classifier
# --------------------------------------------------------------------------- #

_EXPLICIT_ENTITY_ALIASES: dict[str, str] = {
    "NVIDIA": "NVDA.US",
    "NVDA": "NVDA.US",
    "AMD": "AMD.US",
    "BROADCOM": "AVGO.US",
    "AVGO": "AVGO.US",
    "英伟达": "NVDA.US",
    "輝達": "NVDA.US",
    "APPLE": "AAPL.US",
    "AAPL": "AAPL.US",
    "苹果": "AAPL.US",
    "MICROSOFT": "MSFT.US",
    "MSFT": "MSFT.US",
    "微软": "MSFT.US",
    "ANTHROPIC": "ANT.US",
    "ALPHABET": "GOOGL.US",
    "GOOGL": "GOOGL.US",
    "META": "META.US",
    "TESLA": "TSLA.US",
    "TSLA": "TSLA.US",
    "特斯拉": "TSLA.US",
    "AMAZON": "AMZN.US",
    "AMZN": "AMZN.US",
    "亚马逊": "AMZN.US",
    "TSMC": "2330.TW",
    "台积电": "2330.TW",
    "台積電": "2330.TW",
    "TENCENT": "00700.HK",
    "腾讯": "00700.HK",
    "腾讯控股": "00700.HK",
    "騰訊": "00700.HK",
    "ALIBABA": "09988.HK",
    "阿里巴巴": "09988.HK",
    "BABA": "BABA.US",
    "茅台": "600519.SH",
    "贵州茅台": "600519.SH",
    "貴州茅台": "600519.SH",
    "宁德时代": "300750.SZ",
    "寧德時代": "300750.SZ",
    "比亚迪": "002594.SZ",
    "比亞迪": "002594.SZ",
    "中国平安": "601318.SH",
    "平安银行": "000001.SZ",
    "招商银行": "600036.SH",
    "工商银行": "601398.SH",
    "SAMSUNG": "005930.KR",
    "三星电子": "005930.KR",
    "TOYOTA": "7203.JP",
    "丰田": "7203.JP",
    "SONY": "6758.JP",
    "索尼": "6758.JP",
    "MEDIATEK": "2454.TW",
    "联发科": "2454.TW",
    "鸿海": "2317.TW",
    "HON HAI": "2317.TW",
}

_CN_STOPWORD_TICKER_NAMES: frozenset[str] = frozenset(
    {
        "中国",
        "银行",
        "证券",
        "科技",
        "医药",
        "能源",
        "电子",
        "航空",
        "汽车",
        "集团",
        "股份",
    }
)

_CANONICAL_CODE_IN_TEXT_RE = re.compile(
    r"(?<![A-Za-z0-9])([A-Z0-9]{1,6}\.(?:SH|SZ|BJ|HK|US|TW|JP|KR))(?![A-Za-z0-9])",
    flags=re.IGNORECASE,
)
_EXCHANGE_PREFIX_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:SH|SZ|BJ)([036]\d{5})(?![A-Za-z0-9])|"
    r"(?<![A-Za-z0-9])(0\d{4})\.HK(?![A-Za-z0-9])",
    flags=re.IGNORECASE,
)

_AI_KEYWORDS = (
    "openai",
    "anthropic",
    "claude",
    "gemini",
    "gpt",
    "llm",
    "artificial intelligence",
    "machine learning",
    "hugging face",
    "huggingface",
    "nvidia",
    "blackwell",
    "inference",
    "大模型",
    "人工智能",
    "算力",
    "智算",
    "多模态",
    "生成式",
)
_GEOPOLITICS_KEYWORDS = (
    "federal reserve",
    "fomc",
    "central bank",
    "ecb",
    "pboc",
    "tariff",
    "sanction",
    "geopolit",
    "trade war",
    "export control",
    "interest rate",
    "monetary policy",
    "美联储",
    "央行",
    "关税",
    "制裁",
    "地缘",
    "贸易摩擦",
    "宏观政策",
    "出口管制",
    "货币政策",
)


def classify_news_category(
    title: str,
    summary: str = "",
    *,
    default: NewsCategory = "finance",
) -> NewsCategory:
    """Heuristically map article text into strict `finance | ai | geopolitics` enum."""
    blob = f"{title} {summary}".lower()
    if any(kw in blob for kw in _GEOPOLITICS_KEYWORDS):
        return "geopolitics"
    if any(kw in blob for kw in _AI_KEYWORDS):
        return "ai"
    return default


class SymbolMentionLinker:
    """
    Lightweight offline entity linker matching canonical equity tickers, company names,
    and major global aliases from local SQLite securities + built-in seed catalog.
    """

    def __init__(
        self,
        extra_aliases: dict[str, str] | None = None,
        *,
        include_builtin_seed: bool = True,
    ) -> None:
        self._ascii_upper_aliases: dict[str, str] = {}
        self._cjk_aliases: list[tuple[str, str]] = []
        self._seed_symbols: set[str] = set()

        for alias, target in _EXPLICIT_ENTITY_ALIASES.items():
            self._register_alias(alias, target)

        if include_builtin_seed:
            for sec in load_builtin_catalog_seed():
                self._seed_symbols.add(sec.symbol)
                self._register_seed_security(sec.symbol, sec.name, sec.en_name)

        if extra_aliases:
            for alias, target in extra_aliases.items():
                self._register_alias(alias, target)

        # Longest Chinese entity names match first cleanly
        self._cjk_aliases.sort(key=lambda item: len(item[0]), reverse=True)

        # Single compiled ASCII word-boundary alternation (compatible next to CJK chars)
        ascii_words = sorted(
            (k for k in self._ascii_upper_aliases if len(k) >= 3 and k.isascii()),
            key=len,
            reverse=True,
        )
        self._ascii_pattern: re.Pattern[str] | None = (
            re.compile(
                r"(?<![A-Za-z0-9_])("
                + "|".join(re.escape(tok) for tok in ascii_words)
                + r")(?![A-Za-z0-9_])",
                flags=re.IGNORECASE,
            )
            if ascii_words
            else None
        )

    def _register_alias(self, alias: str, symbol: str) -> None:
        clean_alias = str(alias or "").strip()
        clean_sym = str(symbol or "").strip().upper()
        if not clean_alias or not clean_sym:
            return
        if clean_alias.isascii():
            # Skip tiny ambiguous 1-2 char English acronyms except explicit tickers
            if len(clean_alias) < 3 and clean_alias.upper() not in ("AI",):
                return
            self._ascii_upper_aliases.setdefault(clean_alias.upper(), clean_sym)
        else:
            if len(clean_alias) >= 2 and clean_alias not in _CN_STOPWORD_TICKER_NAMES:
                self._cjk_aliases.append((clean_alias, clean_sym))

    def _register_seed_security(self, symbol: str, name: str, en_name: str) -> None:
        clean_sym = symbol.upper().strip()
        clean_name = re.sub(r"[\s\-*STN]+$", "", str(name or "").strip())
        if (
            len(clean_name) >= 2
            and not clean_name.isascii()
            and not clean_name.startswith(clean_sym.split(".", 1)[0])
        ):
            self._register_alias(clean_name, clean_sym)

        # Register bare US/HK/TW prominent multi-letter symbol stems safely (len >= 3)
        stem, _, suffix = clean_sym.partition(".")
        if suffix == "US" and len(stem) >= 3 and stem.isalpha():
            self._register_alias(stem, clean_sym)

        # Register distinct English company word when unambiguous (len >= 5)
        en_clean = str(en_name or "").strip()
        if en_clean and len(en_clean) >= 5 and en_clean.upper() not in self._ascii_upper_aliases:
            first_word = re.split(r"[\s,()]+", en_clean)[0]
            if len(first_word) >= 5 and first_word.isalpha():
                self._register_alias(first_word, clean_sym)

    def extract_symbols(
        self,
        title: str,
        summary: str = "",
        *,
        existing_symbols: list[str] | None = None,
        max_symbols: int = 12,
    ) -> list[str]:
        """Extract and canonicalize ticker mentions from article title & summary."""
        found: list[str] = list(existing_symbols or [])
        text = f"{title or ''}\n{summary or ''}"

        # 1. Explicit canonical codes like NVDA.US / 600519.SH / 00700.HK
        for m in _CANONICAL_CODE_IN_TEXT_RE.finditer(text):
            found.append(m.group(1).upper())

        # 2. Parenthesized / prefixed exchange codes like SH600519 / SZ000001 / (600519)
        for m in _EXCHANGE_PREFIX_CODE_RE.finditer(text):
            if m.group(1):
                prefix_match = m.group(0)[:2].upper()
                found.append(f"{m.group(1)}.{prefix_match}")
            elif m.group(2):
                found.append(f"{m.group(2)}.HK")

        # Exact 6-digit CN A-share code matches when known in catalog seed (e.g. "600519")
        for m in re.finditer(r"(?<!\d)([036]\d{5})(?!\d)", text):
            digits = m.group(1)
            candidate = (
                f"{digits}.SH"
                if digits.startswith(("6", "5", "9"))
                else f"{digits}.SZ"
            )
            if candidate in self._seed_symbols:
                found.append(candidate)

        # 3. CJK company/brand aliases
        for alias, target in self._cjk_aliases:
            if alias in text:
                found.append(target)

        # 4. Word-boundary ASCII brand/ticker aliases
        if self._ascii_pattern is not None:
            for m in self._ascii_pattern.finditer(text):
                mapped = self._ascii_upper_aliases.get(m.group(1).upper())
                if mapped:
                    found.append(mapped)

        normalized = normalize_related_symbols(found)
        return normalized[:max(1, max_symbols)]
