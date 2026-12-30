"""
API-layer sliding-window rate limiting and auth failure throttling (SEC-03).

Note on deployment architecture:
This limiter maintains in-memory sliding-window deques per worker process
(attached to `app.state.rate_limiter`). It provides strict local/single-worker
abuse protection without external Redis dependencies; a multi-worker deployment
should front the API with a shared rate-limit store or reverse proxy.
"""

from __future__ import annotations

import ipaddress
import logging
import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable

from fastapi import HTTPException, Request, status

from config.settings import Settings, get_settings

logger = logging.getLogger("api.rate_limit")


class SlidingWindowRateLimiter:
    """Thread-safe bounded in-memory sliding-window rate limiter keyed by (bucket, client_ip)."""

    def __init__(
        self,
        time_fn: Callable[[], float] | None = None,
        *,
        max_keys: int = 10_000,
    ) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be >= 1")
        self._time_fn = time_fn or time.monotonic
        self._max_keys = max_keys
        self._lock = threading.Lock()
        self._hits: dict[tuple[str, str], deque[float]] = {}

    def _prune(self, dq: deque[float], cutoff: float) -> None:
        while dq and dq[0] <= cutoff:
            dq.popleft()

    def _prune_and_evict_locked(self, cutoff: float) -> None:
        """Drop expired/empty keys first, then evict least-recently-active keys if still full."""
        stale_keys: list[tuple[str, str]] = []
        for k, dq in self._hits.items():
            self._prune(dq, cutoff)
            if not dq:
                stale_keys.append(k)
        for k in stale_keys:
            self._hits.pop(k, None)

        while len(self._hits) >= self._max_keys:
            oldest_key = min(
                self._hits,
                key=lambda k: self._hits[k][-1] if self._hits[k] else float("-inf"),
            )
            self._hits.pop(oldest_key, None)

    @property
    def active_key_count(self) -> int:
        with self._lock:
            return len(self._hits)

    def check_and_consume(
        self,
        bucket: str,
        client_id: str,
        *,
        limit: int,
        window_seconds: int,
    ) -> tuple[bool, int, int]:
        """
        Check quota for `(bucket, client_id)` and consume one slot if allowed.

        Returns `(allowed, remaining, retry_after_seconds)`.
        """
        now = self._time_fn()
        cutoff = now - window_seconds
        key = (bucket, client_id)

        with self._lock:
            dq = self._hits.get(key)
            if dq is not None:
                self._prune(dq, cutoff)
                if not dq:
                    self._hits.pop(key, None)
                    dq = None

            if dq is not None and len(dq) >= limit:
                oldest = dq[0]
                retry_after = max(1, math.ceil((oldest + window_seconds) - now))
                return False, 0, retry_after

            if dq is None:
                if len(self._hits) >= self._max_keys:
                    self._prune_and_evict_locked(cutoff)
                dq = deque()
                self._hits[key] = dq

            dq.append(now)
            remaining = max(0, limit - len(dq))
            return True, remaining, 0

    def is_blocked(
        self,
        bucket: str,
        client_id: str,
        *,
        limit: int,
        window_seconds: int,
    ) -> tuple[bool, int]:
        """Inspect whether `(bucket, client_id)` has exhausted quota without consuming."""
        now = self._time_fn()
        cutoff = now - window_seconds
        key = (bucket, client_id)
        with self._lock:
            dq = self._hits.get(key)
            if dq is None:
                return False, 0
            self._prune(dq, cutoff)
            if not dq:
                self._hits.pop(key, None)
                return False, 0
            if len(dq) >= limit:
                retry_after = max(1, math.ceil((dq[0] + window_seconds) - now))
                return True, retry_after
            return False, 0

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


_DEFAULT_LIMITER = SlidingWindowRateLimiter()


def get_limiter_for_request(request: Request) -> SlidingWindowRateLimiter:
    limiter = getattr(request.app.state, "rate_limiter", None)
    if isinstance(limiter, SlidingWindowRateLimiter):
        return limiter
    return _DEFAULT_LIMITER


def _parse_valid_ip(candidate: str) -> str | None:
    """Return canonical IP string if `candidate` is a valid IPv4/IPv6 address, else None."""
    cleaned = candidate.strip()
    if not cleaned:
        return None
    try:
        return str(ipaddress.ip_address(cleaned))
    except ValueError:
        return None


def _is_trusted_proxy(ip_str: str, trusted_entries: list[str]) -> bool:
    """Match direct peer or forwarded hop against exact IPs or CIDRs in trusted_proxies."""
    cleaned = ip_str.strip()
    if not cleaned:
        return False
    try:
        addr = ipaddress.ip_address(cleaned)
    except ValueError:
        return any(entry.strip() == cleaned for entry in trusted_entries)

    for raw_entry in trusted_entries:
        entry = raw_entry.strip()
        if not entry:
            continue
        try:
            if "/" in entry:
                if addr in ipaddress.ip_network(entry, strict=False):
                    return True
            elif addr == ipaddress.ip_address(entry):
                return True
        except ValueError:
            continue
    return False


def extract_client_ip(request: Request, settings: Settings | None = None) -> str:
    """
    Determine client identity from direct peer address and trusted proxy chain.

    Only parses `X-Forwarded-For` when the direct TCP peer matches
    `settings.trusted_proxies`, traversing right-to-left to skip trusted proxies
    and prevent leftmost-IP spoofing bypasses.
    """
    cfg = settings or get_settings()
    peer_host = request.client.host if request.client and request.client.host else "unknown"
    if not (cfg.trusted_proxies and _is_trusted_proxy(peer_host, cfg.trusted_proxies)):
        return peer_host

    xff = request.headers.get("x-forwarded-for", "")
    if not xff:
        return peer_host

    hops = [part.strip() for part in xff.split(",") if part.strip()]
    if not hops:
        return peer_host

    leftmost_trusted: str | None = None
    for raw_hop in reversed(hops):
        parsed_hop = _parse_valid_ip(raw_hop)
        if parsed_hop is None:
            return leftmost_trusted or peer_host
        if _is_trusted_proxy(parsed_hop, cfg.trusted_proxies):
            leftmost_trusted = parsed_hop
            continue
        return parsed_hop

    return leftmost_trusted or peer_host


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def is_local_loopback_request(
    request: Request,
    client_ip: str,
    settings: Settings,
) -> bool:
    """
    Return True only for genuine local loopback peers (desktop/browser on this host).

    Excludes synthetic test peers (e.g. Starlette `testclient`) and proxied external clients
    unless explicitly requested otherwise, preserving all security rate-limit assertions.
    """
    if os.getenv("MIE_ENFORCE_LOOPBACK_RATE_LIMIT", "").strip().lower() in ("1", "true", "yes"):
        return False
    peer_host = (
        request.client.host.strip().lower()
        if request.client and request.client.host
        else ""
    )
    norm_client = client_ip.strip().lower()
    if peer_host not in _LOOPBACK_HOSTS or norm_client not in _LOOPBACK_HOSTS:
        return False
    if settings.trusted_proxies and _is_trusted_proxy(peer_host, settings.trusted_proxies):
        return norm_client in _LOOPBACK_HOSTS
    return True


def _should_bypass_loopback_bucket(
    request: Request, bucket: str, client_ip: str, settings: Settings
) -> bool:
    """Bypass local sliding-window rate limiting for genuine local loopback requests.

    Remote peers, `auth_fail` lockout, and `MIE_ENFORCE_LOOPBACK_RATE_LIMIT=1`
    remain strictly enforced.
    """
    _ = bucket
    return is_local_loopback_request(request, client_ip, settings)


def enforce_rate_limit(
    request: Request,
    bucket: str,
    max_requests: int,
    *,
    window_seconds: int | None = None,
) -> None:
    """Apply sliding-window limit and raise HTTP 429 with `Retry-After` if exceeded."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return

    effective_window = (
        settings.rate_limit_window_seconds if window_seconds is None else window_seconds
    )
    client_ip = extract_client_ip(request, settings)
    if _should_bypass_loopback_bucket(request, bucket, client_ip, settings):
        return
    limiter = get_limiter_for_request(request)
    allowed, _remaining, retry_after = limiter.check_and_consume(
        bucket=bucket,
        client_id=client_ip,
        limit=max_requests,
        window_seconds=effective_window,
    )
    if not allowed:
        logger.warning(
            "Rate limit exceeded: bucket=%s client=%s path=%s limit=%d window=%ds",
            bucket,
            client_ip,
            request.url.path,
            max_requests,
            effective_window,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"Prediction cooldown active. Please retry in {retry_after}s."
                if bucket == "prediction"
                else "Rate limit exceeded. Please retry later."
            ),
            headers={"Retry-After": str(retry_after)},
        )


def rate_limit_read(request: Request) -> None:
    enforce_rate_limit(request, "read", get_settings().rate_limit_read_max)


def rate_limit_heavy(request: Request) -> None:
    enforce_rate_limit(request, "heavy", get_settings().rate_limit_heavy_max)


def rate_limit_write(request: Request) -> None:
    enforce_rate_limit(request, "write", get_settings().rate_limit_write_max)


def rate_limit_prediction(request: Request) -> None:
    """Enforce global per-client cooldown across prediction compute endpoints."""
    cooldown = get_settings().rate_limit_prediction_cooldown_seconds
    enforce_rate_limit(request, "prediction", 1, window_seconds=cooldown)


def enforce_auth_failure_not_locked(request: Request) -> None:
    """Reject further auth attempts with HTTP 429 once auth-failure threshold is hit."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    client_ip = extract_client_ip(request, settings)
    limiter = get_limiter_for_request(request)
    blocked, retry_after = limiter.is_blocked(
        bucket="auth_fail",
        client_id=client_ip,
        limit=settings.rate_limit_auth_fail_max,
        window_seconds=settings.rate_limit_window_seconds,
    )
    if blocked:
        logger.warning("Auth attempt blocked by rate limiter for client=%s", client_ip)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed authentication attempts. Please retry later.",
            headers={"Retry-After": str(retry_after)},
        )


def record_auth_failure(request: Request) -> None:
    """Consume an auth-failure slot; raise HTTP 429 if failure threshold reached."""
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    client_ip = extract_client_ip(request, settings)
    limiter = get_limiter_for_request(request)
    allowed, _rem, retry_after = limiter.check_and_consume(
        bucket="auth_fail",
        client_id=client_ip,
        limit=settings.rate_limit_auth_fail_max,
        window_seconds=settings.rate_limit_window_seconds,
    )
    if not allowed:
        logger.warning("Auth failure lockout triggered for client=%s", client_ip)
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many failed authentication attempts. Please retry later.",
            headers={"Retry-After": str(retry_after)},
        )
