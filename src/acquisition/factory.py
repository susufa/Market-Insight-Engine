"""
src/acquisition/factory.py
~~~~~~~~~~~~~~~~~~~~~~~~~~
Unified factory for constructing `ProviderRegistry` instances and resolving
effective outbound HTTP/HTTPS proxy settings across API and background services.
"""

from __future__ import annotations

import os
from typing import Any

from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.providers.baostock_provider import BaoStockProvider
from acquisition.providers.custom_http_provider import CustomHttpProvider
from acquisition.providers.mock_provider import MockProvider
from acquisition.providers.stooq_provider import StooqProvider
from acquisition.providers.tushare_provider import TushareProvider
from acquisition.providers.yahoo_provider import YahooFinanceProvider
from acquisition.registry import ProviderRegistry
from config.settings import Settings, get_settings
from core.provider_config import ProviderSecretsStore, load_provider_secrets


def resolve_effective_proxy(
    settings: Settings | None = None,
    secrets: ProviderSecretsStore | None = None,
    *,
    include_env_fallback: bool = False,
) -> str | None:
    """Resolve Yahoo/network proxy URL without exposing credentials."""
    cfg = settings or get_settings()
    sec = secrets if secrets is not None else load_provider_secrets(cfg)
    proxy = (
        sec.yahoo.proxy_url
        or sec.network.https_proxy
        or sec.network.http_proxy
        or cfg.proxy_url
        or ""
    ).strip()
    if proxy:
        return proxy
    if include_env_fallback:
        for env_key in ("MIE_PROXY_URL", "HTTPS_PROXY", "HTTP_PROXY", "https_proxy", "http_proxy"):
            val = os.getenv(env_key, "").strip()
            if val:
                return val
    return None


def build_provider_registry(
    settings: Settings | None = None,
    *,
    secrets: ProviderSecretsStore | None = None,
) -> ProviderRegistry:
    """Build a fresh `ProviderRegistry` reflecting current settings and encrypted secrets."""
    cfg = settings or get_settings()
    sec = secrets if secrets is not None else load_provider_secrets(cfg)
    acq_cfg = cfg.acquisition
    eff_qps = min(float(acq_cfg.provider_qps), float(sec.governance.provider_qps))
    eff_min_interval = max(
        float(acq_cfg.min_request_interval_seconds),
        float(sec.governance.min_request_interval_seconds),
    )

    registry = ProviderRegistry(
        environment=cfg.env,
        allow_mock=cfg.mock_data_allowed,
    )
    registry.register(
        AKShareProvider(
            requests_per_second=eff_qps,
            min_request_interval_seconds=eff_min_interval,
            max_retries=acq_cfg.max_retries,
            request_timeout=acq_cfg.request_timeout_seconds,
        )
    )
    if sec.baostock.enabled:
        registry.register(
            BaoStockProvider(
                requests_per_second=max(0.5, eff_qps * 0.75),
                min_request_interval_seconds=eff_min_interval,
                max_retries=acq_cfg.max_retries,
                request_timeout=max(15.0, acq_cfg.request_timeout_seconds),
            )
        )
    shared_proxy = sec.network.https_proxy or sec.network.http_proxy or cfg.proxy_url
    if sec.yahoo.enabled:
        eff_proxy = sec.yahoo.proxy_url or shared_proxy
        registry.register(
            YahooFinanceProvider(
                requests_per_second=max(0.5, eff_qps * 0.75),
                min_request_interval_seconds=eff_min_interval,
                max_retries=acq_cfg.max_retries,
                request_timeout=max(15.0, acq_cfg.request_timeout_seconds),
                proxy_url=eff_proxy,
            )
        )
    registry.register(
        StooqProvider(
            request_timeout=max(10.0, acq_cfg.request_timeout_seconds),
            proxy_url=shared_proxy,
        )
    )
    if sec.tushare.enabled and sec.tushare.token:
        registry.register(
            TushareProvider(
                token=sec.tushare.token,
                request_timeout=max(10.0, acq_cfg.request_timeout_seconds),
                proxy_url=shared_proxy,
            )
        )
    if sec.custom.enabled and (sec.custom.url_template or sec.custom.base_url):
        registry.register(
            CustomHttpProvider(
                url_template=sec.custom.url_template or sec.custom.base_url,
                response_format=sec.custom.response_format,
                data_path=sec.custom.data_path,
                field_map=sec.custom.field_map,
                custom_headers=sec.custom.custom_headers,
                token=sec.custom.token,
                request_timeout=max(10.0, acq_cfg.request_timeout_seconds),
                proxy_url=shared_proxy,
            )
        )
    if cfg.mock_data_allowed:
        registry.register(MockProvider())
    return registry


def compute_effective_concurrency(
    settings: Settings | None = None,
    secrets: ProviderSecretsStore | None = None,
) -> int:
    """Return bounded fetch concurrency aligned with both env settings and runtime governance."""
    cfg = settings or get_settings()
    sec: Any = secrets if secrets is not None else load_provider_secrets(cfg)
    return max(
        1, min(int(cfg.acquisition.fetch_concurrency), int(sec.governance.fetch_concurrency))
    )
