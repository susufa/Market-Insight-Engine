"""
src/llm/cloud_client.py
~~~~~~~~~~~~~~~~~~~~~~~
Cloud OpenAI-compatible asynchronous LLM client (`0.7.2`).

Supports DeepSeek, Alibaba DashScope (Qwen), OpenAI, Google Gemini
OpenAI-compatible endpoint, Zhipu GLM, and arbitrary HTTPS OpenAI-compatible
relays via `httpx.AsyncClient`. Enforces concurrency caps, minimum request
spacing, `MIE_PROXY_URL` pass-through, JSON-mode auto-fallback, transient
backoff retries, and full secret redaction on every error/log path.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import ssl
import time
from typing import Any

import httpx
from pydantic import BaseModel, ValidationError

from core.exceptions import (
    DataSourceRateLimitError,
    DataSourceUnavailableError,
    ErrorCode,
    InvalidRequestError,
    LLMGatewayError,
)
from core.log_stream import register_sensitive_secret, sanitize_log_text
from core.metrics import get_metrics_registry
from core.network_proxy import (
    borrow_shared_async_client,
    send_with_ssrf_redirect_guard,
)
from core.provider_config import validate_external_api_url
from core.version import APP_VERSION
from llm.base import BaseLLMClient, parse_and_validate_json
from llm.entities import (
    CLOUD_PROVIDER_PRESETS,
    LLMGatewayConfig,
    LLMHealthResult,
    LLMJsonResponse,
)
from news.providers.base import resolve_effective_proxy


def _record_llm_error_metric(exc: BaseException, elapsed_ms: float) -> None:
    reg = get_metrics_registry()
    reg.observe_latency("llm.latency_ms", elapsed_ms)
    msg = str(exc).lower()
    if (
        isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException))
        or "timeout" in msg
    ):
        bucket = "timeout"
    elif isinstance(exc, DataSourceRateLimitError) or "429" in msg or "rate_limit" in msg:
        bucket = "rate_limit"
    elif "401" in msg or "403" in msg or "invalid_api" in msg or "auth" in msg:
        bucket = "auth"
    elif (
        isinstance(
            exc,
            (httpx.ConnectError, httpx.ProxyError, ssl.SSLError, socket.gaierror, ConnectionError),
        )
        or "proxy" in msg
    ):
        bucket = "network"
    elif isinstance(exc, (ValueError, ValidationError)):
        bucket = "parse"
    else:
        bucket = "other"
    reg.inc_counter(f"llm.errors.{bucket}", 1)


def _is_network_proxy_exception(exc: BaseException) -> bool:
    cur: BaseException | None = exc
    visited: set[int] = set()
    while cur is not None and id(cur) not in visited:
        visited.add(id(cur))
        if isinstance(
            cur,
            (
                TimeoutError,
                asyncio.TimeoutError,
                httpx.TimeoutException,
                httpx.ConnectError,
                httpx.ProxyError,
                ssl.SSLError,
                socket.gaierror,
                ConnectionError,
            ),
        ):
            return True
        if isinstance(cur, httpx.HTTPError) and not isinstance(cur, httpx.HTTPStatusError):
            return True
        msg = str(cur).lower()
        if any(
            tok in msg
            for tok in (
                "connecterror",
                "connecttimeout",
                "readtimeout",
                "proxy",
                "ssl",
                "handshake",
                "getaddrinfo",
                "name resolution",
                "connection reset",
                "timed out",
                "network is unreachable",
            )
        ):
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def classify_llm_exception(
    exc: BaseException,
    *,
    api_key: str = "",
    provider_preset: str = "",
) -> LLMGatewayError:
    """Convert any upstream/client failure into a redacted, actionable `LLMGatewayError`."""
    if isinstance(exc, LLMGatewayError):
        safe_msg = _scrub_secret(exc.message, api_key)
        return LLMGatewayError(
            exc.error_code,
            safe_msg,
            http_status=exc.http_status or 422,
            provider_preset=provider_preset or str(exc.meta.get("provider_preset") or ""),
            meta={k: v for k, v in exc.meta.items() if k != "error_code"},
        )

    safe_detail = _scrub_secret(str(exc or type(exc).__name__), api_key)
    if isinstance(exc, DataSourceRateLimitError):
        return LLMGatewayError(
            ErrorCode.LLM_RATE_LIMITED.value,
            f"云端模型服务请求触发限流 (HTTP 429)，请稍后重试。{safe_detail}",
            http_status=429,
            provider_preset=provider_preset or exc.source_id,
            meta={"retry_after": exc.retry_after} if exc.retry_after else None,
        )

    if _is_network_proxy_exception(exc):
        return LLMGatewayError(
            ErrorCode.LLM_NETWORK_PROXY_REQUIRED.value,
            (
                "需要开启代理：无法连接到当前大模型服务，请检查网络或开启代理后重试。"
                f" ({safe_detail})"
            ),
            http_status=503,
            provider_preset=provider_preset,
        )

    if isinstance(exc, httpx.HTTPStatusError):
        st = int(exc.response.status_code)
        if st in (401, 403):
            return LLMGatewayError(
                ErrorCode.LLM_INVALID_API.value,
                f"请配置正确 API：当前大模型 API Key 未配置、已失效或无访问权限 (HTTP {st})。",
                http_status=401,
                provider_preset=provider_preset,
                meta={"http_status": st},
            )
        if st == 404:
            return LLMGatewayError(
                ErrorCode.LLM_INVALID_API.value,
                "请配置正确 API：当前大模型接口地址或模型名称不存在 (HTTP 404)。",
                http_status=422,
                provider_preset=provider_preset,
                meta={"http_status": 404},
            )
        if st == 429:
            return LLMGatewayError(
                ErrorCode.LLM_RATE_LIMITED.value,
                "云端模型服务请求触发限流 (HTTP 429)，请稍后重试。",
                http_status=429,
                provider_preset=provider_preset,
                meta={"http_status": 429, "retry_after": 30.0},
            )
        return LLMGatewayError(
            ErrorCode.LLM_UPSTREAM_ERROR.value,
            f"云端大模型服务端异常 (HTTP {st})：{safe_detail}",
            http_status=502,
            provider_preset=provider_preset,
            meta={"http_status": st},
        )

    lower_msg = safe_detail.lower()
    is_auth_err = (
        isinstance(exc, InvalidRequestError)
        and any(
            tok in lower_msg
            for tok in ("api key", "key", "unauthorized", "model", "401", "403", "404")
        )
    ) or any(
        tok in lower_msg
        for tok in ("401", "403", "authentication failed", "invalid_api_key", "incorrect api key")
    )
    if is_auth_err:
        return LLMGatewayError(
            ErrorCode.LLM_INVALID_API.value,
            (
                "请配置正确 API：当前大模型 API Key 未配置、已失效或模型地址不正确。"
                f"({safe_detail})"
            ),
            http_status=422,
            provider_preset=provider_preset,
        )

    if isinstance(exc, DataSourceUnavailableError) or "5xx" in lower_msg or "http 5" in lower_msg:
        return LLMGatewayError(
            ErrorCode.LLM_UPSTREAM_ERROR.value,
            f"云端大模型服务端暂时不可用：{safe_detail}",
            http_status=502,
            provider_preset=provider_preset,
        )

    return LLMGatewayError(
        ErrorCode.LLM_UPSTREAM_ERROR.value,
        f"云端大模型调用失败：{safe_detail}",
        http_status=502,
        provider_preset=provider_preset,
    )


def _summarize_failover_reason(exc: BaseException, api_key: str = "") -> str:
    if isinstance(exc, (TimeoutError, asyncio.TimeoutError, httpx.TimeoutException)):
        return "primary_timeout"
    if isinstance(exc, LLMGatewayError):
        return f"{exc.error_code}"
    if _is_network_proxy_exception(exc):
        return ErrorCode.LLM_NETWORK_PROXY_REQUIRED.value
    return _scrub_secret(type(exc).__name__, api_key)[:64]


def _build_chat_completions_url(base_url: str) -> str:
    clean = str(base_url or "").strip().rstrip("/")
    if not clean:
        raise InvalidRequestError("Cloud LLM base_url must not be empty.")
    if clean.endswith("/chat/completions"):
        return clean
    return f"{clean}/chat/completions"


def _scrub_secret(text: str, api_key: str) -> str:
    scrubbed = sanitize_log_text(str(text or ""))
    if api_key and len(api_key) >= 4 and api_key in scrubbed:
        scrubbed = scrubbed.replace(api_key, "***REDACTED***")
    return scrubbed


class CloudOpenAICompatibleClient(BaseLLMClient):
    """Lightweight OpenAI-compatible HTTP gateway built over `httpx.AsyncClient`."""

    def __init__(
        self,
        config: LLMGatewayConfig,
        *,
        api_key: str,
        proxy_url: str | None = None,
        max_retries: int = 2,
    ) -> None:
        if config.provider_type != "cloud":
            raise InvalidRequestError(
                "CloudOpenAICompatibleClient only accepts provider_type='cloud'."
            )
        clean_key = str(api_key or "").strip()
        if not clean_key:
            raise InvalidRequestError("Cloud LLM API key must not be empty.")
        register_sensitive_secret(clean_key)

        spec = CLOUD_PROVIDER_PRESETS.get(config.provider_preset)
        effective_base = config.base_url.strip() or (spec.default_base_url if spec else "")
        effective_model = config.model_name.strip() or (spec.default_model_name if spec else "")
        if not effective_base or not effective_model:
            raise InvalidRequestError("Cloud LLM requires both base_url and model_name.")

        self._config = config
        self._api_key = clean_key
        self._base_url = effective_base.rstrip("/")
        self._endpoint_url = _build_chat_completions_url(self._base_url)
        self._model_name = effective_model
        self._proxy_url = resolve_effective_proxy(proxy_url)
        self._max_retries = max(0, int(max_retries))
        self._semaphore = asyncio.Semaphore(max(1, int(config.max_concurrency)))
        self._rate_lock = asyncio.Lock()
        self._last_request_monotonic: float = 0.0

    async def _acquire_rate_slot(self) -> None:
        min_gap = max(0.0, float(self._config.min_interval_seconds))
        if min_gap <= 0:
            return
        async with self._rate_lock:
            now = time.monotonic()
            wait_s = (self._last_request_monotonic + min_gap) - now
            if wait_s > 0:
                await asyncio.sleep(wait_s)
            self._last_request_monotonic = time.monotonic()

    async def _post_completion(
        self,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "User-Agent": f"MarketInsightEngine-LLMGateway/{APP_VERSION}",
        }
        last_exc: Exception | None = None

        for attempt in range(self._max_retries + 1):
            backoff_delay: float | None = None
            async with self._semaphore, borrow_shared_async_client(
                self._endpoint_url,
                self._proxy_url,
                timeout_seconds=float(self._config.timeout_seconds),
            ) as client:
                await self._acquire_rate_slot()
                try:
                    resp = await send_with_ssrf_redirect_guard(
                        client,
                        "POST",
                        self._endpoint_url,
                        headers=headers,
                        json_body=payload,
                        url_validator=validate_external_api_url,
                    )
                    if resp.status_code == 429:
                        if attempt < self._max_retries:
                            backoff_delay = min(4.0, 0.5 * (2**attempt))
                        else:
                            raise LLMGatewayError(
                                ErrorCode.LLM_RATE_LIMITED.value,
                                (
                                    f"云端模型服务 ({self._config.provider_preset}) "
                                    "请求触发限流 (HTTP 429)，请稍后重试。"
                                ),
                                http_status=429,
                                provider_preset=self._config.provider_preset,
                                meta={"http_status": 429, "retry_after": 30.0},
                            )
                    elif resp.status_code in (401, 403):
                        raise LLMGatewayError(
                            ErrorCode.LLM_INVALID_API.value,
                            (
                                f"请配置正确 API：当前大模型 API Key 未配置、已失效或鉴权未通过 "
                                f"(HTTP {resp.status_code})。"
                            ),
                            http_status=401,
                            provider_preset=self._config.provider_preset,
                            meta={"http_status": resp.status_code},
                        )
                    elif resp.status_code == 404:
                        raise LLMGatewayError(
                            ErrorCode.LLM_INVALID_API.value,
                            "请配置正确 API：当前大模型接口地址或模型名称不存在 (HTTP 404)。",
                            http_status=422,
                            provider_preset=self._config.provider_preset,
                            meta={"http_status": 404},
                        )
                    elif resp.status_code == 400 and "response_format" in payload:
                        raise ValueError(
                            _scrub_secret(
                                f"HTTP 400 response_format rejected: {resp.text[:240]}",
                                self._api_key,
                            )
                        )
                    elif resp.status_code >= 500:
                        if attempt < self._max_retries:
                            backoff_delay = min(4.0, 0.4 * (2**attempt))
                        else:
                            raise LLMGatewayError(
                                ErrorCode.LLM_UPSTREAM_ERROR.value,
                                f"云端大模型服务端返回异常 HTTP {resp.status_code}。",
                                http_status=502,
                                provider_preset=self._config.provider_preset,
                                meta={"http_status": resp.status_code},
                            )
                    else:
                        resp.raise_for_status()
                        decoded: dict[str, Any] = resp.json()
                        return decoded
                except (
                    LLMGatewayError,
                    DataSourceRateLimitError,
                    DataSourceUnavailableError,
                    InvalidRequestError,
                    ValueError,
                ):
                    raise
                except httpx.TimeoutException as exc:
                    last_exc = exc
                    if attempt < self._max_retries:
                        backoff_delay = min(4.0, 0.4 * (2**attempt))
                except (httpx.HTTPError, OSError) as exc:
                    last_exc = exc
                    if attempt < self._max_retries:
                        backoff_delay = min(4.0, 0.4 * (2**attempt))

            # Retry backoff sleep runs strictly OUTSIDE `self._semaphore` to avoid starvation
            if backoff_delay is not None:
                await asyncio.sleep(backoff_delay)

        raise classify_llm_exception(
            last_exc or RuntimeError("cloud LLM request failed"),
            api_key=self._api_key,
            provider_preset=self._config.provider_preset,
        )

    @staticmethod
    def _extract_choice_text(data: dict[str, Any]) -> str:
        choices = data.get("choices") or []
        if not isinstance(choices, list) or not choices:
            raise ValueError("Cloud LLM response contained no choices.")
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        if isinstance(content, list):
            parts = [str(part.get("text", "")) for part in content if isinstance(part, dict)]
            return "".join(parts).strip()
        return str(content or "").strip()

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[BaseModel] | dict[str, Any] | None = None,
    ) -> LLMJsonResponse:
        started = time.perf_counter()
        messages = [
            {
                "role": "system",
                "content": f"{system_prompt}\nRespond strictly with a valid JSON object.",
            },
            {"role": "user", "content": user_prompt},
        ]
        base_payload: dict[str, Any] = {
            "model": self._model_name,
            "messages": messages,
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        }

        used_fallback = False
        try:
            raw_resp = await self._post_completion(base_payload)
        except ValueError as exc:
            if "response_format" not in str(exc):
                get_metrics_registry().inc_counter("llm.errors.parse", 1)
                get_metrics_registry().observe_latency(
                    "llm.latency_ms", (time.perf_counter() - started) * 1000.0
                )
                raise
            used_fallback = True
            fallback_payload = {
                k: v for k, v in base_payload.items() if k != "response_format"
            }
            try:
                raw_resp = await self._post_completion(fallback_payload)
            except Exception as fb_exc:
                _record_llm_error_metric(fb_exc, (time.perf_counter() - started) * 1000.0)
                raise
        except Exception as exc:
            _record_llm_error_metric(exc, (time.perf_counter() - started) * 1000.0)
            raise

        raw_text = self._extract_choice_text(raw_resp)
        try:
            parsed = parse_and_validate_json(raw_text, schema=schema)
        except Exception:
            get_metrics_registry().inc_counter("llm.errors.parse", 1)
            get_metrics_registry().observe_latency(
                "llm.latency_ms", (time.perf_counter() - started) * 1000.0
            )
            raise
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        get_metrics_registry().observe_latency("llm.latency_ms", elapsed_ms)

        usage = raw_resp.get("usage") if isinstance(raw_resp.get("usage"), dict) else {}
        total_reported = (
            int(usage["total_tokens"])
            if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), (int, float))
            else None
        )

        return LLMJsonResponse(
            data=parsed,
            raw_text=raw_text,
            model_name=str(raw_resp.get("model") or self._model_name),
            provider_preset=self._config.provider_preset,
            latency_ms=elapsed_ms,
            prompt_tokens_est=self.estimate_tokens(f"{system_prompt}\n{user_prompt}"),
            completion_tokens_est=self.estimate_tokens(raw_text),
            total_tokens_reported=total_reported,
            used_json_fallback=used_fallback,
        )

    async def health_check(self) -> LLMHealthResult:
        started = time.perf_counter()
        try:
            res = await self.complete_json(
                "You are a concise connectivity probe.",
                'Reply with JSON: {"status": "ok"}',
            )
            preview = str(res.data.get("status") or "ok")[:48]
            return LLMHealthResult(
                ok=True,
                latency_ms=res.latency_ms,
                model_name=res.model_name,
                provider_preset=self._config.provider_preset,
                provider_type="cloud",
                response_preview=preview,
                error=None,
                error_code=None,
            )
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
            triaged = classify_llm_exception(
                exc,
                api_key=self._api_key,
                provider_preset=self._config.provider_preset,
            )
            return LLMHealthResult(
                ok=False,
                latency_ms=elapsed_ms,
                model_name=self._model_name,
                provider_preset=self._config.provider_preset,
                provider_type="cloud",
                response_preview="",
                error=triaged.message[:240],
                error_code=triaged.error_code,
            )


class FailoverCloudLLMClient(BaseLLMClient):
    """
    Dual Cloud LLM failover wrapper (`0.7.5.5`):
    - Invokes `primary` under strict `asyncio.wait_for(timeout=primary_failover_timeout_seconds)`.
    - On timeout or upstream/network/auth failure, immediately cancels `primary` (closing
      underlying HTTP sockets cleanly) and fails over to `fallback` when configured.
    """

    def __init__(
        self,
        *,
        primary: CloudOpenAICompatibleClient | None,
        fallback: CloudOpenAICompatibleClient | None = None,
        primary_failover_timeout_seconds: float = 15.0,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.primary_failover_timeout_seconds = max(0.05, float(primary_failover_timeout_seconds))

    async def complete_json(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[BaseModel] | dict[str, Any] | None = None,
    ) -> LLMJsonResponse:
        if self.primary is None and self.fallback is None:
            raise LLMGatewayError(
                ErrorCode.LLM_INVALID_API.value,
                "请配置正确 API：当前大模型 API Key 未配置、已失效或模型地址不正确。",
                http_status=422,
            )

        if self.primary is None and self.fallback is not None:
            try:
                fb_only = await self.fallback.complete_json(
                    system_prompt, user_prompt, schema=schema
                )
            except ValueError:
                raise
            except Exception as exc:
                raise classify_llm_exception(
                    exc,
                    api_key=self.fallback._api_key,
                    provider_preset=self.fallback._config.provider_preset,
                ) from exc
            return fb_only.model_copy(
                update={
                    "used_fallback": True,
                    "failover_reason": "primary_unconfigured",
                }
            )

        assert self.primary is not None
        if self.fallback is None:
            try:
                return await self.primary.complete_json(
                    system_prompt, user_prompt, schema=schema
                )
            except ValueError:
                raise
            except Exception as exc:
                raise classify_llm_exception(
                    exc,
                    api_key=self.primary._api_key,
                    provider_preset=self.primary._config.provider_preset,
                ) from exc

        try:
            # Timeout guarantees slow/hanging primary coroutine receives CancelledError
            return await asyncio.wait_for(
                self.primary.complete_json(system_prompt, user_prompt, schema=schema),
                timeout=self.primary_failover_timeout_seconds,
            )
        except asyncio.CancelledError:
            raise
        except Exception as primary_exc:
            reason = _summarize_failover_reason(primary_exc, api_key=self.primary._api_key)
            try:
                fb_resp = await self.fallback.complete_json(
                    system_prompt, user_prompt, schema=schema
                )
            except ValueError:
                raise
            except Exception as fb_exc:
                raise classify_llm_exception(
                    fb_exc,
                    api_key=self.fallback._api_key,
                    provider_preset=self.fallback._config.provider_preset,
                ) from fb_exc
            return fb_resp.model_copy(
                update={
                    "used_fallback": True,
                    "failover_reason": reason,
                    "primary_provider_preset": self.primary._config.provider_preset,
                    "primary_model_name": self.primary._model_name,
                }
            )

    async def health_check(self) -> LLMHealthResult:
        target = self.primary or self.fallback
        if target is None:
            return LLMHealthResult(
                ok=False,
                latency_ms=0.0,
                model_name="",
                provider_preset="custom",
                provider_type="cloud",
                error="请配置正确 API：尚未配置云端大模型 API Key。",
                error_code=ErrorCode.LLM_INVALID_API.value,
            )
        return await target.health_check()


_LLM_CALL_LOGGER = logging.getLogger(__name__)


async def invoke_json_with_parse_retry(
    client: FailoverCloudLLMClient,
    *,
    system_prompt: str,
    user_prompt: str,
    schema_cls: type[BaseModel],
    log_tag: str,
) -> tuple[LLMJsonResponse, Any]:
    """Call `FailoverCloudLLMClient`, propagating triaged errors and retrying JSON errors once."""
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            llm_resp = await client.complete_json(
                system_prompt,
                user_prompt,
                schema=schema_cls,
            )
            parsed = schema_cls.model_validate(llm_resp.data)
            return llm_resp, parsed
        except LLMGatewayError:
            raise
        except (ValueError, ValidationError) as exc:
            last_err = exc
            _LLM_CALL_LOGGER.warning(
                "LLM JSON parse retry %d failed for %s: %s",
                attempt + 1,
                log_tag,
                sanitize_log_text(str(exc)),
            )
        except Exception as exc:
            raise classify_llm_exception(exc) from exc

    safe_err = sanitize_log_text(str(last_err or "unknown error"))
    raise InvalidRequestError(f"Cloud LLM output validation failed after retry: {safe_err}")
