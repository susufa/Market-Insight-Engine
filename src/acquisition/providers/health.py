"""
src/acquisition/providers/health.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Process-wide thread-safe provider health telemetry & circuit-breaker tracker (`v0.9.9`).

States:
- `closed`: healthy, normal routing
- `open`: consecutive failure threshold reached; temporarily skipped while cooldown active
- `half_open`: cooldown expired; next request probes recovery
"""

from __future__ import annotations

import asyncio
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

CircuitState = Literal["closed", "open", "half_open"]

DEFAULT_FAILURE_THRESHOLD: int = 3
DEFAULT_COOLDOWN_SECONDS: float = 120.0


@dataclass
class _ProviderStats:
    provider_id: str
    success_count: int = 0
    failure_count: int = 0
    consecutive_failures: int = 0
    total_latency_ms: float = 0.0
    circuit_state: CircuitState = "closed"
    cooldown_until_mono: float = 0.0
    last_error: str = ""
    last_success_at: str | None = None
    last_failure_at: str | None = None


class ProviderHealthTracker:
    """Thread-safe health & circuit-breaker registry for market data providers."""

    def __init__(
        self,
        *,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        cooldown_seconds: float = DEFAULT_COOLDOWN_SECONDS,
        time_fn: Any = None,
    ) -> None:
        self._failure_threshold = max(1, int(failure_threshold))
        self._cooldown_seconds = max(1.0, float(cooldown_seconds))
        self._time_fn = time_fn or time.monotonic
        self._lock = threading.Lock()
        self._stats: dict[str, _ProviderStats] = {}
        self._provider_cooldowns: dict[str, float] = {}
        self._subchannel_cooldowns: dict[str, tuple[float, str]] = {}

    def _now(self) -> float:
        return float(self._time_fn())

    def _get_or_create(self, provider_id: str) -> _ProviderStats:
        pid = provider_id.strip().lower()
        st = self._stats.get(pid)
        if st is None:
            st = _ProviderStats(provider_id=pid)
            self._stats[pid] = st
        return st

    def _refresh_state_locked(self, st: _ProviderStats, now_mono: float) -> None:
        if st.circuit_state == "open" and now_mono >= st.cooldown_until_mono:
            st.circuit_state = "half_open"

    def should_skip(self, provider_id: str) -> tuple[bool, float]:
        """Return `(skip, remaining_cooldown_seconds)` for `provider_id`."""
        now_mono = self._now()
        with self._lock:
            st = self._get_or_create(provider_id)
            self._refresh_state_locked(st, now_mono)
            if st.circuit_state == "open":
                return True, max(0.0, st.cooldown_until_mono - now_mono)
            return False, 0.0

    def record_success(self, provider_id: str, latency_ms: float = 0.0) -> None:
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        with self._lock:
            st = self._get_or_create(provider_id)
            st.success_count += 1
            st.consecutive_failures = 0
            st.total_latency_ms += max(0.0, float(latency_ms))
            st.circuit_state = "closed"
            st.cooldown_until_mono = 0.0
            st.last_success_at = now_iso

    def record_failure(
        self,
        provider_id: str,
        error_message: str = "",
        *,
        open_immediately: bool = False,
        cooldown_seconds: float | None = None,
    ) -> None:
        now_mono = self._now()
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        eff_cd = (
            self._cooldown_seconds
            if cooldown_seconds is None
            else max(1.0, float(cooldown_seconds))
        )
        with self._lock:
            st = self._get_or_create(provider_id)
            st.failure_count += 1
            st.consecutive_failures += 1
            st.last_error = str(error_message or "")[:240]
            st.last_failure_at = now_iso
            prev_state = st.circuit_state
            if open_immediately or st.consecutive_failures >= self._failure_threshold:
                st.circuit_state = "open"
                st.cooldown_until_mono = now_mono + eff_cd
                if prev_state != "open":
                    from core.metrics import get_metrics_registry  # noqa: PLC0415

                    get_metrics_registry().inc_counter("providers.circuit_open_trips", 1)

    def set_provider_cooldown(self, provider_id: str, seconds: float) -> float:
        """Activate unified process-wide cooldown for `provider_id`."""
        pid = str(provider_id or "").strip().lower() or "default"
        dur = max(0.0, float(seconds))
        now_mono = self._now()
        until = now_mono + dur
        with self._lock:
            prev = self._provider_cooldowns.get(pid, 0.0)
            self._provider_cooldowns[pid] = max(prev, until)
            return max(0.0, self._provider_cooldowns[pid] - now_mono)

    def get_provider_cooldown_remaining(self, provider_id: str) -> float:
        """Return remaining unified cooldown seconds for `provider_id` (0.0 if clear)."""
        pid = str(provider_id or "").strip().lower() or "default"
        now_mono = self._now()
        with self._lock:
            rem = self._provider_cooldowns.get(pid, 0.0) - now_mono
            if rem <= 0.0:
                self._provider_cooldowns.pop(pid, None)
                return 0.0
            return rem

    def clear_provider_cooldowns(self, provider_id: str | None = None) -> None:
        """Clear provider-level cooldowns (all providers when None)."""
        with self._lock:
            if provider_id is None:
                self._provider_cooldowns.clear()
                return
            self._provider_cooldowns.pop(str(provider_id).strip().lower(), None)

    def set_subchannel_cooldown(
        self, channel_key: str, seconds: float, reason: str = ""
    ) -> float:
        """Activate cooldown for a provider sub-channel (e.g. `akshare:em_push2`)."""
        key = str(channel_key or "").strip().lower()
        dur = max(0.0, float(seconds))
        now_mono = self._now()
        until = now_mono + dur
        with self._lock:
            prev_until, prev_reason = self._subchannel_cooldowns.get(key, (0.0, ""))
            new_until = max(prev_until, until)
            new_reason = reason[:240] if reason else prev_reason
            self._subchannel_cooldowns[key] = (new_until, new_reason)
            return max(0.0, new_until - now_mono)

    def get_subchannel_cooldown(self, channel_key: str) -> tuple[bool, float, str]:
        """Return `(active, remaining_seconds, last_reason)` for a sub-channel."""
        key = str(channel_key or "").strip().lower()
        now_mono = self._now()
        with self._lock:
            entry = self._subchannel_cooldowns.get(key)
            if entry is None:
                return False, 0.0, ""
            until, reason = entry
            rem = until - now_mono
            if rem > 0.0:
                return True, rem, reason
            self._subchannel_cooldowns.pop(key, None)
            return False, 0.0, ""

    def clear_subchannel_cooldown(self, channel_key: str) -> None:
        """Clear cooldown for a specific provider sub-channel."""
        key = str(channel_key or "").strip().lower()
        with self._lock:
            self._subchannel_cooldowns.pop(key, None)

    def reset_circuit(self, provider_id: str) -> dict[str, Any]:
        pid = provider_id.strip().lower()
        prefix = f"{pid}:"
        with self._lock:
            st = self._get_or_create(pid)
            st.circuit_state = "closed"
            st.consecutive_failures = 0
            st.cooldown_until_mono = 0.0
            st.last_error = ""
            self._provider_cooldowns.pop(pid, None)
            for ch_key in [k for k in self._subchannel_cooldowns if k.startswith(prefix)]:
                self._subchannel_cooldowns.pop(ch_key, None)
        return self.get_provider_snapshot(pid)

    def _to_public_dict_locked(self, st: _ProviderStats, now_mono: float) -> dict[str, Any]:
        self._refresh_state_locked(st, now_mono)
        total = st.success_count + st.failure_count
        success_rate = round((st.success_count / total) * 100.0, 2) if total > 0 else 100.0
        avg_latency = (
            round(st.total_latency_ms / st.success_count, 2) if st.success_count > 0 else 0.0
        )
        rem_cd = (
            round(max(0.0, st.cooldown_until_mono - now_mono), 2)
            if st.circuit_state == "open"
            else 0.0
        )
        return {
            "provider_id": st.provider_id,
            "circuit_state": st.circuit_state,
            "cooldown_remaining_seconds": rem_cd,
            "success_count": st.success_count,
            "failure_count": st.failure_count,
            "consecutive_failures": st.consecutive_failures,
            "success_rate_pct": success_rate,
            "avg_latency_ms": avg_latency,
            "last_error": st.last_error,
            "last_success_at": st.last_success_at,
            "last_failure_at": st.last_failure_at,
        }

    def get_provider_snapshot(self, provider_id: str) -> dict[str, Any]:
        now_mono = self._now()
        with self._lock:
            st = self._get_or_create(provider_id)
            return self._to_public_dict_locked(st, now_mono)

    def snapshot(self, known_providers: list[str] | None = None) -> list[dict[str, Any]]:
        now_mono = self._now()
        with self._lock:
            ordered_ids: list[str] = []
            seen: set[str] = set()
            for pid in known_providers or ():
                norm = pid.strip().lower()
                if norm and norm not in seen:
                    seen.add(norm)
                    ordered_ids.append(norm)
                    self._get_or_create(norm)
            for pid in sorted(self._stats.keys()):
                if pid not in seen:
                    seen.add(pid)
                    ordered_ids.append(pid)
            return [self._to_public_dict_locked(self._stats[pid], now_mono) for pid in ordered_ids]

    def reset_all(self) -> None:
        with self._lock:
            self._stats.clear()
            self._provider_cooldowns.clear()
            self._subchannel_cooldowns.clear()


_GLOBAL_TRACKER = ProviderHealthTracker()


def get_provider_health_tracker() -> ProviderHealthTracker:
    return _GLOBAL_TRACKER


class AsyncRateLimiter:
    """Thread-safe & event-loop-agnostic token/interval rate limiter."""

    def __init__(
        self,
        requests_per_second: float = 3.0,
        min_interval_seconds: float | None = None,
    ) -> None:
        self._lock = threading.Lock()
        self._next_allowed = 0.0
        self.min_interval = 0.333
        self.configure(
            requests_per_second=requests_per_second,
            min_interval_seconds=min_interval_seconds,
        )

    def configure(
        self,
        *,
        requests_per_second: float,
        min_interval_seconds: float | None = None,
    ) -> None:
        base_interval = 1.0 / max(requests_per_second, 0.1)
        if min_interval_seconds is not None and min_interval_seconds > 0:
            eff = max(base_interval, float(min_interval_seconds))
        else:
            eff = base_interval
        with self._lock:
            self.min_interval = eff

    async def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            scheduled = max(now, self._next_allowed)
            wait_s = scheduled - now
            self._next_allowed = scheduled + self.min_interval
        if wait_s > 0.0:
            await asyncio.sleep(wait_s)


_PROVIDER_RATE_LIMITERS_LOCK = threading.Lock()
_PROVIDER_RATE_LIMITERS: dict[str, AsyncRateLimiter] = {}


def get_provider_rate_limiter(
    provider_id: str,
    *,
    requests_per_second: float = 2.0,
    min_interval_seconds: float | None = None,
) -> AsyncRateLimiter:
    """Return process-wide singleton `AsyncRateLimiter` shared across provider instances."""
    key = str(provider_id or "").strip().lower() or "default"
    with _PROVIDER_RATE_LIMITERS_LOCK:
        limiter = _PROVIDER_RATE_LIMITERS.get(key)
        if limiter is None:
            limiter = AsyncRateLimiter(
                requests_per_second=requests_per_second,
                min_interval_seconds=min_interval_seconds,
            )
            _PROVIDER_RATE_LIMITERS[key] = limiter
        else:
            limiter.configure(
                requests_per_second=requests_per_second,
                min_interval_seconds=min_interval_seconds,
            )
        return limiter


def reset_provider_rate_limiters() -> None:
    """Clear all process-wide singleton provider rate limiters."""
    with _PROVIDER_RATE_LIMITERS_LOCK:
        _PROVIDER_RATE_LIMITERS.clear()
