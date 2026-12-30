"""
src/core/network_proxy.py
~~~~~~~~~~~~~~~~~~~~~~~~~
Application-layer smart proxy split:
- Domestic Chinese financial/news/LLM hosts bypass proxy cleanly (`proxy=None, trust_env=False`)
  so zero bytes flow over local/system proxy tools.
- Overseas hosts automatically follow explicit `MIE_PROXY_URL` / provider proxy settings,
  or fall back to `trust_env=True` (honoring Windows / OS system proxy settings).
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import socket
import threading
import weakref
from collections.abc import AsyncIterator, Callable
from typing import Any
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

logger = logging.getLogger(__name__)
_REAL_HTTPX_ASYNC_CLIENT = httpx.AsyncClient

DOMESTIC_DIRECT_HOSTS: tuple[str, ...] = (
    # Domestic financial wires, exchanges, and AI news aggregators
    "cls.cn",
    "sina.com.cn",
    "sinajs.cn",
    "eastmoney.com",
    "sse.com.cn",
    "szse.cn",
    "bse.cn",
    "aihot.news",
    "baostock.com",
    "10jqka.com.cn",
    # Domestic cloud LLM gateways
    "api.deepseek.com",
    "dashscope.aliyuncs.com",
    "open.bigmodel.cn",
    "api.moonshot.cn",
    "api.baichuan-ai.com",
    "ark.cn-beijing.volces.com",
)

_LOOPBACK_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1", "0.0.0.0"})


def extract_hostname(url_or_host: str | None) -> str:
    """Extract normalized lowercase hostname (without port or brackets) from URL or host."""
    raw = str(url_or_host or "").strip()
    if not raw:
        return ""
    candidate = raw if "://" in raw else f"http://{raw}"
    try:
        host = urlsplit(candidate).hostname or ""
    except ValueError:
        host = ""
    if not host:
        host = raw.split("/", 1)[0].split(":", 1)[0]
    return host.strip("[]").strip(".").lower()


def is_domestic_direct_host(url_or_host: str | None) -> bool:
    """
    Return True when target URL/hostname is in the domestic direct allowlist or loopback.
    These destinations must never traverse user proxies (`trust_env=False, proxy=None`).
    """
    host = extract_hostname(url_or_host)
    if not host:
        return False
    if host in _LOOPBACK_HOSTS:
        return True
    return any(host == dom or host.endswith(f".{dom}") for dom in DOMESTIC_DIRECT_HOSTS)


def _resolve_configured_proxy(explicit_proxy: str | None = None) -> str | None:
    if explicit_proxy and str(explicit_proxy).strip():
        return str(explicit_proxy).strip()
    try:
        from config import get_settings  # noqa: PLC0415

        settings = get_settings()
        if settings.proxy_url and settings.proxy_url.strip():
            return settings.proxy_url.strip()
    except (ImportError, OSError, ValueError, RuntimeError) as exc:
        logger.debug("Settings proxy resolution unavailable: %s", type(exc).__name__)
    return None


def resolve_httpx_proxy_kwargs(
    url: str,
    configured_proxy: str | None = None,
) -> dict[str, Any]:
    """
    Return exact proxy kwargs for `httpx.AsyncClient(**kwargs)`:
    - Domestic direct hosts -> `{"proxy": None, "trust_env": False}` (strict direct connection).
    - Overseas hosts -> `{"proxy": eff_proxy, "trust_env": False}` if configured proxy exists,
      else `{"trust_env": True}` so system proxy is auto-inherited when present.
    """
    if is_domestic_direct_host(url):
        return {"proxy": None, "trust_env": False}
    eff = _resolve_configured_proxy(configured_proxy)
    if eff:
        return {"proxy": eff, "trust_env": False}
    return {"trust_env": True}


_CLIENT_POOL_LOCK = threading.Lock()
_LOOP_HTTP_POOLS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, float], httpx.AsyncClient]
] = weakref.WeakKeyDictionary()


def get_shared_async_client(
    url: str,
    configured_proxy: str | None = None,
    *,
    timeout_seconds: float = 15.0,
) -> httpx.AsyncClient:
    """
    Return a loop-scoped shared `httpx.AsyncClient` configured with `follow_redirects=False`
    and smart domestic-direct / proxy routing.

    Binding the pool weakly to the running event loop ensures persistent TCP/TLS keep-alive
    reuse in FastAPI while preventing cross-loop state leakage in isolated async unit tests.
    """
    proxy_kwargs = resolve_httpx_proxy_kwargs(url, configured_proxy)
    eff_timeout = round(max(1.0, float(timeout_seconds)), 2)

    if httpx.AsyncClient is not _REAL_HTTPX_ASYNC_CLIENT:
        return httpx.AsyncClient(
            **proxy_kwargs,
            timeout=httpx.Timeout(eff_timeout),
            follow_redirects=False,
        )

    loop = asyncio.get_running_loop()
    proxy_key = (
        f"direct:{bool(proxy_kwargs.get('trust_env', False))}"
        if "proxy" not in proxy_kwargs or proxy_kwargs["proxy"] is None
        else str(proxy_kwargs["proxy"])
    )
    cache_key = (proxy_key, eff_timeout)

    with _CLIENT_POOL_LOCK:
        pool = _LOOP_HTTP_POOLS.get(loop)
        if pool is None:
            pool = {}
            _LOOP_HTTP_POOLS[loop] = pool
        client = pool.get(cache_key)
        if client is not None and not getattr(client, "is_closed", False):
            return client
        client = httpx.AsyncClient(
            **proxy_kwargs,
            timeout=httpx.Timeout(eff_timeout),
            follow_redirects=False,
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16),
        )
        pool[cache_key] = client
        return client


@contextlib.asynccontextmanager
async def borrow_shared_async_client(
    url: str,
    configured_proxy: str | None = None,
    *,
    timeout_seconds: float = 15.0,
) -> AsyncIterator[httpx.AsyncClient]:
    """
    Borrow a persistent pooled `httpx.AsyncClient`, falling back cleanly to a scoped
    context-managed client when `httpx.AsyncClient` is monkeypatched in unit tests.
    """
    if httpx.AsyncClient is not _REAL_HTTPX_ASYNC_CLIENT:
        proxy_kwargs = resolve_httpx_proxy_kwargs(url, configured_proxy)
        eff_timeout = round(max(1.0, float(timeout_seconds)), 2)
        async with httpx.AsyncClient(
            **proxy_kwargs,
            timeout=httpx.Timeout(eff_timeout),
            follow_redirects=False,
        ) as patched_client:
            yield patched_client
        return

    yield get_shared_async_client(url, configured_proxy, timeout_seconds=timeout_seconds)


async def close_shared_http_clients() -> int:
    """Close all loop-scoped shared `httpx.AsyncClient` instances cleanly during shutdown."""
    clients_to_close: list[httpx.AsyncClient] = []
    with _CLIENT_POOL_LOCK:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop in _LOOP_HTTP_POOLS:
            pool = _LOOP_HTTP_POOLS.pop(loop, {})
            clients_to_close.extend(pool.values())
        else:
            for pool in list(_LOOP_HTTP_POOLS.values()):
                clients_to_close.extend(pool.values())
            _LOOP_HTTP_POOLS.clear()

    closed = 0
    for client in clients_to_close:
        if not getattr(client, "is_closed", False) and hasattr(client, "aclose"):
            with contextlib.suppress(Exception):
                await client.aclose()
                closed += 1
    return closed


_SENSITIVE_REDIRECT_HEADERS: frozenset[str] = frozenset(
    {"authorization", "x-api-key", "x-finnhub-token", "cookie"}
)


def _normalized_origin(raw_url: str) -> tuple[str, str, int]:
    parsed = urlsplit(raw_url)
    scheme = parsed.scheme.lower()
    host = (parsed.hostname or "").strip("[]").strip(".").lower()
    default_port = 443 if scheme == "https" else 80 if scheme == "http" else 0
    return (scheme, host, int(parsed.port or default_port))


def _strip_sensitive_headers_if_cross_origin(
    headers: dict[str, str] | None,
    from_url: str,
    to_url: str,
) -> dict[str, str]:
    out = dict(headers or {})
    if _normalized_origin(from_url) != _normalized_origin(to_url):
        for k in [key for key in out if key.lower() in _SENSITIVE_REDIRECT_HEADERS]:
            out.pop(k, None)
    return out


async def send_with_ssrf_redirect_guard(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    url_validator: Callable[[str], str] | None = None,
    max_redirects: int = 3,
) -> httpx.Response:
    """
    Execute HTTP GET/POST with `follow_redirects=False` semantic, hop-0 SSRF/HTTPS
    validation, cross-origin credential header stripping, and hop-by-hop SSRF
    validation whenever a 3xx redirect response is received.
    """
    from core.exceptions import InvalidRequestError  # noqa: PLC0415
    from core.provider_config import validate_external_api_url  # noqa: PLC0415

    eff_validator = url_validator or validate_external_api_url
    current_url = str(url or "").strip()
    if urlsplit(current_url).scheme.lower() != "https":
        raise InvalidRequestError("Only HTTPS URLs are permitted for SSRF-guarded requests.")
    current_url = eff_validator(current_url)

    current_method = method.upper().strip()
    current_params = params
    current_headers = dict(headers or {})

    for hop in range(max(0, int(max_redirects)) + 1):
        if current_method == "POST":
            resp = await client.post(current_url, headers=current_headers, json=json_body)
        else:
            resp = await client.get(
                current_url, params=current_params, headers=current_headers
            )

        if resp.status_code not in (301, 302, 303, 307, 308):
            return resp

        location = str(resp.headers.get("Location") or resp.headers.get("location") or "").strip()
        if not location:
            return resp
        if hop >= max(0, int(max_redirects)):
            raise httpx.TooManyRedirects(
                f"Exceeded maximum SSRF-guarded redirects ({max_redirects}).",
                request=resp.request,
            )

        next_url = urljoin(current_url, location)
        if urlsplit(next_url).scheme.lower() != "https":
            raise InvalidRequestError("Redirect to non-HTTPS URL blocked by SSRF guard.")
        next_url = eff_validator(next_url)

        current_headers = _strip_sensitive_headers_if_cross_origin(
            current_headers, current_url, next_url
        )
        if resp.status_code == 303 and current_method == "POST":
            current_method = "GET"
            json_body = None
        current_url = next_url
        current_params = None

    raise httpx.TooManyRedirects("Redirect handling terminated unexpectedly.")


def resolve_and_validate_pinned_ips(raw_url: str) -> tuple[str, int, list[str], str]:
    """
    Validate an external HTTPS URL and resolve ALL DNS A/AAAA records via
    `socket.getaddrinfo`, rejecting private/loopback/link-local/CGNAT/reserved/
    IPv4-mapped-private addresses.

    Returns `(cleaned_url, port, validated_public_ips, original_hostname)`.
    """
    from core.exceptions import InvalidRequestError  # noqa: PLC0415
    from core.provider_config import is_disallowed_ip  # noqa: PLC0415

    if not isinstance(raw_url, str):
        raise InvalidRequestError("External URL must be a string.")
    cleaned = raw_url.strip()
    if not cleaned or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise InvalidRequestError("Invalid or empty external URL.")

    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        raise InvalidRequestError("Only HTTPS URLs are permitted for pinned SSRF-safe requests.")
    if parsed.username is not None or parsed.password is not None:
        raise InvalidRequestError("Embedded URL credentials are forbidden.")

    hostname = (parsed.hostname or "").strip("[]").strip(".").lower()
    if not hostname:
        raise InvalidRequestError("External URL must include a valid hostname.")

    port = int(parsed.port or 443)

    # Literal IP fast path
    try:
        literal_ip = ipaddress.ip_address(hostname)
    except ValueError:
        literal_ip = None

    if literal_ip is not None:
        if is_disallowed_ip(literal_ip):
            raise InvalidRequestError(
                "Target IP address belongs to a disallowed loopback, private, or reserved network."
            )
        return cleaned, port, [str(literal_ip)], hostname

    try:
        addr_info = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise InvalidRequestError(f"Unable to resolve hostname '{hostname}'.") from exc

    if not addr_info:
        raise InvalidRequestError(f"Hostname '{hostname}' resolved to no addresses.")

    validated_ips: list[str] = []
    seen: set[str] = set()
    for entry in addr_info:
        sockaddr = entry[4]
        if not sockaddr:
            continue
        ip_raw = str(sockaddr[0]).split("%", 1)[0]
        try:
            ip_obj = ipaddress.ip_address(ip_raw)
        except ValueError as exc:
            raise InvalidRequestError(f"Invalid resolved IP '{ip_raw}'.") from exc
        if is_disallowed_ip(ip_obj):
            raise InvalidRequestError(
                "Resolved external address targets a restricted private, loopback, "
                "link-local, or reserved network (DNS rebinding blocked)."
            )
        ip_str = str(ip_obj)
        if ip_str not in seen:
            seen.add(ip_str)
            validated_ips.append(ip_str)

    if not validated_ips:
        raise InvalidRequestError(f"Hostname '{hostname}' resolved to no safe public IP addresses.")

    return cleaned, port, validated_ips, hostname


def build_pinned_url_and_host(raw_url: str, pinned_ip: str) -> tuple[str, str]:
    """Rewrite URL netloc to `pinned_ip` while preserving the original HTTP Host value."""
    parsed = urlsplit(raw_url)
    orig_host = parsed.hostname or ""
    host_header = (
        f"[{orig_host}]:{parsed.port}"
        if ":" in orig_host and parsed.port
        else f"{orig_host}:{parsed.port}"
        if parsed.port
        else f"[{orig_host}]"
        if ":" in orig_host
        else orig_host
    )
    ip_host = f"[{pinned_ip}]" if ":" in pinned_ip else pinned_ip
    new_netloc = f"{ip_host}:{parsed.port}" if parsed.port else ip_host
    pinned_url = urlunsplit((parsed.scheme, new_netloc, parsed.path, parsed.query, ""))
    return pinned_url, host_header


def _is_proxied_transport(client: httpx.AsyncClient, url: str) -> bool:
    """Return True when `client` routes `url` through an HTTP/SOCKS proxy transport.

    `httpcore.AsyncHTTPProxy` ignores `extensions={"sni_hostname": ...}` and checks TLS
    certificates against the URL host directly, so rewriting proxied URLs to raw IP
    literals causes `CERTIFICATE_VERIFY_FAILED: IP address mismatch`.
    """
    if not hasattr(client, "_transport_for_url"):
        return False
    try:
        transport = client._transport_for_url(httpx.URL(url))
    except Exception:
        return False
    pool = getattr(transport, "_pool", None)
    return pool is not None and type(pool).__name__ in {"AsyncHTTPProxy", "AsyncSOCKSProxy"}


async def send_with_pinned_ssrf_guard(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    client: httpx.AsyncClient | None = None,
    configured_proxy: str | None = None,
    timeout_seconds: float = 15.0,
    max_redirects: int = 5,
) -> httpx.Response:
    """
    Execute outbound HTTPS GET/POST with full DNS Rebinding protection:
    1. Resolves ALL A/AAAA records and rejects any private/loopback/link-local/CGNAT/
       IPv4-mapped-private address.
    2. For direct connections, connects directly to the validated pinned IP (zero second
       DNS lookup), preserving original `Host` header and TLS
       `extensions={"sni_hostname": original_host}`. For proxied transports, retains the
       validated original hostname so `CONNECT host:port` passes SNI & TLS cert validation.
    3. Disables implicit redirects and manually re-validates & re-pins every 3xx hop
       up to `max_redirects`.
    """
    current_url = url
    current_method = method.upper().strip()
    current_params = params

    async def _dispatch(target_client: httpx.AsyncClient) -> httpx.Response:
        nonlocal current_url, current_method, current_params, json_body
        active_headers = dict(headers or {})
        for hop in range(max(0, int(max_redirects)) + 1):
            clean_url, _port, pinned_ips, orig_host = resolve_and_validate_pinned_ips(current_url)
            use_hostname_for_proxy = _is_proxied_transport(target_client, clean_url)

            req_headers = dict(active_headers)
            if use_hostname_for_proxy:
                target_url = clean_url
            else:
                pinned_ip = pinned_ips[0]
                target_url, host_header = build_pinned_url_and_host(clean_url, pinned_ip)
                # Drop caller-supplied Host so header always matches validated target hostname
                for existing_k in [k for k in req_headers if k.lower() == "host"]:
                    req_headers.pop(existing_k, None)
                req_headers["Host"] = host_header

            req = target_client.build_request(
                current_method,
                target_url,
                headers=req_headers,
                params=current_params,
                json=json_body if current_method == "POST" else None,
                extensions={"sni_hostname": orig_host},
            )
            resp = await target_client.send(req, follow_redirects=False)

            if resp.status_code not in (301, 302, 303, 307, 308):
                return resp

            location = str(
                resp.headers.get("Location") or resp.headers.get("location") or ""
            ).strip()
            if not location:
                return resp
            if hop >= max(0, int(max_redirects)):
                raise httpx.TooManyRedirects(
                    f"Exceeded maximum pinned SSRF redirects ({max_redirects}).",
                    request=resp.request,
                )

            next_url = urljoin(clean_url, location)
            active_headers = _strip_sensitive_headers_if_cross_origin(
                active_headers, clean_url, next_url
            )
            current_url = next_url
            current_params = None
            if resp.status_code == 303 and current_method == "POST":
                current_method = "GET"
                json_body = None

        raise httpx.TooManyRedirects("Pinned redirect loop terminated unexpectedly.")

    if client is not None:
        return await _dispatch(client)

    async with borrow_shared_async_client(
        url,
        configured_proxy,
        timeout_seconds=timeout_seconds,
    ) as borrowed:
        return await _dispatch(borrowed)
