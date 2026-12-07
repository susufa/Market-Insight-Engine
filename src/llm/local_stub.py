"""
src/llm/local_stub.py
~~~~~~~~~~~~~~~~~~~~~
Reserved local inference backend adapter (`LocalLLMClientStub`) for `0.7.2`.

Architectural rule (`0.7.x`): MIE intentionally keeps desktop/web footprints light
without local VRAM inference runtimes. All `BaseLLMClient` method signatures and
`local_runtime` / `local_endpoint` fields are reserved cleanly here and fail
closed with explicit messaging when invoked in `0.7.x`.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel

from core.exceptions import InvalidRequestError
from llm.base import BaseLLMClient
from llm.entities import (
    LLMGatewayConfig,
    LLMHealthResult,
    LLMJsonResponse,
    LocalRuntimeType,
)

LOCAL_BACKEND_UNAVAILABLE_REASON = (
    "当前版本（0.7.x）仅开放云端大模型 API 网关，"
    "本地模型后端（Ollama / vLLM）接口仅作预留尚未启用。"
)


class LocalLLMClientStub(BaseLLMClient):
    """Non-functional protocol stub reserving `ollama` / `vllm` hooks for future releases."""

    def __init__(
        self,
        *,
        local_runtime: LocalRuntimeType = "ollama",
        local_endpoint: str = "http://127.0.0.1:11434/v1",
        model_name: str = "reserved-local-model",
    ) -> None:
        self.local_runtime: LocalRuntimeType = local_runtime
        self.local_endpoint = local_endpoint.strip()
        self.model_name = model_name.strip() or "reserved-local-model"

    @classmethod
    def from_config(cls, config: LLMGatewayConfig) -> LocalLLMClientStub:
        """Instantiate stub from persisted/request `LLMGatewayConfig`."""
        return cls(
            local_runtime=config.local_runtime,
            local_endpoint=config.local_endpoint,
            model_name=config.model_name,
        )

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[BaseModel] | dict[str, Any] | None = None,
    ) -> LLMJsonResponse:
        _ = system_prompt, user_prompt, schema
        raise InvalidRequestError(LOCAL_BACKEND_UNAVAILABLE_REASON)

    async def health_check(self) -> LLMHealthResult:
        return LLMHealthResult(
            ok=False,
            latency_ms=0.0,
            model_name=self.model_name,
            provider_preset=self.local_runtime,
            provider_type="local",
            response_preview="",
            error=LOCAL_BACKEND_UNAVAILABLE_REASON,
        )
