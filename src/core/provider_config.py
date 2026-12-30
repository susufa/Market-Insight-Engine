"""
core/provider_config.py
~~~~~~~~~~~~~~~~~~~~~~~
Secure persistence, masking, atomic writes, owner-only ACL enforcement,
and SSRF validation for external data source credentials & network settings.
"""

from __future__ import annotations

import json
import logging
import socket as socket
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from config.settings import Settings, get_settings
from core.exceptions import InvalidRequestError
from core.market_profile import (
    DEFAULT_MARKET_ROUTING as _CANONICAL_MARKET_ROUTING,
)
from core.market_profile import (
    KNOWN_PROVIDER_IDS,
    SUPPORTED_ROUTING_MARKETS,
    is_provider_compatible_with_market,
)
from core.provider_url_guard import (
    _RFC7230_HEADER_NAME_RE,
    _proxy_has_masked_placeholder,
    is_disallowed_ip,
    mask_proxy_url,
    mask_token,
    validate_ca_bundle_path,
    validate_external_api_url,
    validate_proxy_url,
)
from core.secret_vault import atomic_write_json_file, get_secret_vault, is_vault_ref
from core.security import register_sensitive_secret, unregister_sensitive_secret

logger = logging.getLogger("core.provider_config")

# --------------------------------------------------------------------------- #
# Internal Stored Models & Public Masked Views
# --------------------------------------------------------------------------- #


class AkshareConfig(BaseModel):
    enabled: bool = True


class BaostockConfig(BaseModel):
    enabled: bool = True


class YahooConfig(BaseModel):
    enabled: bool = True
    proxy_url: str | None = None


class AcquisitionGovernanceConfig(BaseModel):
    provider_priority: list[str] = Field(
        default_factory=lambda: ["baostock", "akshare", "yahoo", "stooq", "tushare", "custom"]
    )
    history_provider_priority: list[str] = Field(
        default_factory=lambda: ["baostock", "akshare", "yahoo", "stooq", "tushare", "custom"]
    )
    market_routing: dict[str, list[str]] = Field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_MARKET_ROUTING.items()}
    )
    fetch_concurrency: int = Field(default=4, ge=1, le=32)
    provider_qps: float = Field(default=2.0, gt=0.1, le=50.0)
    min_request_interval_seconds: float = Field(default=0.25, ge=0.0, le=30.0)
    max_retries: int = Field(default=3, ge=0, le=10)
    request_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    batch_write_limit: int = Field(default=500, ge=1, le=10000)
    max_backfill_years: int = Field(default=20, ge=1, le=50)


class TushareStoredConfig(BaseModel):
    enabled: bool = False
    token: str | None = None


class CustomStoredConfig(BaseModel):
    enabled: bool = False
    base_url: str | None = None
    token: str | None = None
    url_template: str | None = None
    response_format: str = "json"
    data_path: str = ""
    field_map: dict[str, str] = Field(default_factory=dict)
    custom_headers: dict[str, str] = Field(default_factory=dict)


DEFAULT_MARKET_ROUTING: dict[str, list[str]] = {
    k: list(v) for k, v in _CANONICAL_MARKET_ROUTING.items()
}


class NetworkConfig(BaseModel):
    http_proxy: str | None = None
    https_proxy: str | None = None
    ca_bundle_path: str | None = None


class ProviderSecretsStore(BaseModel):
    akshare: AkshareConfig = Field(default_factory=AkshareConfig)
    baostock: BaostockConfig = Field(default_factory=BaostockConfig)
    yahoo: YahooConfig = Field(default_factory=YahooConfig)
    tushare: TushareStoredConfig = Field(default_factory=TushareStoredConfig)
    custom: CustomStoredConfig = Field(default_factory=CustomStoredConfig)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    governance: AcquisitionGovernanceConfig = Field(default_factory=AcquisitionGovernanceConfig)
    updated_at: str | None = None


class SecretProviderPublicView(BaseModel):
    enabled: bool
    token_configured: bool
    token_masked: str | None = None


class CustomProviderPublicView(SecretProviderPublicView):
    base_url: str | None = None
    url_template: str | None = None
    response_format: str = "json"
    data_path: str = ""
    field_map: dict[str, str] = Field(default_factory=dict)
    custom_header_keys: list[str] = Field(default_factory=list)
    custom_headers_masked: dict[str, str] = Field(default_factory=dict)


class YahooPublicView(BaseModel):
    enabled: bool = True
    proxy_url: str | None = None
    proxy_credentials_configured: bool = False


class NetworkPublicView(BaseModel):
    http_proxy: str | None = None
    https_proxy: str | None = None
    ca_bundle_path: str | None = None
    http_proxy_credentials_configured: bool = False
    https_proxy_credentials_configured: bool = False


class ProviderConfigPublicView(BaseModel):
    akshare: AkshareConfig
    baostock: BaostockConfig = Field(default_factory=BaostockConfig)
    yahoo: YahooPublicView = Field(default_factory=YahooPublicView)
    tushare: SecretProviderPublicView
    custom: CustomProviderPublicView
    network: NetworkPublicView
    governance: AcquisitionGovernanceConfig = Field(default_factory=AcquisitionGovernanceConfig)
    updated_at: str | None = None


# --------------------------------------------------------------------------- #
# Partial Update Payloads (None preserves stored value; "" clears it)
# --------------------------------------------------------------------------- #


class AkshareConfigUpdate(BaseModel):
    enabled: bool | None = None


class BaostockConfigUpdate(BaseModel):
    enabled: bool | None = None


class YahooConfigUpdate(BaseModel):
    enabled: bool | None = None
    proxy_url: str | None = None


class AcquisitionGovernanceUpdate(BaseModel):
    provider_priority: list[str] | None = None
    history_provider_priority: list[str] | None = None
    market_routing: dict[str, list[str]] | None = None
    fetch_concurrency: int | None = Field(default=None, ge=1, le=32)
    provider_qps: float | None = Field(default=None, gt=0.1, le=50.0)
    min_request_interval_seconds: float | None = Field(default=None, ge=0.0, le=30.0)
    max_retries: int | None = Field(default=None, ge=0, le=10)
    request_timeout_seconds: float | None = Field(default=None, ge=1.0, le=120.0)
    batch_write_limit: int | None = Field(default=None, ge=1, le=10000)
    max_backfill_years: int | None = Field(default=None, ge=1, le=50)


class TushareConfigUpdate(BaseModel):
    enabled: bool | None = None
    token: str | None = None


class CustomConfigUpdate(BaseModel):
    enabled: bool | None = None
    base_url: str | None = None
    token: str | None = None
    url_template: str | None = None
    response_format: str | None = None
    data_path: str | None = None
    field_map: dict[str, str] | None = None
    custom_headers: dict[str, str] | None = None


class NetworkConfigUpdate(BaseModel):
    http_proxy: str | None = None
    https_proxy: str | None = None
    ca_bundle_path: str | None = None


class ProviderConfigUpdateRequest(BaseModel):
    akshare: AkshareConfigUpdate | None = None
    baostock: BaostockConfigUpdate | None = None
    yahoo: YahooConfigUpdate | None = None
    tushare: TushareConfigUpdate | None = None
    custom: CustomConfigUpdate | None = None
    network: NetworkConfigUpdate | None = None
    governance: AcquisitionGovernanceUpdate | None = None


# --------------------------------------------------------------------------- #
# Persistence & Masking API
# --------------------------------------------------------------------------- #


def get_provider_secrets_path(settings: Settings | None = None) -> Path:
    cfg = settings or get_settings()
    return (cfg.cache_root / "runtime" / "provider_secrets.json").resolve()


def _default_governance_from_settings(
    settings: Settings | None = None,
) -> AcquisitionGovernanceConfig:
    cfg = settings or get_settings()
    return AcquisitionGovernanceConfig(
        provider_priority=list(cfg.acq_provider_priority),
        history_provider_priority=list(cfg.acq_history_provider_priority),
        fetch_concurrency=cfg.acq_fetch_concurrency,
        provider_qps=cfg.acq_provider_qps,
        min_request_interval_seconds=cfg.acq_min_request_interval_seconds,
        max_retries=cfg.acq_max_retries,
        request_timeout_seconds=cfg.acq_request_timeout_seconds,
        batch_write_limit=cfg.acq_batch_write_limit,
        max_backfill_years=cfg.acq_max_backfill_years,
    )


def _write_provider_secrets_disk(
    target_path: Path,
    payload_dict: dict[str, Any],
) -> None:
    atomic_write_json_file(
        target_path,
        json.dumps(payload_dict, indent=2, ensure_ascii=False),
        prefix=".provider_secrets_",
    )


def _encrypt_store_for_disk(
    store: ProviderSecretsStore,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Persist sensitive credential fields into `SecretVault` and store `$vault_ref` pointers."""
    vault = get_secret_vault(settings)
    data = store.model_dump(mode="json")

    ts_tok = store.tushare.token
    if ts_tok:
        data["tushare"]["token"] = vault.set_secret("provider.tushare.token", ts_tok)
    else:
        vault.delete_secret("provider.tushare.token")
        data["tushare"]["token"] = None

    cu_tok = store.custom.token
    if cu_tok:
        data["custom"]["token"] = vault.set_secret("provider.custom.token", cu_tok)
    else:
        vault.delete_secret("provider.custom.token")
        data["custom"]["token"] = None

    hdr_refs: dict[str, Any] = {}
    new_hdr_keys: set[str] = set()
    for hk, hv in (store.custom.custom_headers or {}).items():
        if hk and hv:
            vkey = f"provider.custom.header.{hk}"
            hdr_refs[hk] = vault.set_secret(vkey, hv)
            new_hdr_keys.add(vkey)
            register_sensitive_secret(hv)
    # Remove orphaned custom header entries left behind in SecretVault
    for existing_vk in vault.list_keys():
        if existing_vk.startswith("provider.custom.header.") and existing_vk not in new_hdr_keys:
            vault.delete_secret(existing_vk)
    data["custom"]["custom_headers"] = hdr_refs

    for section, key in (
        ("yahoo", "proxy_url"),
        ("network", "http_proxy"),
        ("network", "https_proxy"),
    ):
        vkey = f"provider.{section}.{key}"
        raw_p = data.get(section, {}).get(key)
        if isinstance(raw_p, str) and "@" in raw_p:
            data[section][key] = vault.set_secret(vkey, raw_p)
            register_sensitive_secret(raw_p)
        else:
            vault.delete_secret(vkey)
    return data


_PROVIDER_SECRETS_CACHE_LOCK = threading.RLock()
_PROVIDER_SECRETS_CACHE: dict[
    str, tuple[tuple[int, int] | None, tuple[int, int] | None, ProviderSecretsStore]
] = {}


def _stat_sig(path: Path) -> tuple[int, int] | None:
    try:
        st = path.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def invalidate_provider_secrets_cache(path: Path | None = None) -> None:
    """Clear cached `ProviderSecretsStore` entries globally or for a single path."""
    with _PROVIDER_SECRETS_CACHE_LOCK:
        if path is None:
            _PROVIDER_SECRETS_CACHE.clear()
        else:
            _PROVIDER_SECRETS_CACHE.pop(str(path.resolve()), None)


def load_provider_secrets(settings: Settings | None = None) -> ProviderSecretsStore:
    """
    Load persisted provider configuration from `.cache/runtime/provider_secrets.json`,
    dereferencing `SecretVault` entries and automatically migrating legacy plaintext
    secrets into the vault on first load (`v0.9.10`). Uses an mtime/size-keyed cache.
    """
    path = get_provider_secrets_path(settings)
    cache_key = str(path)
    if not path.exists():
        invalidate_provider_secrets_cache(path)
        return ProviderSecretsStore(governance=_default_governance_from_settings(settings))

    vault = get_secret_vault(settings)
    file_sig = _stat_sig(path)
    vault_sig = _stat_sig(vault.vault_path)
    with _PROVIDER_SECRETS_CACHE_LOCK:
        cached = _PROVIDER_SECRETS_CACHE.get(cache_key)
        if cached is not None and cached[0] == file_sig and cached[1] == vault_sig:
            return cached[2]

    try:
        raw_text = path.read_text(encoding="utf-8")
        if not raw_text.strip():
            return ProviderSecretsStore(governance=_default_governance_from_settings(settings))
        raw_obj = json.loads(raw_text)
        if not isinstance(raw_obj, dict):
            return ProviderSecretsStore(governance=_default_governance_from_settings(settings))

        needs_migration = False

        # Resolve tushare token
        ts_sec = raw_obj.setdefault("tushare", {})
        ts_val = ts_sec.get("token")
        if is_vault_ref(ts_val):
            ts_sec["token"] = vault.resolve_value(ts_val)
        elif isinstance(ts_val, str) and ts_val.strip():
            needs_migration = True

        # Resolve custom token & headers
        cu_sec = raw_obj.setdefault("custom", {})
        cu_val = cu_sec.get("token")
        if is_vault_ref(cu_val):
            cu_sec["token"] = vault.resolve_value(cu_val)
        elif isinstance(cu_val, str) and cu_val.strip():
            needs_migration = True

        raw_hdrs = cu_sec.get("custom_headers")
        if isinstance(raw_hdrs, dict):
            resolved_hdrs: dict[str, str] = {}
            for hk, hv in raw_hdrs.items():
                if is_vault_ref(hv):
                    dec = vault.resolve_value(hv)
                    if dec:
                        resolved_hdrs[str(hk)] = dec
                elif isinstance(hv, str) and hv.strip():
                    resolved_hdrs[str(hk)] = hv
                    needs_migration = True
            cu_sec["custom_headers"] = resolved_hdrs

        # Resolve proxy URLs containing embedded credentials
        for section, key in (
            ("yahoo", "proxy_url"),
            ("network", "http_proxy"),
            ("network", "https_proxy"),
        ):
            sec_d = raw_obj.get(section)
            if isinstance(sec_d, dict):
                pv = sec_d.get(key)
                if is_vault_ref(pv):
                    sec_d[key] = vault.resolve_value(pv)
                elif isinstance(pv, str) and "@" in pv:
                    needs_migration = True

        store = ProviderSecretsStore.model_validate(raw_obj)
        _register_store_secrets(store)
        if needs_migration:
            try:
                enc_payload = _encrypt_store_for_disk(store, settings)
                _write_provider_secrets_disk(path, enc_payload)
                vault.mark_migrated()
                logger.info("Migrated legacy plaintext provider secrets into SecretVault.")
                file_sig = _stat_sig(path)
                vault_sig = _stat_sig(vault.vault_path)
            except Exception as mig_err:
                logger.warning("SecretVault auto-migration deferred: %s", mig_err)
        else:
            file_sig = _stat_sig(path)
            vault_sig = _stat_sig(vault.vault_path)
        with _PROVIDER_SECRETS_CACHE_LOCK:
            _PROVIDER_SECRETS_CACHE[cache_key] = (file_sig, vault_sig, store)
        return store
    except Exception as exc:
        logger.warning("Failed to read provider secrets file (%s); using defaults.", exc)
        return ProviderSecretsStore(governance=_default_governance_from_settings(settings))


def _register_store_secrets(store: ProviderSecretsStore) -> None:
    if store.tushare.token:
        register_sensitive_secret(store.tushare.token)
    if store.custom.token:
        register_sensitive_secret(store.custom.token)
    for hv in (store.custom.custom_headers or {}).values():
        if hv:
            register_sensitive_secret(hv)
    for p_url in (store.yahoo.proxy_url, store.network.http_proxy, store.network.https_proxy):
        if p_url and "@" in p_url:
            try:
                parsed = urlsplit(p_url)
                if parsed.password:
                    register_sensitive_secret(parsed.password)
                register_sensitive_secret(p_url)
            except ValueError:
                register_sensitive_secret(p_url)


def to_public_view(store: ProviderSecretsStore) -> ProviderConfigPublicView:
    """Convert stored secrets into an API-safe masked representation."""
    yp_masked, yp_has_cred = mask_proxy_url(store.yahoo.proxy_url)
    hp_masked, hp_has_cred = mask_proxy_url(store.network.http_proxy)
    hps_masked, hps_has_cred = mask_proxy_url(store.network.https_proxy)
    return ProviderConfigPublicView(
        akshare=store.akshare,
        baostock=store.baostock,
        yahoo=YahooPublicView(
            enabled=store.yahoo.enabled,
            proxy_url=yp_masked,
            proxy_credentials_configured=yp_has_cred,
        ),
        tushare=SecretProviderPublicView(
            enabled=store.tushare.enabled,
            token_configured=bool(store.tushare.token),
            token_masked=mask_token(store.tushare.token),
        ),
        custom=CustomProviderPublicView(
            enabled=store.custom.enabled,
            base_url=store.custom.base_url,
            token_configured=bool(store.custom.token),
            token_masked=mask_token(store.custom.token),
            url_template=store.custom.url_template,
            response_format=store.custom.response_format or "json",
            data_path=store.custom.data_path or "",
            field_map=dict(store.custom.field_map or {}),
            custom_header_keys=sorted((store.custom.custom_headers or {}).keys()),
            custom_headers_masked={
                k: (mask_token(v) or "****")
                for k, v in (store.custom.custom_headers or {}).items()
            },
        ),
        network=NetworkPublicView(
            http_proxy=hp_masked,
            https_proxy=hps_masked,
            ca_bundle_path=store.network.ca_bundle_path,
            http_proxy_credentials_configured=hp_has_cred,
            https_proxy_credentials_configured=hps_has_cred,
        ),
        governance=store.governance,
        updated_at=store.updated_at,
    )


def get_public_provider_config(settings: Settings | None = None) -> ProviderConfigPublicView:
    """Return current masked provider configuration view."""
    return to_public_view(load_provider_secrets(settings))


def _resolve_updated_secret(current: str | None, incoming: str | None) -> str | None:
    if incoming is None:
        return current
    cleaned = incoming.strip()
    if not cleaned:
        return None
    return cleaned


def save_provider_config(
    update: ProviderConfigUpdateRequest,
    settings: Settings | None = None,
) -> ProviderConfigPublicView:
    """
    Validate, merge, and atomically persist provider config under `0600` owner ACL.
    """
    current = load_provider_secrets(settings)

    akshare_enabled = (
        update.akshare.enabled
        if update.akshare is not None and update.akshare.enabled is not None
        else current.akshare.enabled
    )
    bs_enabled = (
        update.baostock.enabled
        if update.baostock is not None and update.baostock.enabled is not None
        else current.baostock.enabled
    )
    yf_enabled = (
        update.yahoo.enabled
        if update.yahoo is not None and update.yahoo.enabled is not None
        else current.yahoo.enabled
    )
    yf_proxy = current.yahoo.proxy_url
    if update.yahoo is not None and update.yahoo.proxy_url is not None:
        stripped_yp = update.yahoo.proxy_url.strip()
        if not stripped_yp:
            yf_proxy = None
        elif _proxy_has_masked_placeholder(stripped_yp):
            yf_proxy = current.yahoo.proxy_url
        else:
            yf_proxy = validate_proxy_url(stripped_yp, field_name="yahoo_proxy")

    gov = current.governance
    if update.governance is not None:
        gov_patch = update.governance.model_dump(exclude_none=True)
        if "market_routing" in gov_patch:
            raw_routing = gov_patch["market_routing"]
            if not isinstance(raw_routing, dict):
                raise InvalidRequestError("governance.market_routing must be an object.")
            validated_routing: dict[str, list[str]] = {}
            for mkt_k, provs in raw_routing.items():
                mkt = str(mkt_k).strip().upper()
                if mkt not in SUPPORTED_ROUTING_MARKETS:
                    raise InvalidRequestError(f"Unsupported market_routing region '{mkt}'.")
                if not isinstance(provs, list):
                    raise InvalidRequestError(f"market_routing['{mkt}'] must be a list.")
                clean_list: list[str] = []
                for raw_pid in provs:
                    pid = str(raw_pid or "").strip().lower()
                    if pid not in KNOWN_PROVIDER_IDS:
                        raise InvalidRequestError(
                            f"Unknown provider '{pid}' in market_routing['{mkt}']."
                        )
                    if not is_provider_compatible_with_market(mkt, pid):
                        raise InvalidRequestError(
                            f"Provider '{pid}' is incompatible with market '{mkt}'."
                        )
                    if pid not in clean_list:
                        clean_list.append(pid)
                validated_routing[mkt] = clean_list
            gov_patch["market_routing"] = {**gov.market_routing, **validated_routing}
        gov = gov.model_copy(update=gov_patch)

    ts_enabled = (
        update.tushare.enabled
        if update.tushare is not None and update.tushare.enabled is not None
        else current.tushare.enabled
    )
    ts_token = _resolve_updated_secret(
        current.tushare.token,
        update.tushare.token if update.tushare is not None else None,
    )

    cu_enabled = (
        update.custom.enabled
        if update.custom is not None and update.custom.enabled is not None
        else current.custom.enabled
    )
    cu_token = _resolve_updated_secret(
        current.custom.token,
        update.custom.token if update.custom is not None else None,
    )

    cu_base_url = current.custom.base_url
    if update.custom is not None and update.custom.base_url is not None:
        stripped_url = update.custom.base_url.strip()
        cu_base_url = validate_external_api_url(stripped_url) if stripped_url else None

    cu_url_template = current.custom.url_template
    if update.custom is not None and update.custom.url_template is not None:
        stripped_tpl = update.custom.url_template.strip()
        if stripped_tpl:
            sample_url = (
                stripped_tpl.replace("{symbol}", "AAPL.US")
                .replace("{start_date}", "2025-01-01")
                .replace("{end_date}", "2025-01-31")
            )
            validate_external_api_url(sample_url)
            cu_url_template = stripped_tpl
        else:
            cu_url_template = None

    cu_fmt = current.custom.response_format or "json"
    if update.custom is not None and update.custom.response_format is not None:
        cand_fmt = update.custom.response_format.strip().lower()
        if cand_fmt not in ("json", "csv"):
            raise InvalidRequestError("custom.response_format must be 'json' or 'csv'.")
        cu_fmt = cand_fmt

    cu_data_path = current.custom.data_path or ""
    if update.custom is not None and update.custom.data_path is not None:
        cu_data_path = update.custom.data_path.strip()[:120]

    cu_field_map = dict(current.custom.field_map or {})
    if update.custom is not None and update.custom.field_map is not None:
        cu_field_map = {
            str(k).strip()[:32]: str(v).strip()[:64]
            for k, v in update.custom.field_map.items()
            if str(k).strip() and str(v).strip()
        }

    cu_headers = dict(current.custom.custom_headers or {})
    if update.custom is not None and update.custom.custom_headers is not None:
        merged_headers = dict(cu_headers)
        for k, v in update.custom.custom_headers.items():
            hk = str(k).strip()
            hv = str(v).strip()
            if not hk:
                continue
            if not _RFC7230_HEADER_NAME_RE.fullmatch(hk):
                raise InvalidRequestError(f"Invalid RFC 7230 custom header name '{hk[:32]}'.")
            if not hv:
                removed = merged_headers.pop(hk, None)
                if removed:
                    unregister_sensitive_secret(removed)
                continue
            if "\r" in hv or "\n" in hv or any(ord(ch) < 32 or ord(ch) == 127 for ch in hv):
                raise InvalidRequestError("Invalid characters in custom header value.")
            if hv.startswith("****"):
                continue
            old_val = merged_headers.get(hk)
            if old_val and old_val != hv:
                unregister_sensitive_secret(old_val)
            merged_headers[hk] = hv[:512]
        cu_headers = merged_headers

    net_http = current.network.http_proxy
    if update.network is not None and update.network.http_proxy is not None:
        stripped_hp = update.network.http_proxy.strip()
        if not stripped_hp:
            net_http = None
        elif _proxy_has_masked_placeholder(stripped_hp):
            net_http = current.network.http_proxy
        else:
            net_http = validate_proxy_url(stripped_hp, field_name="http_proxy")

    net_https = current.network.https_proxy
    if update.network is not None and update.network.https_proxy is not None:
        stripped_hps = update.network.https_proxy.strip()
        if not stripped_hps:
            net_https = None
        elif _proxy_has_masked_placeholder(stripped_hps):
            net_https = current.network.https_proxy
        else:
            net_https = validate_proxy_url(stripped_hps, field_name="https_proxy")

    net_ca = current.network.ca_bundle_path
    if update.network is not None and update.network.ca_bundle_path is not None:
        stripped_ca = update.network.ca_bundle_path.strip()
        net_ca = validate_ca_bundle_path(stripped_ca) if stripped_ca else None

    updated = ProviderSecretsStore(
        akshare=AkshareConfig(enabled=akshare_enabled),
        baostock=BaostockConfig(enabled=bs_enabled),
        yahoo=YahooConfig(enabled=yf_enabled, proxy_url=yf_proxy),
        tushare=TushareStoredConfig(enabled=ts_enabled, token=ts_token),
        custom=CustomStoredConfig(
            enabled=cu_enabled,
            base_url=cu_base_url,
            token=cu_token,
            url_template=cu_url_template,
            response_format=cu_fmt,
            data_path=cu_data_path,
            field_map=cu_field_map,
            custom_headers=cu_headers,
        ),
        network=NetworkConfig(http_proxy=net_http, https_proxy=net_https, ca_bundle_path=net_ca),
        governance=gov,
        updated_at=datetime.now(UTC).isoformat(),
    )

    target_path = get_provider_secrets_path(settings)
    enc_payload = _encrypt_store_for_disk(updated, settings)
    _register_store_secrets(updated)
    _write_provider_secrets_disk(target_path, enc_payload)
    invalidate_provider_secrets_cache(target_path)

    return to_public_view(updated)


def summarize_configured_providers(settings: Settings | None = None) -> dict[str, dict[str, Any]]:
    """Return non-secret capability summary for system overview diagnostics."""
    pub = get_public_provider_config(settings)
    return {
        "akshare": {"enabled": pub.akshare.enabled, "configured": True},
        "baostock": {"enabled": pub.baostock.enabled, "configured": True},
        "yahoo": {"enabled": pub.yahoo.enabled, "configured": True},
        "tushare": {"enabled": pub.tushare.enabled, "configured": pub.tushare.token_configured},
        "custom": {
            "enabled": pub.custom.enabled,
            "configured": bool(pub.custom.base_url or pub.custom.url_template),
        },
    }

__all__ = [
    "is_disallowed_ip",
    "mask_proxy_url",
    "mask_token",
    "validate_ca_bundle_path",
    "validate_external_api_url",
    "validate_proxy_url",
]
