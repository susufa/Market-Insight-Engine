"""
src/news/secret_store.py
~~~~~~~~~~~~~~~~~~~~~~~~
Local-only atomic storage, owner-ACL hardening, env fallback, and masking for
authoritative news provider API keys (`data/config/news_providers.json`).

Security invariant (0.7.1): Plaintext API keys are stored strictly on disk
under `data/config/news_providers.json` (never in repo source or exports), and
are NEVER emitted in API GET responses, SSE streams, or exception messages.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from config.settings import Settings, get_settings
from core.exceptions import InvalidRequestError
from core.log_stream import register_sensitive_secret, unregister_sensitive_secret
from core.secret_vault import atomic_write_json_file, get_secret_vault, is_vault_ref
from news.entities import NewsCategory, SourceTier
from news.governance import (
    AUTHORITATIVE_PROVIDER_IDS,
    AUTHORITATIVE_PROVIDER_SPECS,
    assert_authoritative_provider,
)

logger = logging.getLogger("news.secret_store")


def _vault_key_for_news_provider(provider_id: str) -> str:
    return f"news.{provider_id}.api_key"


def mask_secret(secret: str | None) -> str | None:
    """
    Mask a plaintext secret keeping only trailing characters (e.g., `***4f8a`).
    Returns `None` when empty or unset.
    """
    clean = str(secret or "").strip()
    if not clean:
        return None
    if len(clean) >= 6:
        return f"***{clean[-4:]}"
    if len(clean) >= 3:
        return f"***{clean[-1:]}"
    return "***"


class NewsProviderStoredEntry(BaseModel):
    """Internal on-disk provider configuration (contains local secret if set)."""

    model_config = ConfigDict(extra="ignore")

    enabled: bool = True
    api_key: str | None = None
    enabled_subfeeds: list[str] = Field(default_factory=list)


class NewsProvidersStore(BaseModel):
    """Root JSON schema persisted to `data/config/news_providers.json`."""

    model_config = ConfigDict(extra="ignore")

    providers: dict[str, NewsProviderStoredEntry] = Field(default_factory=dict)
    retention_days: int | None = None
    updated_at: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class NewsProviderPublicView(BaseModel):
    """Sanitized public view returned by `GET /api/v1/news/providers`."""

    model_config = ConfigDict(frozen=True)

    provider_id: str
    display_name: str
    enabled: bool
    requires_api_key: bool
    has_api_key: bool
    masked_key: str | None = None
    key_source: str = "none"  # "local_store" | "env" | "none"
    supported_categories: tuple[NewsCategory, ...]
    source_tiers: tuple[SourceTier, ...]
    description: str
    enabled_subfeeds: list[str] = Field(default_factory=list)


def get_news_providers_config_path(settings: Settings | None = None) -> Path:
    """Return local path `data/config/news_providers.json` under active data root."""
    cfg = settings or get_settings()
    return cfg.data_root / "config" / "news_providers.json"


def _default_provider_enabled(provider_id: str) -> bool:
    spec = AUTHORITATIVE_PROVIDER_SPECS[provider_id]
    # Keyless authoritative feeds are enabled out of the box; API-key providers enable on key set
    return not spec.requires_api_key


def load_news_providers_store(settings: Settings | None = None) -> NewsProvidersStore:
    """
    Load persisted local news provider settings, transparently decrypting `$vault_ref`
    entries and auto-migrating legacy plaintext keys into `SecretVault`.
    """
    path = get_news_providers_config_path(settings)
    if not path.is_file():
        return NewsProvidersStore()
    try:
        raw = path.read_text(encoding="utf-8")
        if not raw.strip():
            return NewsProvidersStore()
        parsed = json.loads(raw)
        if not isinstance(parsed, dict):
            return NewsProvidersStore()

        vault = get_secret_vault(settings)
        raw_providers = parsed.get("providers")
        resolved_keys: dict[str, str | None] = {}
        migrated_any = False
        if isinstance(raw_providers, dict):
            sanitized_providers: dict[str, dict[str, object]] = {}
            for pid, entry_raw in raw_providers.items():
                if not isinstance(entry_raw, dict):
                    continue
                entry_copy = dict(entry_raw)
                raw_k = entry_copy.get("api_key")
                plain_k, migrated = vault.load_and_migrate_secret(
                    _vault_key_for_news_provider(str(pid)), raw_k
                )
                if migrated:
                    migrated_any = True
                resolved_keys[str(pid)] = plain_k
                if is_vault_ref(raw_k) or isinstance(raw_k, dict):
                    entry_copy["api_key"] = None
                sanitized_providers[str(pid)] = entry_copy
            parsed["providers"] = sanitized_providers

        store = NewsProvidersStore.model_validate(parsed)
        # Filter out any non-authoritative keys defensively
        clean_providers: dict[str, NewsProviderStoredEntry] = {}
        for pid, entry in store.providers.items():
            if pid not in AUTHORITATIVE_PROVIDER_IDS:
                continue
            plain_key = resolved_keys.get(pid, entry.api_key)
            if plain_key and plain_key.strip():
                register_sensitive_secret(plain_key.strip())
            clean_providers[pid] = entry.model_copy(update={"api_key": plain_key})

        loaded = NewsProvidersStore(
            providers=clean_providers,
            retention_days=store.retention_days,
            updated_at=store.updated_at,
        )
        if migrated_any:
            _persist_store(loaded, settings=settings)
        return loaded
    except Exception as exc:
        logger.warning("Failed to load news providers config (%s); using defaults.", exc)
        return NewsProvidersStore()


def _persist_store(store: NewsProvidersStore, settings: Settings | None = None) -> None:
    target = get_news_providers_config_path(settings)
    vault = get_secret_vault(settings)
    disk_data = store.model_dump(mode="json")
    providers_map = disk_data.get("providers")
    if isinstance(providers_map, dict):
        for pid, entry_dict in providers_map.items():
            if isinstance(entry_dict, dict):
                raw_val = store.providers[pid].api_key if pid in store.providers else None
                entry_dict["api_key"] = vault.store_secret_or_ref(
                    _vault_key_for_news_provider(pid), raw_val
                )
    atomic_write_json_file(
        target,
        json.dumps(disk_data, indent=2, ensure_ascii=False),
        prefix=".news_providers_",
    )


def resolve_provider_api_key(
    provider_id: str,
    settings: Settings | None = None,
) -> tuple[str | None, str]:
    """
    Resolve effective plaintext API key internally (local store > `.env` env var).

    Returns `(plaintext_key, key_source)` where `key_source` is one of
    `"local_store"`, `"env"`, or `"none"`. Callers must NEVER log or expose
    `plaintext_key`.
    """
    clean_id = assert_authoritative_provider(provider_id)
    spec = AUTHORITATIVE_PROVIDER_SPECS[clean_id]
    if not spec.requires_api_key:
        return None, "none"

    store = load_news_providers_store(settings)
    entry = store.providers.get(clean_id)
    if entry and entry.api_key and entry.api_key.strip():
        resolved = entry.api_key.strip()
        register_sensitive_secret(resolved)
        return resolved, "local_store"

    if spec.env_var:
        env_val = os.getenv(spec.env_var, "").strip()
        if env_val:
            register_sensitive_secret(env_val)
            return env_val, "env"
    return None, "none"


def build_provider_public_view(
    provider_id: str,
    settings: Settings | None = None,
    *,
    store: NewsProvidersStore | None = None,
) -> NewsProviderPublicView:
    """Construct strict redacted `NewsProviderPublicView` for API/UI consumption."""
    clean_id = assert_authoritative_provider(provider_id)
    spec = AUTHORITATIVE_PROVIDER_SPECS[clean_id]
    active_store = store if store is not None else load_news_providers_store(settings)
    entry = active_store.providers.get(clean_id)

    raw_key: str | None = None
    key_source = "none"
    if spec.requires_api_key:
        if entry and entry.api_key and entry.api_key.strip():
            raw_key = entry.api_key.strip()
            key_source = "local_store"
        elif spec.env_var:
            env_val = os.getenv(spec.env_var, "").strip()
            if env_val:
                raw_key = env_val
                key_source = "env"

    has_key = bool(raw_key)
    if entry is not None:
        enabled = bool(entry.enabled)
        subfeeds = list(entry.enabled_subfeeds)
    else:
        enabled = True if (not spec.requires_api_key or has_key) else _default_provider_enabled(
            clean_id
        )
        subfeeds = []

    return NewsProviderPublicView(
        provider_id=clean_id,
        display_name=spec.display_name,
        enabled=enabled,
        requires_api_key=spec.requires_api_key,
        has_api_key=has_key,
        masked_key=mask_secret(raw_key) if has_key else None,
        key_source=key_source,
        supported_categories=spec.supported_categories,
        source_tiers=spec.source_tiers,
        description=spec.description,
        enabled_subfeeds=subfeeds,
    )


def list_news_provider_views(settings: Settings | None = None) -> list[NewsProviderPublicView]:
    """List redacted status metadata for all registered authoritative news providers."""
    store = load_news_providers_store(settings)
    return [
        build_provider_public_view(pid, settings=settings, store=store)
        for pid in AUTHORITATIVE_PROVIDER_SPECS
    ]


def update_news_provider_config(
    provider_id: str,
    *,
    enabled: bool | None = None,
    api_key: str | None = None,
    clear_api_key: bool = False,
    enabled_subfeeds: list[str] | None = None,
    settings: Settings | None = None,
) -> NewsProviderPublicView:
    """
    Update local provider enablement and/or API key on disk cleanly.

    Setting a new non-empty `api_key` defaults `enabled=True` if `enabled` was
    not explicitly provided. Setting `clear_api_key=True` wipes any saved key.
    """
    clean_id = assert_authoritative_provider(provider_id)
    spec = AUTHORITATIVE_PROVIDER_SPECS[clean_id]

    if api_key is not None and clear_api_key:
        raise InvalidRequestError("Cannot simultaneously set api_key and clear_api_key=true.")

    store = load_news_providers_store(settings)
    prev = store.providers.get(clean_id)
    prev_enabled = prev.enabled if prev is not None else _default_provider_enabled(clean_id)
    prev_key = prev.api_key if prev is not None else None
    prev_subfeeds = list(prev.enabled_subfeeds) if prev is not None else []

    next_key = prev_key
    if clear_api_key:
        unregister_sensitive_secret(prev_key)
        next_key = None
    elif api_key is not None:
        stripped = api_key.strip()
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
            raise InvalidRequestError("API key contains forbidden control characters.")
        if stripped and not stripped.startswith("***"):
            if not spec.requires_api_key:
                raise InvalidRequestError(f"Provider '{clean_id}' does not accept an API key.")
            unregister_sensitive_secret(prev_key)
            register_sensitive_secret(stripped)
            next_key = stripped
        elif stripped == "":
            unregister_sensitive_secret(prev_key)
            next_key = None

    if enabled is not None:
        next_enabled = bool(enabled)
    elif api_key is not None and next_key:
        next_enabled = True
    else:
        next_enabled = prev_enabled

    next_subfeeds = (
        [str(item).strip() for item in enabled_subfeeds if str(item).strip()]
        if enabled_subfeeds is not None
        else prev_subfeeds
    )

    updated_providers = dict(store.providers)
    updated_providers[clean_id] = NewsProviderStoredEntry(
        enabled=next_enabled,
        api_key=next_key,
        enabled_subfeeds=next_subfeeds,
    )
    new_store = NewsProvidersStore(
        providers=updated_providers,
        retention_days=store.retention_days,
        updated_at=datetime.now(UTC).isoformat(),
    )
    _persist_store(new_store, settings=settings)
    return build_provider_public_view(clean_id, settings=settings, store=new_store)


def resolve_news_retention_days(settings: Settings | None = None) -> int:
    """Return configured retention window (`data/config/news_providers.json` > Settings)."""
    cfg = settings or get_settings()
    store = load_news_providers_store(cfg)
    if store.retention_days is not None:
        return max(1, min(3650, int(store.retention_days)))
    return int(cfg.news_retention_days)


def update_news_retention_days(
    retention_days: int,
    settings: Settings | None = None,
) -> int:
    """Persist user-configured local news retention days cleanly."""
    clean_days = max(1, min(3650, int(retention_days)))
    store = load_news_providers_store(settings)
    new_store = NewsProvidersStore(
        providers=dict(store.providers),
        retention_days=clean_days,
        updated_at=datetime.now(UTC).isoformat(),
    )
    _persist_store(new_store, settings=settings)
    return clean_days
