"""
src/llm/entities.py
~~~~~~~~~~~~~~~~~~~
Domain entities, cloud preset registry, and sanitized public views for the
Market Insight Engine LLM Gateway (`0.7.2`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

LLMProviderType = Literal["cloud", "local"]
LLMProviderPreset = Literal[
    "deepseek",
    "dashscope",
    "openai",
    "gemini_compat",
    "zhipu",
    "custom",
]
LocalRuntimeType = Literal["ollama", "vllm"]


@dataclass(frozen=True, slots=True)
class LLMPresetSpec:
    """Standard endpoint and default model specification for a cloud OpenAI-compat platform."""

    preset_id: LLMProviderPreset
    display_name: str
    default_base_url: str
    default_model_name: str
    recommended_models: tuple[str, ...]
    notes: str


CLOUD_PROVIDER_PRESETS: dict[LLMProviderPreset, LLMPresetSpec] = {
    "deepseek": LLMPresetSpec(
        preset_id="deepseek",
        display_name="DeepSeek",
        default_base_url="https://api.deepseek.com/v1",
        default_model_name="deepseek-chat",
        recommended_models=("deepseek-chat", "deepseek-reasoner"),
        notes="Official DeepSeek OpenAI-compatible chat completions endpoint.",
    ),
    "dashscope": LLMPresetSpec(
        preset_id="dashscope",
        display_name="Alibaba Qwen (DashScope)",
        default_base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model_name="qwen-plus",
        recommended_models=("qwen-plus", "qwen-max", "qwen-turbo"),
        notes="Alibaba Cloud Bailian / DashScope OpenAI-compatible gateway.",
    ),
    "openai": LLMPresetSpec(
        preset_id="openai",
        display_name="OpenAI",
        default_base_url="https://api.openai.com/v1",
        default_model_name="gpt-4o-mini",
        recommended_models=("gpt-4o-mini", "gpt-4.1-mini", "gpt-4.1"),
        notes="Official OpenAI Chat Completions API.",
    ),
    "gemini_compat": LLMPresetSpec(
        preset_id="gemini_compat",
        display_name="Google Gemini (OpenAI Compat)",
        default_base_url="https://generativelanguage.googleapis.com/v1beta/openai",
        default_model_name="gemini-2.5-flash",
        recommended_models=("gemini-2.5-flash", "gemini-2.5-pro"),
        notes="Official Gemini OpenAI-compatible REST endpoint.",
    ),
    "zhipu": LLMPresetSpec(
        preset_id="zhipu",
        display_name="Zhipu GLM",
        default_base_url="https://open.bigmodel.cn/api/paas/v4",
        default_model_name="glm-4-flash",
        recommended_models=("glm-4-flash", "glm-4-plus", "glm-4-air"),
        notes="Zhipu BigModel v4 OpenAI-compatible completions API.",
    ),
    "custom": LLMPresetSpec(
        preset_id="custom",
        display_name="Custom OpenAI-Compatible Endpoint",
        default_base_url="https://api.openai.com/v1",
        default_model_name="gpt-4o-mini",
        recommended_models=(),
        notes="Any user-specified HTTPS OpenAI-compatible gateway or relay URL.",
    ),
}


class LLMGatewayConfig(BaseModel):
    """
    Unified configuration schema for Cloud LLM Gateway with reserved `local` metadata.

    In `0.7.x`, `provider_type` MUST remain `"cloud"`; submitting `"local"` is
    explicitly rejected with HTTP 422 while preserving forward-compatible fields.
    """

    model_config = ConfigDict(frozen=True)

    provider_type: LLMProviderType = "cloud"
    provider_preset: LLMProviderPreset = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    model_name: str = "deepseek-chat"
    timeout_seconds: float = Field(default=45.0, ge=3.0, le=300.0)
    max_concurrency: int = Field(default=2, ge=1, le=8)
    min_interval_seconds: float = Field(default=0.2, ge=0.0, le=30.0)
    enabled: bool = False
    # Dual Cloud LLM Auto-Failover (`0.7.5.5`)
    fallback_enabled: bool = False
    fallback_provider_preset: LLMProviderPreset = "deepseek"
    fallback_base_url: str = "https://api.deepseek.com/v1"
    fallback_model_name: str = "deepseek-chat"
    primary_failover_timeout_seconds: float = Field(default=15.0, ge=0.05, le=120.0)
    # Reserved fields for post-0.7.x local runtime expansion (inactive in 0.7.x)
    local_runtime: LocalRuntimeType = "ollama"
    local_endpoint: str = "http://127.0.0.1:11434/v1"

    @field_validator(
        "base_url",
        "model_name",
        "fallback_base_url",
        "fallback_model_name",
        "local_endpoint",
        mode="before",
    )
    @classmethod
    def _strip_text(cls, value: object) -> str:
        return str(value or "").strip()


class LLMJsonResponse(BaseModel):
    """Structured JSON completion output returned by `BaseLLMClient.complete_json`."""

    model_config = ConfigDict(frozen=True)

    data: dict[str, Any]
    raw_text: str
    model_name: str
    provider_preset: str = "custom"
    latency_ms: float = 0.0
    prompt_tokens_est: int = 0
    completion_tokens_est: int = 0
    total_tokens_reported: int | None = None
    used_json_fallback: bool = False
    used_fallback: bool = False
    failover_reason: str | None = None
    primary_provider_preset: str | None = None
    primary_model_name: str | None = None


class LLMHealthResult(BaseModel):
    """Sanitized connectivity check output returned by `BaseLLMClient.health_check`."""

    model_config = ConfigDict(frozen=True)

    ok: bool
    latency_ms: float
    model_name: str
    provider_preset: str
    provider_type: LLMProviderType = "cloud"
    response_preview: str = ""
    error: str | None = None
    error_code: str | None = None


class LLMPresetView(BaseModel):
    """Public preset catalog entry serialized for frontend/config UI."""

    model_config = ConfigDict(frozen=True)

    preset_id: LLMProviderPreset
    display_name: str
    default_base_url: str
    default_model_name: str
    recommended_models: tuple[str, ...]
    notes: str


class LLMGatewayPublicView(BaseModel):
    """Sanitized public gateway view (NEVER includes plaintext API key)."""

    model_config = ConfigDict(frozen=True)

    provider_type: LLMProviderType = "cloud"
    local_mode_supported: bool = False
    local_mode_notice: str = (
        "当前版本仅开放云端 OpenAI 兼容模型网关，本地推理后端接口为后续版本预留。"
    )
    provider_preset: LLMProviderPreset
    base_url: str
    model_name: str
    timeout_seconds: float
    max_concurrency: int
    min_interval_seconds: float
    enabled: bool
    has_api_key: bool
    masked_key: str | None = None
    key_source: Literal["local_store", "env", "none"] = "none"
    local_runtime: LocalRuntimeType = "ollama"
    local_endpoint: str = "http://127.0.0.1:11434/v1"
    fallback_enabled: bool = False
    fallback_provider_preset: LLMProviderPreset = "deepseek"
    fallback_base_url: str = "https://api.deepseek.com/v1"
    fallback_model_name: str = "deepseek-chat"
    fallback_has_api_key: bool = False
    fallback_masked_key: str | None = None
    fallback_key_source: Literal["local_store", "env", "none"] = "none"
    primary_failover_timeout_seconds: float = 15.0
    updated_at: str | None = None
    presets: list[LLMPresetView] = Field(default_factory=list)
