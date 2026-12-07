"""
src/llm/__init__.py
~~~~~~~~~~~~~~~~~~~
Unified cloud LLM gateway, OpenAI-compatible async client, local backend stub
reservation, and local secret vault for Market Insight Engine (`0.7.2`).
"""

from __future__ import annotations

from llm.base import BaseLLMClient, estimate_mixed_tokens, strip_json_fences
from llm.cloud_client import (
    CloudOpenAICompatibleClient,
    FailoverCloudLLMClient,
    classify_llm_exception,
)
from llm.entities import (
    CLOUD_PROVIDER_PRESETS,
    LLMGatewayConfig,
    LLMGatewayPublicView,
    LLMHealthResult,
    LLMJsonResponse,
    LLMPresetSpec,
    LLMProviderPreset,
    LLMProviderType,
    LocalRuntimeType,
)
from llm.local_stub import LOCAL_BACKEND_UNAVAILABLE_REASON, LocalLLMClientStub
from llm.secret_store import (
    build_failover_llm_client,
    build_llm_client_from_config,
    clear_llm_gateway_config,
    get_llm_gateway_config_path,
    get_public_llm_gateway_config,
    hydrate_registered_llm_secrets,
    mask_llm_secret,
    resolve_llm_api_key,
    resolve_llm_fallback_api_key,
    update_llm_gateway_config,
)

__all__ = [
    "CLOUD_PROVIDER_PRESETS",
    "LOCAL_BACKEND_UNAVAILABLE_REASON",
    "BaseLLMClient",
    "CloudOpenAICompatibleClient",
    "FailoverCloudLLMClient",
    "LLMGatewayConfig",
    "LLMGatewayPublicView",
    "LLMHealthResult",
    "LLMJsonResponse",
    "LLMPresetSpec",
    "LLMProviderPreset",
    "LLMProviderType",
    "LocalLLMClientStub",
    "LocalRuntimeType",
    "build_failover_llm_client",
    "build_llm_client_from_config",
    "classify_llm_exception",
    "clear_llm_gateway_config",
    "estimate_mixed_tokens",
    "get_llm_gateway_config_path",
    "get_public_llm_gateway_config",
    "hydrate_registered_llm_secrets",
    "mask_llm_secret",
    "resolve_llm_api_key",
    "resolve_llm_fallback_api_key",
    "strip_json_fences",
    "update_llm_gateway_config",
]
