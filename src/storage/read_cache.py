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
