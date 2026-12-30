"""
src/core/metrics.py
~~~~~~~~~~~~~~~~~~~
Zero-dependency, thread-safe, bounded-memory in-memory metrics registry and
deep recursive diagnostics redactor (`v0.9.12`).

- Fixed-capacity ring buffers (`collections.deque(maxlen=512)`) per latency series
- Exact `count`, `avg_ms`, `p50_ms`, `p95_ms`, `p99_ms`, `max_ms` computation
- Unified route classifier for HTTP middleware telemetry
- Deep recursive zero-leak redactor for diagnostics bundle export
"""

from __future__ import annotations

import contextlib
import math
import re
import threading
import time
from collections import deque
from collections.abc import Iterator
from typing import Any

MAX_LATENCY_SAMPLES: int = 512

_ROUTE_RULES: tuple[tuple[str, str], ...] = (
    ("/api/v1/market/indices/summary", "api.indices_summary"),
    ("/api/v1/market/quote", "api.quote"),
    ("/api/v1/analysis/breadth", "api.breadth"),
    ("/api/v1/analysis/indicators", "api.indicators"),
    ("/api/v1/analysis/backtest", "api.backtest"),
    ("/api/v1/news/event-study", "api.event_study"),
    ("/api/v1/news/items", "api.news_search"),
    ("/api/v1/portfolio/nav", "api.portfolio_nav"),
    ("/api/v1/fundamentals", "api.fundamentals"),
    ("/api/v1/prediction", "api.prediction"),
)

_SENSITIVE_KEY_SUBSTRINGS: tuple[str, ...] = (
    "api_key",
    "apikey",
    "token",
    "secret",
    "password",
    "passwd",
    "pin",
    "credential",
    "authorization",
    "cookie",
    "set-cookie",
    "vault",
    "ciphertext",
    "private_key",
    "x-api-key",
    "custom_headers",
    "headers",
    "proxy_url",
    # Personal portfolio privacy redaction
    "positions",
    "holdings",
    "trades",
    "transactions",
    "cash_flows",
    "balance",
    "cash_balance",
    "total_equity",
    "market_value",
    "cost_basis",
    "realized_pnl",
    "unrealized_pnl",
    "account_name",
    "accounts",
    "portfolio_id",
    "symbol_positions",
)

_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-+/=]{6,}"),
    re.compile(r"sk-[A-Za-z0-9_\-]{10,}"),
    re.compile(r"ghp_[A-Za-z0-9]{10,}"),
    re.compile(r"AKIA[0-9A-Z]{12,}"),
    re.compile(r"\$vault:[A-Za-z0-9_.:/\-]+"),
    re.compile(r"(?i)(https?|socks5h?)://[^:@/\s]+:[^@/\s]+@"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password|pin)\s*[=:]\s*['\"]?[^\s,;'\"]{4,}"),
    re.compile(r"(?i)(C:\\Users\\|/Users/|/home/)[^\\/\s]+"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
)


def classify_api_route(path: str) -> str:
    """Map an HTTP request path to a canonical metrics bucket name."""
    norm = (path or "").strip().lower()
    if norm.startswith("/api/v1/market/quotes/"):
        return "api.quote"
    for prefix, bucket in _ROUTE_RULES:
        if norm == prefix or norm.startswith(prefix + "/") or norm.startswith(prefix + "?"):
            return bucket
    return "api.other"


def _percentile_sorted(ordered: list[float], pct: float) -> float:
    if not ordered:
        return 0.0
    if len(ordered) == 1:
        return round(ordered[0], 3)
    pos = (len(ordered) - 1) * max(0.0, min(1.0, pct))
    lo = int(math.floor(pos))
    hi = min(len(ordered) - 1, lo + 1)
    frac = pos - lo
    val = ordered[lo] + (ordered[hi] - ordered[lo]) * frac
    return round(val, 3)


def summarize_series(samples: list[float]) -> dict[str, Any]:
    """Compute exact summary percentiles for a list of millisecond durations."""
    if not samples:
        return {
            "count": 0,
            "avg_ms": 0.0,
            "p50_ms": 0.0,
            "p95_ms": 0.0,
            "p99_ms": 0.0,
            "max_ms": 0.0,
        }
    ordered = sorted(samples)
    total = sum(ordered)
    return {
        "count": len(ordered),
        "avg_ms": round(total / len(ordered), 3),
        "p50_ms": _percentile_sorted(ordered, 0.50),
        "p95_ms": _percentile_sorted(ordered, 0.95),
        "p99_ms": _percentile_sorted(ordered, 0.99),
        "max_ms": round(ordered[-1], 3),
    }


def redact_text_for_diagnostics(text: str, extra_secrets: tuple[str, ...] = ()) -> str:
    """Scrub credentials, vault refs, auth headers, proxy auth URLs, and user home paths."""
    out = str(text)
    for sec in extra_secrets:
        if sec and len(sec) >= 4 and sec in out:
            out = out.replace(sec, "[REDACTED]")
    for pat in _SECRET_VALUE_PATTERNS:
        if "Users" in pat.pattern or "home" in pat.pattern:
            out = pat.sub(r"\1<user>", out)
        elif "socks5" in pat.pattern:
            out = pat.sub(r"\1://[REDACTED]@", out)
        else:
            out = pat.sub("[REDACTED]", out)
    return out


def _is_sensitive_key(key: str) -> bool:
    low = key.strip().lower()
    if low in ("proxy_configured", "pin_enabled", "token_configured", "has_api_key"):
        return False
    if low.endswith("_configured") or low.endswith("_enabled") or low.endswith("_count"):
        return False
    return any(tok in low for tok in _SENSITIVE_KEY_SUBSTRINGS)


def redact_diagnostics_payload(
    obj: Any,
    *,
    extra_secrets: tuple[str, ...] = (),
    _depth: int = 0,
) -> Any:
    """Recursively strip secrets, vault entries, and personal portfolio data."""
    if _depth > 16:
        return "[TRUNCATED]"
    if isinstance(obj, dict):
        cleaned: dict[str, Any] = {}
        for k, v in obj.items():
            sk = str(k)
            if _is_sensitive_key(sk):
                cleaned[sk] = "[REDACTED]"
            else:
                cleaned[sk] = redact_diagnostics_payload(
                    v, extra_secrets=extra_secrets, _depth=_depth + 1
                )
        return cleaned
    if isinstance(obj, (list, tuple)):
        return [
            redact_diagnostics_payload(item, extra_secrets=extra_secrets, _depth=_depth + 1)
            for item in obj
        ]
    if isinstance(obj, str):
        return redact_text_for_diagnostics(obj, extra_secrets=extra_secrets)
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return redact_text_for_diagnostics(str(obj), extra_secrets=extra_secrets)


class MetricsRegistry:
    """Process-wide thread-safe bounded-memory telemetry registry."""

    def __init__(self, *, maxlen: int = MAX_LATENCY_SAMPLES) -> None:
        self._maxlen = max(16, int(maxlen))
        self._lock = threading.Lock()
        self._started_mono = time.monotonic()
        self._latencies: dict[str, deque[float]] = {}
        self._counters: dict[str, int] = {}
        self._gauges: dict[str, float] = {}

    def observe_latency(self, name: str, duration_ms: float) -> None:
        val = max(0.0, float(duration_ms))
        if not math.isfinite(val):
            return
        with self._lock:
            buf = self._latencies.get(name)
            if buf is None:
                buf = deque(maxlen=self._maxlen)
                self._latencies[name] = buf
            buf.append(val)

    def inc_counter(self, name: str, delta: int = 1) -> None:
        if delta == 0:
            return
        with self._lock:
            self._counters[name] = int(self._counters.get(name, 0)) + int(delta)

    def set_gauge(self, name: str, value: float) -> None:
        val = float(value)
        if not math.isfinite(val):
            return
        with self._lock:
            self._gauges[name] = round(val, 4)

    def get_counter(self, name: str) -> int:
        with self._lock:
            return int(self._counters.get(name, 0))

    def get_gauge(self, name: str) -> float:
        with self._lock:
            return float(self._gauges.get(name, 0.0))

    @contextlib.contextmanager
    def track_latency(self, name: str) -> Iterator[None]:
        t0 = time.perf_counter()
        try:
            yield
        finally:
            self.observe_latency(name, (time.perf_counter() - t0) * 1000.0)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            lat_copy = {k: list(v) for k, v in self._latencies.items()}
            counters = dict(sorted(self._counters.items()))
            gauges = dict(sorted(self._gauges.items()))
            uptime_s = round(max(0.0, time.monotonic() - self._started_mono), 2)

        latencies = {k: summarize_series(v) for k, v in sorted(lat_copy.items())}
        hits = counters.get("cache.epoch_hits", 0)
        misses = counters.get("cache.epoch_misses", 0)
        total_cache = hits + misses
        hit_rate_pct = round((hits / total_cache) * 100.0, 2) if total_cache > 0 else 0.0
        return {
            "uptime_seconds": uptime_s,
            "latencies": latencies,
            "counters": counters,
            "gauges": gauges,
            "cache_hit_rate": {
                "hits": hits,
                "misses": misses,
                "hit_rate_pct": hit_rate_pct,
            },
        }

    def reset(self) -> None:
        with self._lock:
            self._started_mono = time.monotonic()
            self._latencies.clear()
            self._counters.clear()
            self._gauges.clear()


_GLOBAL_METRICS = MetricsRegistry()


def get_metrics_registry() -> MetricsRegistry:
    """Return process-wide singleton `MetricsRegistry`."""
    return _GLOBAL_METRICS
