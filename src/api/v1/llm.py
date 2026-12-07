"""
src/api/v1/llm.py
~~~~~~~~~~~~~~~~~
Unified Cloud LLM Gateway configuration and connectivity test REST endpoints
(`0.7.2`).

Endpoints:
- GET  /api/v1/llm/config          : Read gateway config & presets (masked keys only)
- PUT  /api/v1/llm/config          : Update cloud gateway config (rejects `local` with 422)
- POST /api/v1/llm/test-connection : Test cloud OpenAI-compatible API connectivity
"""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field

from api.auth import require_auth, require_read_auth_if_configured
from api.rate_limit import rate_limit_read, rate_limit_write
from config import get_settings
from core.exceptions import InvalidRequestError
from llm.entities import (
    LLMGatewayPublicView,
    LLMHealthResult,
    LLMProviderPreset,
)
from llm.secret_store import (
    build_llm_client_from_config,
    clear_llm_gateway_config,
    get_public_llm_gateway_config,
    update_llm_gateway_config,
)

router = APIRouter(
    prefix="/llm",
    tags=["Cloud LLM Gateway"],
    dependencies=[Depends(require_read_auth_if_configured)],
)


class LLMConfigUpdateRequest(BaseModel):
    """Configuration update payload for Cloud LLM Gateway."""

    provider_type: str | None = Field(default=None, max_length=32)
    provider_preset: LLMProviderPreset | None = None
    base_url: str | None = Field(default=None, max_length=512)
    model_name: str | None = Field(default=None, max_length=128)
    timeout_seconds: float | None = Field(default=None, ge=3.0, le=300.0)
    max_concurrency: int | None = Field(default=None, ge=1, le=8)
    min_interval_seconds: float | None = Field(default=None, ge=0.0, le=30.0)
    enabled: bool | None = None
    api_key: str | None = Field(default=None, max_length=512)
    clear_api_key: bool = False
    fallback_enabled: bool | None = None
    fallback_provider_preset: LLMProviderPreset | None = None
    fallback_base_url: str | None = Field(default=None, max_length=512)
    fallback_model_name: str | None = Field(default=None, max_length=128)
    fallback_api_key: str | None = Field(default=None, max_length=512)
    clear_fallback_api_key: bool = False
    primary_failover_timeout_seconds: float | None = Field(default=None, ge=0.05, le=120.0)


class LLMTestConnectionRequest(BaseModel):
    """Optional draft overrides when testing cloud LLM API connectivity."""

    slot: Literal["primary", "fallback"] = "primary"
    provider_type: str | None = Field(default=None, max_length=32)
    provider_preset: LLMProviderPreset | None = None
    base_url: str | None = Field(default=None, max_length=512)
    model_name: str | None = Field(default=None, max_length=128)
    api_key: str | None = Field(default=None, max_length=512)
    timeout_seconds: float | None = Field(default=None, ge=3.0, le=120.0)


@router.get(
    "/config",
    response_model=LLMGatewayPublicView,
    dependencies=[Depends(rate_limit_read)],
)
async def get_llm_config() -> LLMGatewayPublicView:
    """Return Cloud LLM Gateway configuration & platform presets with masked API key."""
    return get_public_llm_gateway_config(get_settings())


@router.put(
    "/config",
    response_model=LLMGatewayPublicView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def put_llm_config(body: LLMConfigUpdateRequest) -> LLMGatewayPublicView:
    """Update local Cloud LLM Gateway config & credentials (forbids `local` in 0.7.x)."""
    return update_llm_gateway_config(
        provider_type=body.provider_type,
        provider_preset=body.provider_preset,
        base_url=body.base_url,
        model_name=body.model_name,
        timeout_seconds=body.timeout_seconds,
        max_concurrency=body.max_concurrency,
        min_interval_seconds=body.min_interval_seconds,
        enabled=body.enabled,
        api_key=body.api_key,
        clear_api_key=body.clear_api_key,
        fallback_enabled=body.fallback_enabled,
        fallback_provider_preset=body.fallback_provider_preset,
        fallback_base_url=body.fallback_base_url,
        fallback_model_name=body.fallback_model_name,
        fallback_api_key=body.fallback_api_key,
        clear_fallback_api_key=body.clear_fallback_api_key,
        primary_failover_timeout_seconds=body.primary_failover_timeout_seconds,
        settings=get_settings(),
    )


@router.delete(
    "/config",
    response_model=LLMGatewayPublicView,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def delete_llm_config(
    slot: Literal["all", "primary", "fallback"] = Query(default="all"),
) -> LLMGatewayPublicView:
    """Clear primary, fallback, or both Cloud LLM Gateway slots cleanly."""
    return clear_llm_gateway_config(slot=slot, settings=get_settings())


@router.post(
    "/test-connection",
    response_model=LLMHealthResult,
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def test_llm_connection(
    body: LLMTestConnectionRequest | None = None,
) -> LLMHealthResult:
    """Test OpenAI-compatible cloud API connectivity with draft or persisted credentials."""
    req = body or LLMTestConnectionRequest()
    try:
        client = build_llm_client_from_config(
            provider_type=req.provider_type,
            provider_preset=req.provider_preset,
            base_url=req.base_url,
            model_name=req.model_name,
            api_key=req.api_key,
            timeout_seconds=req.timeout_seconds,
            slot=req.slot,
            settings=get_settings(),
        )
    except InvalidRequestError:
        raise
    return await client.health_check()
