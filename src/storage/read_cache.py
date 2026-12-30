"""
storage/read_cache.py
~~~~~~~~~~~~~~~~~~~~~
Thread-safe short-TTL in-memory metadata read cache with strict write invalidation.

Designed for mechanical HDD optimization so repeated opens/refreshes of historical
acquisition tasks, system overview, and storage statistics serve in <5ms without
redundant SQLite scans or Parquet directory walks, while any mutation immediately
invalidates affected cache namespaces.
"""

from __future__ import annotations

import copy
import threading
import time
from typing import Any

from cachetools import TTLCache

CACHE_PREFIX_TASKS = "tasks:"
CACHE_PREFIX_OVERVIEW = "overview:"
CACHE_PREFIX_STORAGE = "storage:"


class ShortTTLCache:
    """Thread-safe short-lived TTL cache with prefix invalidation and defensive copies."""

    def __init__(self, default_ttl: float = 30.0, max_entries: int = 256) -> None:
        self.default_ttl = max(0.0, float(default_ttl))
        self.max_entries = max(16, int(max_entries))
        self._lock = threading.RLock()
        self._entries: dict[str, tuple[float, Any]] = {}
        self._hits = 0
        self._misses = 0
        self._invalidations = 0

    def get_entry(self, key: str) -> tuple[bool, Any]:
        """Return `(True, copied_value)` on hit within TTL, or `(False, None)` on miss."""
        now = time.monotonic()
        with self._lock:
            record = self._entries.get(key)
            if record is None:
                self._misses += 1
                return False, None
            expires_at, value = record
            if now >= expires_at:
                self._entries.pop(key, None)
                self._misses += 1
                return False, None
            self._hits += 1
            return True, copy.deepcopy(value)

    def get(self, key: str, default: Any = None) -> Any:
        """Return cached value on hit, otherwise `default`."""
        hit, value = self.get_entry(key)
        return value if hit else default

    def set(self, key: str, value: Any, ttl: float | None = None) -> None:
        """Store a defensive copy under `key` with the configured TTL."""
        effective_ttl = self.default_ttl if ttl is None else max(0.0, float(ttl))
        if effective_ttl <= 0.0:
            self.invalidate(key)
            return
        now = time.monotonic()
        expires_at = now + effective_ttl
        stored = copy.deepcopy(value)
        with self._lock:
            self._evict_expired_locked(now)
            if key not in self._entries and len(self._entries) >= self.max_entries:
                oldest_key = min(self._entries.items(), key=lambda item: item[1][0])[0]
                self._entries.pop(oldest_key, None)
            self._entries[key] = (expires_at, stored)

    def invalidate(self, key: str) -> int:
        """Remove a single exact cache key; return 1 if removed else 0."""
        with self._lock:
            removed = 1 if self._entries.pop(key, None) is not None else 0
            self._invalidations += removed
            return removed

    def invalidate_prefix(self, prefix: str) -> int:
        """Remove all keys matching `prefix`; return number of evicted keys."""
        with self._lock:
            victim_keys = [k for k in self._entries if k.startswith(prefix)]
            for key in victim_keys:
                self._entries.pop(key, None)
            self._invalidations += len(victim_keys)
            return len(victim_keys)

    def clear(self) -> int:
        """Clear all cached entries and return number of removed entries."""
        with self._lock:
            count = len(self._entries)
            self._entries.clear()
            self._invalidations += count
            return count

    def invalidate_all(self) -> int:
        """Clear all cached entries (alias of `clear()`) and return evicted count."""
        return self.clear()

    def stats(self) -> dict[str, int | float]:
        """Return cache telemetry counters."""
        now = time.monotonic()
        with self._lock:
            self._evict_expired_locked(now)
            return {
                "hits": self._hits,
                "misses": self._misses,
                "invalidations": self._invalidations,
                "size": len(self._entries),
                "default_ttl": self.default_ttl,
            }

    def _evict_expired_locked(self, now: float) -> None:
        expired = [k for k, (expires_at, _) in self._entries.items() if now >= expires_at]
        for key in expired:
            self._entries.pop(key, None)


class EpochMaterializedCache:
    """
    Unified materialized read-through cache invalidated monotonically by `(write_epoch, scope, key)`
    and bounded directly by `Settings.cache_max_size` and `Settings.cache_ttl_seconds` (`v0.9.2`).
    """

    def __init__(self, *, maxsize: int = 256, ttl_seconds: int = 300) -> None:
        self.maxsize = max(16, int(maxsize))
        self.ttl_seconds = max(0, int(ttl_seconds))
        self._lock = threading.RLock()
        self._cache: TTLCache[tuple[int, str, str], Any] = TTLCache(
            maxsize=self.maxsize,
            ttl=float(max(1, self.ttl_seconds)) if self.ttl_seconds > 0 else 0.001,
        )
        self._hits = 0
        self._misses = 0

    def get(self, epoch: int, scope: str, key: str) -> tuple[bool, Any]:
        if self.ttl_seconds <= 0:
            return False, None
        from core.metrics import get_metrics_registry  # noqa: PLC0415

        full_key = (int(epoch), scope, key)
        with self._lock:
            if full_key not in self._cache:
                self._misses += 1
                get_metrics_registry().inc_counter("cache.epoch_misses", 1)
                return False, None
            val = self._cache[full_key]
            self._hits += 1
            get_metrics_registry().inc_counter("cache.epoch_hits", 1)
            return True, copy.deepcopy(val)

    def set(self, epoch: int, scope: str, key: str, value: Any) -> None:
        if self.ttl_seconds <= 0:
            return
        full_key = (int(epoch), scope, key)
        with self._lock:
            stale = [k for k in self._cache if k[0] < int(epoch)]
            for k in stale:
                self._cache.pop(k, None)
            self._cache[full_key] = copy.deepcopy(value)

    def clear(self) -> int:
        with self._lock:
            count = len(self._cache)
            self._cache.clear()
            return count

    def invalidate_scope(self, scope: str) -> int:
        with self._lock:
            keys = [k for k in self._cache if k[1] == scope]
            for k in keys:
                self._cache.pop(k, None)
            return len(keys)

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {
                "size": len(self._cache),
                "maxsize": self.maxsize,
                "ttl_seconds": self.ttl_seconds,
                "hits": self._hits,
                "misses": self._misses,
            }
