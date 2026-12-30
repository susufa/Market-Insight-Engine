"""
src/acquisition/providers/akshare_helpers.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
EastMoney cooldown guards, symbol normalization, and date slicing helpers
extracted from `acquisition.providers.akshare_provider`.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

import pandas as pd

from acquisition.providers.health import (
    get_provider_health_tracker,
    reset_provider_rate_limiters,
)
from config import get_settings
from core.exceptions import DataSourceRateLimitError

_EM_PUSH2_CHANNEL_KEY = "akshare:em_push2"


def _resolve_em_cooldown_seconds(override: float | None = None) -> float:
    if override is not None:
        return max(0.0, float(override))
    try:
        return max(0.0, float(get_settings().acq_em_cooldown_seconds))
    except Exception:
        return 300.0


def trigger_eastmoney_cooldown(seconds: float | None = None, reason: str = "") -> float:
    """Place process-wide EastMoney `push2` endpoints into temporary circuit-breaker cooldown."""
    dur = _resolve_em_cooldown_seconds(seconds)
    return get_provider_health_tracker().set_subchannel_cooldown(
        _EM_PUSH2_CHANNEL_KEY, dur, reason=reason
    )


def is_eastmoney_in_cooldown() -> tuple[bool, float, str]:
    """Return `(active, remaining_seconds, last_reason)` for EastMoney `push2` cooldown."""
    return get_provider_health_tracker().get_subchannel_cooldown(_EM_PUSH2_CHANNEL_KEY)


def reset_eastmoney_cooldown() -> None:
    """Clear EastMoney `push2` circuit-breaker cooldown via ProviderHealthTracker."""
    get_provider_health_tracker().clear_subchannel_cooldown(_EM_PUSH2_CHANNEL_KEY)


def _is_eastmoney_func(func: Callable[..., Any]) -> bool:
    name = str(getattr(func, "__name__", "")).lower()
    return (
        name.endswith("_em")
        or "_em_" in name
        or any(
            tok in name
            for tok in ("index_zh_a_hist", "index_zh_hist", "stock_zh_a_hist", "stock_hk_hist")
        )
    )


def _is_em_disconnect_or_rate_limit(exc: Exception) -> bool:
    if isinstance(exc, DataSourceRateLimitError):
        return True
    msg = f"{type(exc).__name__} {exc}".lower()
    return any(
        tok in msg
        for tok in (
            "remotedisconnected",
            "connection aborted",
            "connectionreseterror",
            "remote end closed",
            "incompleteread",
            "429",
            "too many requests",
            "临时限流",
            "断开了连接",
            "push2",
        )
    )


def _filter_df_by_date_range(df: Any, start: datetime, end: datetime) -> pd.DataFrame:
    """Slice raw DataFrame rows cleanly to `[start.date(), end.date()]` when date col exists."""
    if df is None or getattr(df, "empty", True):
        return pd.DataFrame()
    out = df.copy()
    date_col = next((c for c in ("date", "日期", "trade_date", "ts") if c in out.columns), None)
    if date_col is None:
        return out
    parsed = pd.to_datetime(out[date_col], errors="coerce")
    mask = parsed.notna() & (parsed.dt.date >= start.date()) & (parsed.dt.date <= end.date())
    return out.loc[mask].reset_index(drop=True)


def normalize_symbol_parts(symbol: str) -> tuple[str, str]:
    """Split canonical symbol into (code, market_or_exchange)."""
    clean = symbol.upper().strip()
    if "." in clean:
        parts = clean.split(".", 1)
        return parts[0], parts[1]

    if re.match(r"^6\d{5}$", clean):
        return clean, "SH"
    if re.match(r"^(00|30)\d{4}$", clean):
        return clean, "SZ"
    if re.match(r"^(4|8|92)\d{4,5}$", clean):
        return clean, "BJ"
    if re.match(r"^\d{5}$", clean):
        return clean, "HK"
    return clean, ""


def trigger_provider_cooldown(provider_id: str, seconds: float) -> float:
    """Activate process-wide circuit-breaker cooldown for `provider_id`."""
    return get_provider_health_tracker().set_provider_cooldown(provider_id, seconds)


def get_provider_cooldown_remaining(provider_id: str) -> float:
    """Return remaining process-wide cooldown seconds for `provider_id` (0.0 if clear)."""
    return get_provider_health_tracker().get_provider_cooldown_remaining(provider_id)


def reset_provider_rate_limiters_and_breakers() -> None:
    """Reset process-wide provider limiters and circuit breakers (for deterministic tests)."""
    reset_provider_rate_limiters()
    get_provider_health_tracker().clear_provider_cooldowns()
    reset_eastmoney_cooldown()


__all__ = [
    "_EM_PUSH2_CHANNEL_KEY",
    "_filter_df_by_date_range",
    "_is_eastmoney_func",
    "_is_em_disconnect_or_rate_limit",
    "_resolve_em_cooldown_seconds",
    "get_provider_cooldown_remaining",
    "is_eastmoney_in_cooldown",
    "normalize_symbol_parts",
    "reset_eastmoney_cooldown",
    "reset_provider_rate_limiters_and_breakers",
    "trigger_eastmoney_cooldown",
    "trigger_provider_cooldown",
]
