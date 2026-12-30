"""
src/llm/secret_store.py
~~~~~~~~~~~~~~~~~~~~~~~
Local-only atomic configuration & API key vault for the Cloud LLM Gateway
(`data/config/llm_gateway.json`).

Enforces:
- Strict `provider_type == "cloud"` gate (HTTP 422 on `"local"` in `0.7.x`)
- Prefix-preserving masking (`sk-****8f2a` / `AIza****4f8a` / `****`)
- Instant `register_sensitive_secret` synchronization with `core.log_stream`
- Owner-only local ACLs (`restrict_local_owner_acl`)
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, cast
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from config.settings import Settings, get_settings
from core.exceptions import ErrorCode, InvalidRequestError, LLMGatewayError
from core.log_stream import register_sensitive_secret, unregister_sensitive_secret
from core.secret_vault import atomic_write_json_file, get_secret_vault, is_vault_ref
from llm.cloud_client import CloudOpenAICompatibleClient, FailoverCloudLLMClient
from llm.entities import (
    CLOUD_PROVIDER_PRESETS,
    LLMGatewayConfig,
    LLMGatewayPublicView,
    LLMPresetView,
    LLMProviderPreset,
    LLMProviderType,
    LocalRuntimeType,
)
from llm.local_stub import LOCAL_BACKEND_UNAVAILABLE_REASON

logger = logging.getLogger("llm.secret_store")

_VAULT_KEY_PRIMARY = "llm.primary.api_key"
_VAULT_KEY_FALLBACK = "llm.fallback.api_key"


def _normalize_origin(raw_url: str | None) -> tuple[str, str, int] | None:
    """Return canonical `(scheme, hostname, port)` for strict cross-origin comparisons."""
    clean = str(raw_url or "").strip()
    if not clean:
        return None
    try:
        parsed = urlsplit(clean)
    except ValueError:
        return None
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip("[]").strip(".").lower()
    if not scheme or not host:
        return None
    default_port = 443 if scheme == "https" else 80 if scheme == "http" else 0
    try:
        port = int(parsed.port) if parsed.port is not None else default_port
    except ValueError:
        return None
    return (scheme, host, port)


def _is_same_origin(url_a: str | None, url_b: str | None) -> bool:
    oa = _normalize_origin(url_a)
    ob = _normalize_origin(url_b)
    return oa is not None and oa == ob


def mask_llm_secret(secret: str | None) -> str | None:
    """
    Mask a cloud API key keeping recognized prefix (e.g. `sk-****8f2a`, `AIza****4f8a`).
    Short secrets are collapsed completely to `****`.
    """
    clean = str(secret or "").strip()
    if not clean:
        return None
    if len(clean) < 8:
        return "****"
    tail = clean[-4:]
    for prefix in ("sk-proj-", "sk-ant-", "sk-live-", "sk-", "AIza"):
        if clean.startswith(prefix) and len(clean) > len(prefix) + 4:
            return f"{prefix}****{tail}"
    return f"****{tail}"


class LLMGatewayStoredConfig(BaseModel):
    """Internal persisted JSON schema under `data/config/llm_gateway.json`."""

    model_config = ConfigDict(extra="ignore")

    provider_type: LLMProviderType = "cloud"
    provider_preset: LLMProviderPreset = "deepseek"
    base_url: str = "https://api.deepseek.com/v1"
    model_name: str = "deepseek-chat"
    timeout_seconds: float = 45.0
    max_concurrency: int = 2
    min_interval_seconds: float = 0.2
    enabled: bool = False
    api_key: str | None = None
    fallback_enabled: bool = False
    fallback_provider_preset: LLMProviderPreset = "deepseek"
    fallback_base_url: str = "https://api.deepseek.com/v1"
    fallback_model_name: str = "deepseek-chat"
    fallback_api_key: str | None = None
    primary_failover_timeout_seconds: float = 15.0
    local_runtime: LocalRuntimeType = "ollama"
    local_endpoint: str = "http://127.0.0.1:11434/v1"
    updated_at: str | None = None


def get_llm_gateway_config_path(settings: Settings | None = None) -> Path:
    """Return local path `data/config/llm_gateway.json` under active data root."""
    cfg = settings or get_settings()
    return cfg.data_root / "config" / "llm_gateway.json"


def _preset_views() -> list[LLMPresetView]:
    return [
        LLMPresetView(
            preset_id=spec.preset_id,
            display_name=spec.display_name,
            default_base_url=spec.default_base_url,
            default_model_name=spec.default_model_name,
            recommended_models=spec.recommended_models,
            notes=spec.notes,
        )
        for spec in CLOUD_PROVIDER_PRESETS.values()
    ]


def load_llm_gateway_store(settings: Settings | None = None) -> LLMGatewayStoredConfig:
    """
    Load persisted local gateway settings, seamlessly decrypting `$vault_ref` entries
    and auto-migrating legacy plaintext keys into `SecretVault`.
    """
    path = get_llm_gateway_config_path(settings)
    if not path.is_file():
        return LLMGatewayStoredConfig()
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return LLMGatewayStoredConfig()
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return LLMGatewayStoredConfig()

        vault = get_secret_vault(settings)
        raw_primary = parsed.get("api_key")
        raw_fallback = parsed.get("fallback_api_key")
        primary_key, migrated_pri = vault.load_and_migrate_secret(_VAULT_KEY_PRIMARY, raw_primary)
        fallback_key, migrated_fb = vault.load_and_migrate_secret(
            _VAULT_KEY_FALLBACK, raw_fallback
        )

        # Strip raw dict refs before validating Pydantic string fields
        if is_vault_ref(raw_primary) or isinstance(raw_primary, dict):
            parsed["api_key"] = None
        if is_vault_ref(raw_fallback) or isinstance(raw_fallback, dict):
            parsed["fallback_api_key"] = None

        store = LLMGatewayStoredConfig.model_validate(parsed)
        store = store.model_copy(
            update={"api_key": primary_key, "fallback_api_key": fallback_key}
        )

        if migrated_pri or migrated_fb:
            _persist_llm_store(store, settings=settings)

        if store.api_key and store.api_key.strip():
            register_sensitive_secret(store.api_key.strip())
        if store.fallback_api_key and store.fallback_api_key.strip():
            register_sensitive_secret(store.fallback_api_key.strip())
        # Enforce cloud-only policy even if disk file was hand-edited
        if store.provider_type != "cloud":
            store = store.model_copy(update={"provider_type": "cloud", "enabled": False})
        return store
    except Exception as exc:
        logger.warning("Failed to load LLM gateway config (%s); using defaults.", exc)
        return LLMGatewayStoredConfig()


def hydrate_registered_llm_secrets(settings: Settings | None = None) -> None:
    """Register persisted & environment LLM secrets with global log scrubber."""
    store = load_llm_gateway_store(settings)
    if store.api_key:
        register_sensitive_secret(store.api_key)
    if store.fallback_api_key:
        register_sensitive_secret(store.fallback_api_key)
    for env_name in ("MIE_LLM_API_KEY", "MIE_LLM_FALLBACK_API_KEY"):
        env_key = os.getenv(env_name, "").strip()
        if env_key:
            register_sensitive_secret(env_key)


def _persist_llm_store(
    store: LLMGatewayStoredConfig,
    settings: Settings | None = None,
) -> None:
    target = get_llm_gateway_config_path(settings)
    vault = get_secret_vault(settings)
    disk_data = store.model_dump(mode="json")
    disk_data["api_key"] = vault.store_secret_or_ref(_VAULT_KEY_PRIMARY, store.api_key)
    disk_data["fallback_api_key"] = vault.store_secret_or_ref(
        _VAULT_KEY_FALLBACK, store.fallback_api_key
    )
    atomic_write_json_file(
        target,
        json.dumps(disk_data, indent=2, ensure_ascii=False),
        prefix=".llm_gateway_",
    )


def resolve_llm_api_key(
    settings: Settings | None = None,
) -> tuple[str | None, str]:
    """Resolve primary plaintext LLM API key internally (`local_store` > `env` > `none`)."""
    store = load_llm_gateway_store(settings)
    if store.api_key and store.api_key.strip():
        clean = store.api_key.strip()
        register_sensitive_secret(clean)
        return clean, "local_store"
    env_val = os.getenv("MIE_LLM_API_KEY", "").strip()
    if env_val:
        register_sensitive_secret(env_val)
        return env_val, "env"
    return None, "none"


def resolve_llm_fallback_api_key(
    settings: Settings | None = None,
) -> tuple[str | None, str]:
    """Resolve effective plaintext fallback LLM API key internally."""
    store = load_llm_gateway_store(settings)
    if store.fallback_api_key and store.fallback_api_key.strip():
        clean = store.fallback_api_key.strip()
        register_sensitive_secret(clean)
        return clean, "local_store"
    env_val = os.getenv("MIE_LLM_FALLBACK_API_KEY", "").strip()
    if env_val:
        register_sensitive_secret(env_val)
        return env_val, "env"
    return None, "none"


def get_public_llm_gateway_config(
    settings: Settings | None = None,
) -> LLMGatewayPublicView:
    """Return strictly redacted public view of cloud LLM gateway settings."""
    store = load_llm_gateway_store(settings)
    preset_raw = os.getenv("MIE_LLM_PROVIDER_PRESET", "").strip().lower()
    effective_preset: LLMProviderPreset = store.provider_preset
    if not store.updated_at and preset_raw:
        for preset_key in CLOUD_PROVIDER_PRESETS:
            if preset_key == preset_raw:
                effective_preset = preset_key
                break

    spec = CLOUD_PROVIDER_PRESETS[effective_preset]
    env_base = os.getenv("MIE_LLM_BASE_URL", "").strip()
    env_model = os.getenv("MIE_LLM_MODEL_NAME", "").strip()
    base_url = store.base_url or env_base or spec.default_base_url
    model_name = store.model_name or env_model or spec.default_model_name

    plain_key, key_source = resolve_llm_api_key(settings)
    has_key = bool(plain_key)

    fb_spec = CLOUD_PROVIDER_PRESETS[store.fallback_provider_preset]
    fb_base = store.fallback_base_url or fb_spec.default_base_url
    fb_model = store.fallback_model_name or fb_spec.default_model_name
    fb_key, fb_key_source = resolve_llm_fallback_api_key(settings)
    fb_has_key = bool(fb_key)

    return LLMGatewayPublicView(
        provider_type="cloud",
        local_mode_supported=False,
        provider_preset=effective_preset,
        base_url=base_url,
        model_name=model_name,
        timeout_seconds=float(store.timeout_seconds),
        max_concurrency=int(store.max_concurrency),
        min_interval_seconds=float(store.min_interval_seconds),
        enabled=bool(store.enabled and has_key),
        has_api_key=has_key,
        masked_key=mask_llm_secret(plain_key) if has_key else None,
        key_source=cast(Literal["local_store", "env", "none"], key_source),
        local_runtime=store.local_runtime,
        local_endpoint=store.local_endpoint,
        fallback_enabled=bool(store.fallback_enabled and fb_has_key),
        fallback_provider_preset=store.fallback_provider_preset,
        fallback_base_url=fb_base,
        fallback_model_name=fb_model,
        fallback_has_api_key=fb_has_key,
        fallback_masked_key=mask_llm_secret(fb_key) if fb_has_key else None,
        fallback_key_source=cast(Literal["local_store", "env", "none"], fb_key_source),
        primary_failover_timeout_seconds=float(store.primary_failover_timeout_seconds),
        updated_at=store.updated_at,
        presets=_preset_views(),
    )


def _resolve_next_secret(
    *,
    current_key: str | None,
    new_key: str | None,
    clear_flag: bool,
) -> str | None:
    if new_key is not None and clear_flag:
        raise InvalidRequestError("Cannot simultaneously set api_key and clear_api_key=true.")
    if clear_flag:
        unregister_sensitive_secret(current_key)
        return None
    if new_key is not None:
        stripped = new_key.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
            raise InvalidRequestError("API key contains forbidden control characters.")
        if stripped and "****" not in stripped and not stripped.startswith("***"):
            unregister_sensitive_secret(current_key)
            register_sensitive_secret(stripped)
            return stripped
        if stripped == "":
            unregister_sensitive_secret(current_key)
            return None
    return current_key


def update_llm_gateway_config(
    *,
    provider_type: str | None = None,
    provider_preset: LLMProviderPreset | None = None,
    base_url: str | None = None,
    model_name: str | None = None,
    timeout_seconds: float | None = None,
    max_concurrency: int | None = None,
    min_interval_seconds: float | None = None,
    enabled: bool | None = None,
    api_key: str | None = None,
    clear_api_key: bool = False,
    fallback_enabled: bool | None = None,
    fallback_provider_preset: LLMProviderPreset | None = None,
    fallback_base_url: str | None = None,
    fallback_model_name: str | None = None,
    fallback_api_key: str | None = None,
    clear_fallback_api_key: bool = False,
    primary_failover_timeout_seconds: float | None = None,
    settings: Settings | None = None,
) -> LLMGatewayPublicView:
    """
    Validate and save Cloud LLM Gateway primary + optional fallback settings locally.

    Explicitly refuses `provider_type == "local"` (`HTTP 422`).
    """
    if provider_type is not None and provider_type.strip().lower() != "cloud":
        raise InvalidRequestError(LOCAL_BACKEND_UNAVAILABLE_REASON)

    current = load_llm_gateway_store(settings)
    next_preset: LLMProviderPreset = provider_preset or current.provider_preset
    spec = CLOUD_PROVIDER_PRESETS[next_preset]

    if base_url is not None and base_url.strip():
        clean_base = base_url.strip().rstrip("/")
        if not clean_base.startswith(("https://", "http://")):
            raise InvalidRequestError("Cloud LLM base_url must start with https:// or http://.")
        next_base = clean_base
    elif provider_preset is not None and provider_preset != current.provider_preset:
        next_base = spec.default_base_url
    else:
        next_base = current.base_url or spec.default_base_url

    if model_name is not None and model_name.strip():
        next_model = model_name.strip()
    elif provider_preset is not None and provider_preset != current.provider_preset:
        next_model = spec.default_model_name
    else:
        next_model = current.model_name or spec.default_model_name

    origin_changed = not _is_same_origin(next_base, current.base_url)
    has_explicit_new_key = (
        api_key is not None
        and api_key.strip() != ""
        and "****" not in api_key
        and not api_key.startswith("***")
    )
    if origin_changed and not has_explicit_new_key and not clear_api_key:
        # Prevent silently sending previously saved secret to a different host/origin
        unregister_sensitive_secret(current.api_key)
        next_key = None
    else:
        next_key = _resolve_next_secret(
            current_key=current.api_key,
            new_key=api_key,
            clear_flag=clear_api_key,
        )
    env_key_matches_origin = bool(
        os.getenv("MIE_LLM_API_KEY", "").strip()
        and (
            not os.getenv("MIE_LLM_BASE_URL", "").strip()
            and _is_same_origin(next_base, spec.default_base_url)
            or _is_same_origin(next_base, os.getenv("MIE_LLM_BASE_URL", "").strip())
        )
    )
    effective_has_key = bool(next_key or env_key_matches_origin)
    if origin_changed and not has_explicit_new_key:
        next_enabled = False
    elif enabled is not None:
        next_enabled = bool(enabled)
    elif api_key is not None and next_key:
        next_enabled = True
    else:
        next_enabled = bool(current.enabled and effective_has_key)

    # Fallback slot resolution
    next_fb_preset: LLMProviderPreset = (
        fallback_provider_preset or current.fallback_provider_preset
    )
    fb_spec = CLOUD_PROVIDER_PRESETS[next_fb_preset]
    if fallback_base_url is not None and fallback_base_url.strip():
        clean_fb_base = fallback_base_url.strip().rstrip("/")
        if not clean_fb_base.startswith(("https://", "http://")):
            raise InvalidRequestError(
                "Fallback Cloud LLM base_url must start with https:// or http://."
            )
        next_fb_base = clean_fb_base
    elif (
        fallback_provider_preset is not None
        and fallback_provider_preset != current.fallback_provider_preset
    ):
        next_fb_base = fb_spec.default_base_url
    else:
        next_fb_base = current.fallback_base_url or fb_spec.default_base_url

    if fallback_model_name is not None and fallback_model_name.strip():
        next_fb_model = fallback_model_name.strip()
    elif (
        fallback_provider_preset is not None
        and fallback_provider_preset != current.fallback_provider_preset
    ):
        next_fb_model = fb_spec.default_model_name
    else:
        next_fb_model = current.fallback_model_name or fb_spec.default_model_name

    fb_origin_changed = not _is_same_origin(next_fb_base, current.fallback_base_url)
    has_explicit_new_fb_key = (
        fallback_api_key is not None
        and fallback_api_key.strip() != ""
        and "****" not in fallback_api_key
        and not fallback_api_key.startswith("***")
    )
    if fb_origin_changed and not has_explicit_new_fb_key and not clear_fallback_api_key:
        unregister_sensitive_secret(current.fallback_api_key)
        next_fb_key = None
    else:
        next_fb_key = _resolve_next_secret(
            current_key=current.fallback_api_key,
            new_key=fallback_api_key,
            clear_flag=clear_fallback_api_key,
        )
    effective_fb_has_key = bool(
        next_fb_key
        or (
            os.getenv("MIE_LLM_FALLBACK_API_KEY", "").strip()
            and not fb_origin_changed
        )
    )
    if fb_origin_changed and not has_explicit_new_fb_key:
        next_fb_enabled = False
    elif fallback_enabled is not None:
        next_fb_enabled = bool(fallback_enabled)
    elif fallback_api_key is not None and next_fb_key:
        next_fb_enabled = True
    else:
        next_fb_enabled = bool(current.fallback_enabled and effective_fb_has_key)

    next_failover_timeout = (
        float(primary_failover_timeout_seconds)
        if primary_failover_timeout_seconds is not None
        else float(current.primary_failover_timeout_seconds)
    )

    updated = LLMGatewayStoredConfig(
        provider_type="cloud",
        provider_preset=next_preset,
        base_url=next_base,
        model_name=next_model,
        timeout_seconds=(
            float(timeout_seconds) if timeout_seconds is not None else current.timeout_seconds
        ),
        max_concurrency=(
            int(max_concurrency) if max_concurrency is not None else current.max_concurrency
        ),
        min_interval_seconds=(
            float(min_interval_seconds)
            if min_interval_seconds is not None
            else current.min_interval_seconds
        ),
        enabled=next_enabled,
        api_key=next_key,
        fallback_enabled=next_fb_enabled,
        fallback_provider_preset=next_fb_preset,
        fallback_base_url=next_fb_base,
        fallback_model_name=next_fb_model,
        fallback_api_key=next_fb_key,
        primary_failover_timeout_seconds=next_failover_timeout,
        local_runtime=current.local_runtime,
        local_endpoint=current.local_endpoint,
        updated_at=datetime.now(UTC).isoformat(),
    )
    # Validate numeric bounds via LLMGatewayConfig
    LLMGatewayConfig(
        provider_type="cloud",
        provider_preset=updated.provider_preset,
        base_url=updated.base_url,
        model_name=updated.model_name,
        timeout_seconds=updated.timeout_seconds,
        max_concurrency=updated.max_concurrency,
        min_interval_seconds=updated.min_interval_seconds,
        enabled=updated.enabled,
        fallback_enabled=updated.fallback_enabled,
        fallback_provider_preset=updated.fallback_provider_preset,
        fallback_base_url=updated.fallback_base_url,
        fallback_model_name=updated.fallback_model_name,
        primary_failover_timeout_seconds=updated.primary_failover_timeout_seconds,
    )
    _persist_llm_store(updated, settings=settings)
    return get_public_llm_gateway_config(settings=settings)


def clear_llm_gateway_config(
    *,
    slot: Literal["all", "primary", "fallback"] = "all",
    settings: Settings | None = None,
) -> LLMGatewayPublicView:
    """Reset primary, fallback, or both Cloud LLM Gateway slots & purge registered secrets."""
    current = load_llm_gateway_store(settings)
    ds_spec = CLOUD_PROVIDER_PRESETS["deepseek"]

    updates: dict[str, object] = {"updated_at": datetime.now(UTC).isoformat()}
    if slot in ("all", "primary"):
        unregister_sensitive_secret(current.api_key)
        updates.update(
            {
                "provider_type": "cloud",
                "provider_preset": "deepseek",
                "base_url": ds_spec.default_base_url,
                "model_name": ds_spec.default_model_name,
                "enabled": False,
                "api_key": None,
            }
        )
    if slot in ("all", "fallback"):
        unregister_sensitive_secret(current.fallback_api_key)
        updates.update(
            {
                "fallback_enabled": False,
                "fallback_provider_preset": "deepseek",
                "fallback_base_url": ds_spec.default_base_url,
                "fallback_model_name": ds_spec.default_model_name,
                "fallback_api_key": None,
                "primary_failover_timeout_seconds": 15.0,
            }
        )

    updated = current.model_copy(update=updates)
    _persist_llm_store(updated, settings=settings)
    return get_public_llm_gateway_config(settings=settings)


def build_llm_client_from_config(
    *,
    provider_type: str | None = None,
    provider_preset: LLMProviderPreset | None = None,
    base_url: str | None = None,
    model_name: str | None = None,
    api_key: str | None = None,
    timeout_seconds: float | None = None,
    slot: Literal["primary", "fallback"] = "primary",
    max_retries: int = 2,
    settings: Settings | None = None,
) -> CloudOpenAICompatibleClient:
    """
    Construct a `CloudOpenAICompatibleClient` from draft overrides or saved settings
    for either `primary` or `fallback` slot.
    """
    if provider_type is not None and provider_type.strip().lower() != "cloud":
        raise InvalidRequestError(LOCAL_BACKEND_UNAVAILABLE_REASON)

    cfg = settings or get_settings()
    store = load_llm_gateway_store(cfg)
    stored_preset = (
        store.fallback_provider_preset if slot == "fallback" else store.provider_preset
    )
    stored_base = store.fallback_base_url if slot == "fallback" else store.base_url
    stored_model = store.fallback_model_name if slot == "fallback" else store.model_name

    preset: LLMProviderPreset = provider_preset or stored_preset
    spec = CLOUD_PROVIDER_PRESETS[preset]

    resolved_base = (
        base_url.strip()
        if base_url and base_url.strip()
        else (spec.default_base_url if provider_preset else stored_base or spec.default_base_url)
    )
    resolved_model = (
        model_name.strip()
        if model_name and model_name.strip()
        else (
            spec.default_model_name
            if provider_preset
            else stored_model or spec.default_model_name
        )
    )
    resolved_key: str | None = None
    if api_key and api_key.strip() and "****" not in api_key and not api_key.startswith("***"):
        resolved_key = api_key.strip()
        register_sensitive_secret(resolved_key)
    else:
        # Strict cross-origin guard: never send stored/env API keys to an overridden base_url
        if base_url and base_url.strip() and not _is_same_origin(resolved_base, stored_base):
            raise LLMGatewayError(
                ErrorCode.LLM_INVALID_API.value,
                "跨源地址测试必须显式提供新的 API Key（禁止向异源 base_url 回落携带已存密钥）。",
                http_status=422,
                provider_preset=preset,
            )
        if slot == "fallback":
            resolved_key, _ = resolve_llm_fallback_api_key(cfg)
        else:
            resolved_key, _ = resolve_llm_api_key(cfg)

    if not resolved_key:
        raise LLMGatewayError(
            ErrorCode.LLM_INVALID_API.value,
            "请配置正确 API：当前大模型 API Key 未配置、已失效或模型地址不正确。",
            http_status=422,
            provider_preset=preset,
        )

    gateway_cfg = LLMGatewayConfig(
        provider_type="cloud",
        provider_preset=preset,
        base_url=resolved_base,
        model_name=resolved_model,
        timeout_seconds=float(timeout_seconds or store.timeout_seconds),
        max_concurrency=store.max_concurrency,
        min_interval_seconds=store.min_interval_seconds,
        enabled=True,
    )
    return CloudOpenAICompatibleClient(
        gateway_cfg,
        api_key=resolved_key,
        proxy_url=cfg.proxy_url,
        max_retries=max_retries,
    )


def build_failover_llm_client(
    *,
    settings: Settings | None = None,
) -> FailoverCloudLLMClient:
    """
    Build `FailoverCloudLLMClient` wiring saved primary & optional fallback Cloud LLMs.
    Raises `LLMGatewayError(llm_invalid_api)` cleanly if neither slot is configured.
    """
    cfg = settings or get_settings()
    store = load_llm_gateway_store(cfg)
    fb_key, _ = resolve_llm_fallback_api_key(cfg)
    pri_key, _ = resolve_llm_api_key(cfg)

    fallback_client: CloudOpenAICompatibleClient | None = None
    if store.fallback_enabled and fb_key:
        fallback_client = build_llm_client_from_config(
            slot="fallback",
            max_retries=1,
            settings=cfg,
        )

    primary_client: CloudOpenAICompatibleClient | None = None
    if store.enabled and pri_key:
        # When fallback is armed, avoid slow retry loops on dead primary before switching
        primary_client = build_llm_client_from_config(
            slot="primary",
            max_retries=0 if fallback_client is not None else 1,
            settings=cfg,
        )
    elif pri_key and fallback_client is None and store.enabled:
        primary_client = build_llm_client_from_config(slot="primary", settings=cfg)

    if primary_client is None and fallback_client is None:
        raise LLMGatewayError(
            ErrorCode.LLM_INVALID_API.value,
            "请配置正确 API：当前大模型 API Key 未配置、已失效或模型地址不正确。",
            http_status=422,
            provider_preset=store.provider_preset,
        )

    return FailoverCloudLLMClient(
        primary=primary_client,
        fallback=fallback_client,
        primary_failover_timeout_seconds=float(store.primary_failover_timeout_seconds),
    )
