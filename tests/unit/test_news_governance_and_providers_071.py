"""
tests/unit/test_news_governance_and_providers_071.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for 0.7.1 authoritative news governance, anti-search-engine guard,
5 direct news adapters, UTC standardization, entity linking, proxy pass-through,
and API key redaction.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from config import get_settings
from core.exceptions import InvalidRequestError
from core.log_stream import sanitize_log_text
from news.entities import canonicalize_news_url, compute_url_hash
from news.governance import (
    AuthoritativeFeedSpec,
    SymbolMentionLinker,
    assert_authoritative_provider,
    is_blocked_search_engine,
)
from news.providers import (
    AlphaVantageNewsProvider,
    AuthoritativeFeedProvider,
    ChineseFinanceWireProvider,
    FinnhubNewsProvider,
    MarketauxNewsProvider,
    redact_url_secrets,
)
from news.secret_store import (
    list_news_provider_views,
    mask_secret,
    resolve_provider_api_key,
    update_news_provider_config,
)


def _isolate_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_ENV", "test")
    get_settings.cache_clear()


class _FakeResponse:
    def __init__(
        self,
        *,
        status_code: int = 200,
        json_data: Any = None,
        text_data: str = "",
        url: str = "https://example.com/news",
    ) -> None:
        self.status_code = status_code
        self._json = json_data
        self.text = text_data
        self.request = httpx.Request("GET", url)

    def json(self) -> Any:
        return self._json

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code} for url '{self.request.url}'",
                request=self.request,
                response=httpx.Response(self.status_code, request=self.request),
            )


def test_anti_search_engine_blocker_and_authoritative_allowlist() -> None:
    blocked_cases = [
        "google",
        "google_news",
        "bing",
        "baidu",
        "duckduckgo",
        "serpapi",
        "serper",
        "tavily",
        "exa",
        "https://news.google.com/rss",
        "https://www.bing.com/news/search?q=NVDA",
        "https://www.baidu.com/s?wd=茅台",
        "https://api.tavily.com/search",
        "https://serpapi.com/search.json",
    ]
    for item in blocked_cases:
        assert is_blocked_search_engine(item), f"Expected blocked: {item}"
        with pytest.raises(InvalidRequestError):
            assert_authoritative_provider(
                "finnhub" if "://" in item else item,
                url=item if "://" in item else None,
            )

    allowed_pids = (
        "finnhub",
        "alphavantage",
        "marketaux",
        "cn_finance_wire",
        "authoritative_feeds",
    )
    for allowed in allowed_pids:
        assert assert_authoritative_provider(allowed) == allowed


def test_url_canonicalization_and_symbol_mention_linker() -> None:
    u1 = "HTTPS://Example.COM:443/article/123/?utm_source=x&id=42&fbclid=abc#section"
    u2 = "https://example.com/article/123?id=42"
    assert canonicalize_news_url(u1) == canonicalize_news_url(u2)
    assert compute_url_hash(u1) == compute_url_hash(u2)

    linker = SymbolMentionLinker(include_builtin_seed=True)
    syms = linker.extract_symbols(
        "英伟达携手Anthropic发布新算力方案，腾讯与贵州茅台公告披露合作进展",
        "NVIDIA GPU clusters expand while NVDA partners closely with 茅台生态.",
    )
    assert "NVDA.US" in syms
    assert "ANT.US" in syms
    assert "00700.HK" in syms
    assert "600519.SH" in syms


@pytest.mark.asyncio
async def test_finnhub_alphavantage_marketaux_providers_and_proxy_redaction(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, Any]] = []

    class _MockAsyncClient:
        def __init__(self, *, proxy: str | None = None, **kwargs: Any) -> None:
            self._proxy = proxy
            _ = kwargs

        async def __aenter__(self) -> _MockAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(
            self,
            url: str,
            *,
            params: dict[str, Any] | None = None,
            headers: dict[str, str] | None = None,
        ) -> _FakeResponse:
            captured.append(
                {"url": url, "proxy": self._proxy, "params": params, "headers": headers}
            )
            if "finnhub.io" in url:
                return _FakeResponse(
                    json_data=[
                        {
                            "headline": "NVIDIA unveils Blackwell Ultra inference stack",
                            "summary": "Reuters reports Anthropic adopts new cluster.",
                            "source": "Reuters",
                            "url": "https://www.reuters.com/technology/nvda-blackwell?utm_medium=rss",
                            "datetime": 1765000000,
                            "related": "NVDA",
                        }
                    ]
                )
            if "alphavantage.co" in url:
                return _FakeResponse(
                    json_data={
                        "feed": [
                            {
                                "title": "Federal Reserve signals steady policy rate path",
                                "summary": "FOMC minutes highlight macro stability.",
                                "source": "Bloomberg",
                                "url": "https://www.bloomberg.com/news/fed-policy-2026",
                                "time_published": "20261206T053000",
                                "topics": [{"topic": "economy_macro"}],
                                "ticker_sentiment": [{"ticker": "SPY"}],
                            }
                        ]
                    }
                )
            return _FakeResponse(
                json_data={
                    "data": [
                        {
                            "title": "Apple expands hardware silicon R&D",
                            "description": "AAPL boosts chip pipeline in 2026.",
                            "source": "CNBC",
                            "url": "https://www.cnbc.com/2026/12/06/apple-silicon.html",
                            "published_at": "2026-12-06T04:15:00Z",
                            "language": "en",
                            "entities": [{"symbol": "AAPL"}],
                        }
                    ]
                }
            )

    monkeypatch.setattr(httpx, "AsyncClient", _MockAsyncClient)
    proxy = "http://127.0.0.1:7890"

    fh = FinnhubNewsProvider()
    fh_items = await fh.fetch_news(api_key="fh_secret_12345678", proxy_url=proxy)
    assert len(fh_items) == 1
    assert fh_items[0].category == "ai"
    assert fh_items[0].source_tier == "tier1_wire"
    assert "NVDA.US" in fh_items[0].related_symbols
    assert "ANT.US" in fh_items[0].related_symbols
    assert fh_items[0].published_at.tzinfo == UTC

    av = AlphaVantageNewsProvider()
    av_items = await av.fetch_news(api_key="av_secret_98765432", proxy_url=proxy)
    assert len(av_items) == 1
    assert av_items[0].category == "geopolitics"
    assert av_items[0].source_tier == "tier1_wire"
    assert av_items[0].published_at == datetime(2026, 12, 6, 5, 30, tzinfo=UTC)

    mx = MarketauxNewsProvider()
    mx_items = await mx.fetch_news(api_key="mx_secret_abcdef01", proxy_url=proxy)
    assert len(mx_items) == 1
    assert mx_items[0].category == "finance"
    assert "AAPL.US" in mx_items[0].related_symbols

    assert all(call["proxy"] == proxy for call in captured)


@pytest.mark.asyncio
async def test_cn_wire_partial_isolation_and_authoritative_feeds_xxe_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _MockWireClient:
        def __init__(self, **kwargs: Any) -> None:
            _ = kwargs

        async def __aenter__(self) -> _MockWireClient:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

        async def get(self, url: str, **kwargs: Any) -> _FakeResponse:
            _ = kwargs
            if "cls.cn" in url:
                return _FakeResponse(
                    json_data={
                        "data": {
                            "roll_data": [
                                {
                                    "id": 9981,
                                    "title": "贵州茅台发布年度分红预案",
                                    "brief": "【贵州茅台：拟派发现金红利】600519公告披露稳健增长。",
                                    "ctime": 1765000800,
                                    "shareurl": "https://www.cls.cn/detail/9981",
                                    "stock_list": [{"StockID": "SH600519"}],
                                }
                            ]
                        }
                    }
                )
            if "sina.com.cn" in url:
                raise httpx.ConnectTimeout("simulated sina timeout")
            if "openai.com" in url:
                return _FakeResponse(
                    text_data="""<?xml version="1.0" encoding="UTF-8"?>
                    <rss version="2.0"><channel><item>
                      <title>OpenAI introduces next-generation reasoning API</title>
                      <link>https://openai.com/index/next-gen-api</link>
                      <description>LLM reasoning for enterprise developers.</description>
                      <pubDate>Sun, 06 Dec 2026 06:00:00 GMT</pubDate>
                    </item></channel></rss>"""
                )
            return _FakeResponse(
                text_data="""<?xml version="1.0" encoding="UTF-8"?>
                <feed xmlns="http://www.w3.org/2005/Atom">
                  <entry>
                    <title>Federal Reserve issues monetary policy update</title>
                    <link href="https://www.federalreserve.gov/newsevents/pressreleases/monetary20261206a.htm"/>
                    <summary>Central bank keeps benchmark rate corridor unchanged.</summary>
                    <updated>2026-12-06T07:00:00Z</updated>
                  </entry>
                </feed>"""
            )

    monkeypatch.setattr(httpx, "AsyncClient", _MockWireClient)

    cn_wire = ChineseFinanceWireProvider(max_retries=0)
    cn_articles = await cn_wire.fetch_news()
    assert len(cn_articles) == 1
    assert cn_articles[0].source_name == "财联社"
    assert "600519.SH" in cn_articles[0].related_symbols

    feeds = (
        AuthoritativeFeedSpec(
            feed_id="openai_news",
            source_name="OpenAI News",
            url="https://openai.com/news/rss.xml",
            category="ai",
            source_tier="tier2_industry",
            language="en",
            default_symbols=("MSFT.US",),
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
    )
    rss_provider = AuthoritativeFeedProvider(feeds=feeds, max_retries=0)
    feed_articles = await rss_provider.fetch_news()
    assert {a.category for a in feed_articles} == {"ai", "geopolitics"}

    # XXE rejection check
    xxe_payload = """<?xml version="1.0"?>
    <!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
    <rss version="2.0"><channel><item><title>&xxe;</title><link>https://openai.com/x</link></item></channel></rss>"""
    with pytest.raises(ValueError, match="Unsafe XML"):
        rss_provider.parse_feed_xml(xxe_payload, feeds[0])


def test_secret_store_masking_and_log_url_redaction(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _isolate_env(monkeypatch, tmp_path)
    secret = "fh_live_secret_token_4f8a"

    assert mask_secret(secret) == "***4f8a"
    assert mask_secret("ab") == "***"

    view = update_news_provider_config("finnhub", api_key=secret, enabled=True)
    assert view.has_api_key is True
    assert view.masked_key == "***4f8a"
    assert secret not in view.model_dump_json()

    views = list_news_provider_views()
    assert all(secret not in v.model_dump_json() for v in views)

    resolved, key_src = resolve_provider_api_key("finnhub")
    assert resolved == secret
    assert key_src == "local_store"

    # URL & KV log redaction guarantee
    leaked_url = (
        "Request failed for https://www.alphavantage.co/query"
        f"?function=NEWS_SENTIMENT&apikey={secret}&limit=50"
    )
    scrubbed_url = redact_url_secrets(leaked_url)
    scrubbed_log = sanitize_log_text(f"MIE_FINNHUB_API_KEY={secret} X-Finnhub-Token: {secret}")
    assert secret not in scrubbed_url
    assert secret not in scrubbed_log
    assert "REDACTED" in scrubbed_url

    with caplog.at_level(logging.WARNING):
        logging.getLogger("news.service").warning("upstream failed: %s", scrubbed_url)
    assert secret not in caplog.text
