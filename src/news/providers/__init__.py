"""
src/news/providers/__init__.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Authoritative direct news provider adapters for Market Insight Engine (`0.7.1`).
"""

from __future__ import annotations

from news.providers.aihot_provider import AIHotNewsProvider
from news.providers.alphavantage_provider import AlphaVantageNewsProvider
from news.providers.authoritative_feed_provider import AuthoritativeFeedProvider
from news.providers.base import BaseNewsProvider, parse_utc_datetime, redact_url_secrets
from news.providers.cn_wire_provider import ChineseFinanceWireProvider
from news.providers.finnhub_provider import FinnhubNewsProvider
from news.providers.marketaux_provider import MarketauxNewsProvider

__all__ = [
    "AIHotNewsProvider",
    "AlphaVantageNewsProvider",
    "AuthoritativeFeedProvider",
    "BaseNewsProvider",
    "ChineseFinanceWireProvider",
    "FinnhubNewsProvider",
    "MarketauxNewsProvider",
    "parse_utc_datetime",
    "redact_url_secrets",
]
