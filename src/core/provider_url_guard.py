"""Proxy/token masking, SSRF IP filtering, URL and CA bundle validators."""

from __future__ import annotations

import ipaddress
import re
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

from core.exceptions import InvalidRequestError

_ALLOWED_CA_SUFFIXES = frozenset({".pem", ".crt", ".cer"})
_RFC7230_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]{1,64}$")
_PROXY_CRED_MASK = "****:****"


def mask_proxy_url(proxy_url: str | None) -> tuple[str | None, bool]:
    """Strip embedded `user:pass` from proxy URLs, returning `(masked_url, has_credentials)`."""
    raw = str(proxy_url or "").strip()
    if not raw:
        return None, False
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return "****", True
    if parsed.username is None and parsed.password is None:
        return raw, False
    host = parsed.hostname or ""
    host_fmt = f"[{host}]" if ":" in host else host
    netloc = f"{_PROXY_CRED_MASK}@{host_fmt}"
    if parsed.port is not None:
        netloc = f"{netloc}:{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, "")), True


def _proxy_has_masked_placeholder(raw_proxy: str) -> bool:
    return _PROXY_CRED_MASK in raw_proxy or "****@" in raw_proxy


def mask_token(token: str | None) -> str | None:
    """Return a masked token preview without ever exposing the raw secret."""
    if not token:
        return None
    if len(token) >= 8:
        return f"****{token[-4:]}"
    return "****"


_CGNAT_V4_NET = ipaddress.ip_network("100.64.0.0/10")
_SIXTOFOUR_NET = ipaddress.ip_network("2002::/16")
_TEREDO_NET = ipaddress.ip_network("2001:0000::/32")


def is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """
    Reject loopback, RFC1918/ULA private, link-local/cloud metadata (169.254/16),
    CGNAT (100.64/10), 6to4 (2002::/16), Teredo (2001:0000::/32), multicast,
    reserved, unspecified, non-global, and IPv4-mapped IPv6 addresses wrapping any
    disallowed IPv4 destination.
    """
    if isinstance(ip_obj, ipaddress.IPv6Address):
        if ip_obj.ipv4_mapped is not None:
            return is_disallowed_ip(ip_obj.ipv4_mapped)
        if ip_obj in _SIXTOFOUR_NET or ip_obj in _TEREDO_NET:
            return True
    if isinstance(ip_obj, ipaddress.IPv4Address) and ip_obj in _CGNAT_V4_NET:
        return True
    return (
        not ip_obj.is_global
        or ip_obj.is_loopback
        or ip_obj.is_private
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _is_disallowed_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return is_disallowed_ip(ip_obj)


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
    # Resolve via facade module when loaded so monkeypatches on core.provider_config.socket apply.
    pc_mod = sys.modules.get("core.provider_config")
    sock_mod = getattr(pc_mod, "socket", socket) if pc_mod is not None else socket
    try:
        addr_info = sock_mod.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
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

__all__ = [
    "_ALLOWED_CA_SUFFIXES",
    "_CGNAT_V4_NET",
    "_PROXY_CRED_MASK",
    "_RFC7230_HEADER_NAME_RE",
    "_SIXTOFOUR_NET",
    "_TEREDO_NET",
    "_is_disallowed_ip",
    "_proxy_has_masked_placeholder",
    "is_disallowed_ip",
    "mask_proxy_url",
    "mask_token",
    "validate_ca_bundle_path",
    "validate_external_api_url",
    "validate_proxy_url",
]
