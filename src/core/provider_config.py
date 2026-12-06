"""
core/provider_config.py
~~~~~~~~~~~~~~~~~~~~~~~
Secure persistence, masking, atomic writes, owner-only ACL enforcement,
and SSRF validation for external data source credentials & network settings.
"""

from __future__ import annotations

import contextlib
import ipaddress
import logging
import os
import socket
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from pydantic import BaseModel, Field

from config.settings import Settings, get_settings
from core.exceptions import InvalidRequestError
from core.security import restrict_local_owner_acl

logger = logging.getLogger("core.provider_config")

_ALLOWED_CA_SUFFIXES = frozenset({".pem", ".crt", ".cer"})


def mask_token(token: str | None) -> str | None:
    """Return a masked token preview without ever exposing the raw secret."""
    if not token:
        return None
    if len(token) >= 8:
        return f"****{token[-4:]}"
    return "****"


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Reject loopback, RFC1918/ULA private, link-local, multicast, reserved, or unspecified IPs."""
    return (
        ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def validate_external_api_url(raw_url: str) -> str:
    """
    Validate custom external provider base URL with strict SSRF containment.

    Requires `https://`, forbids embedded userinfo credentials, and rejects
    both literal and DNS-resolved loopback/private/link-local/reserved IPs.
    """
    if not isinstance(raw_url, str):
        raise InvalidRequestError("External API URL must be a string.")
    cleaned = raw_url.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise InvalidRequestError("Invalid or empty external API URL.")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        raise InvalidRequestError("Only HTTPS URLs are permitted for external data providers.")
    if parsed.username is not None or parsed.password is not None:
        raise InvalidRequestError("Embedded URL credentials are forbidden.")

    hostname = parsed.hostname
    if not hostname:
        raise InvalidRequestError("External API URL must include a valid hostname.")

    port = parsed.port or 443

    # 1. Literal IP check (fast fail before DNS lookup)
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if _is_disallowed_ip(literal_ip):
            raise InvalidRequestError(
                "External API URL cannot target loopback, private, or link-local IP addresses."
            )
        return cleaned

    # 2. DNS resolution check against all returned IPv4/IPv6 addresses
    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise InvalidRequestError(
            f"Unable to resolve external API hostname '{hostname}'."
        ) from exc

    if not addr_info:
        raise InvalidRequestError(f"Hostname '{hostname}' resolved to no addresses.")

    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        ip_raw = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(ip_raw)
        except ValueError as exc:
            raise InvalidRequestError("Resolved external API address is invalid.") from exc
        if _is_disallowed_ip(resolved_ip):
            raise InvalidRequestError(
                "Resolved external API address targets a restricted or private network."
            )

    return cleaned


def validate_proxy_url(raw_proxy: str, *, field_name: str = "proxy") -> str:
    """Validate optional HTTP/HTTPS proxy URL syntax cleanly."""
    cleaned = raw_proxy.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise InvalidRequestError(f"Invalid {field_name} URL.")
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
        raise InvalidRequestError(f"{field_name} must be a valid http:// or https:// URL.")
    return cleaned


def validate_ca_bundle_path(raw_path: str) -> str:
    """Validate optional custom CA certificate file path safely."""
    cleaned = raw_path.strip()
    if not cleaned or "\x00" in cleaned or ".." in cleaned:
        raise InvalidRequestError("Unsafe CA bundle path.")
    candidate = Path(cleaned).expanduser()
    if candidate.is_symlink():
        raise InvalidRequestError("Symlink CA bundle paths are forbidden.")
    resolved = candidate.resolve()
    if not resolved.exists() or not resolved.is_file():
        raise InvalidRequestError("Configured CA bundle file does not exist.")
    if resolved.suffix.lower() not in _ALLOWED_CA_SUFFIXES:
        raise InvalidRequestError("CA bundle file must have extension .pem, .crt, or .cer.")
    return str(resolved)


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
        default_factory=lambda: ["baostock", "akshare", "yahoo", "tushare", "custom"]
    )
    history_provider_priority: list[str] = Field(
        default_factory=lambda: ["baostock", "akshare", "yahoo", "tushare", "custom"]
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


class ProviderConfigPublicView(BaseModel):
    akshare: AkshareConfig
    baostock: BaostockConfig = Field(default_factory=BaostockConfig)
    yahoo: YahooConfig = Field(default_factory=YahooConfig)
    tushare: SecretProviderPublicView
    custom: CustomProviderPublicView
    network: NetworkConfig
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


def load_provider_secrets(settings: Settings | None = None) -> ProviderSecretsStore:
    """Load persisted provider configuration from `.cache/runtime/provider_secrets.json`."""
    path = get_provider_secrets_path(settings)
    if not path.exists():
        return ProviderSecretsStore(governance=_default_governance_from_settings(settings))
    try:
        raw_text = path.read_text(encoding="utf-8")
        if not raw_text.strip():
            return ProviderSecretsStore(governance=_default_governance_from_settings(settings))
        return ProviderSecretsStore.model_validate_json(raw_text)
    except Exception as exc:
        logger.warning("Failed to read provider secrets file (%s); using defaults.", exc)
        return ProviderSecretsStore(governance=_default_governance_from_settings(settings))


def to_public_view(store: ProviderSecretsStore) -> ProviderConfigPublicView:
    """Convert stored secrets into an API-safe masked representation."""
    return ProviderConfigPublicView(
        akshare=store.akshare,
        baostock=store.baostock,
        yahoo=store.yahoo,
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
        ),
        network=store.network,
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
        yf_proxy = (
            validate_proxy_url(stripped_yp, field_name="yahoo_proxy") if stripped_yp else None
        )

    gov = current.governance
    if update.governance is not None:
        gov_patch = update.governance.model_dump(exclude_none=True)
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

    net_http = current.network.http_proxy
    if update.network is not None and update.network.http_proxy is not None:
        stripped_hp = update.network.http_proxy.strip()
        net_http = (
            validate_proxy_url(stripped_hp, field_name="http_proxy") if stripped_hp else None
        )

    net_https = current.network.https_proxy
    if update.network is not None and update.network.https_proxy is not None:
        stripped_hps = update.network.https_proxy.strip()
        net_https = (
            validate_proxy_url(stripped_hps, field_name="https_proxy") if stripped_hps else None
        )

    net_ca = current.network.ca_bundle_path
    if update.network is not None and update.network.ca_bundle_path is not None:
        stripped_ca = update.network.ca_bundle_path.strip()
        net_ca = validate_ca_bundle_path(stripped_ca) if stripped_ca else None

    updated = ProviderSecretsStore(
        akshare=AkshareConfig(enabled=akshare_enabled),
        baostock=BaostockConfig(enabled=bs_enabled),
        yahoo=YahooConfig(enabled=yf_enabled, proxy_url=yf_proxy),
        tushare=TushareStoredConfig(enabled=ts_enabled, token=ts_token),
        custom=CustomStoredConfig(enabled=cu_enabled, base_url=cu_base_url, token=cu_token),
        network=NetworkConfig(http_proxy=net_http, https_proxy=net_https, ca_bundle_path=net_ca),
        governance=gov,
        updated_at=datetime.now(UTC).isoformat(),
    )

    target_path = get_provider_secrets_path(settings)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    restrict_local_owner_acl(target_path.parent, recursive=False)

    fd, raw_tmp = tempfile.mkstemp(
        prefix=".provider_secrets_",
        suffix=".tmp",
        dir=str(target_path.parent),
    )
    os.close(fd)
    tmp_path = Path(raw_tmp)

    try:
        payload = updated.model_dump_json(indent=2)
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, target_path)
        restrict_local_owner_acl(target_path, recursive=False)
    finally:
        if tmp_path.exists():
            with contextlib.suppress(OSError):
                tmp_path.unlink()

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
            "configured": bool(pub.custom.base_url),
        },
    }
