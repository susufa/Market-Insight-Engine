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

from typing import Any
from urllib.parse import urlsplit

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
    except Exception:
        pass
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
