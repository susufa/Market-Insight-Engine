"""
src/core/executors.py
~~~~~~~~~~~~~~~~~~~~~
Lifecycle-managed bounded `ThreadPoolExecutor` registry separating storage I/O
work (`io_executor`) from CPU-bound analytical/indicator computation (`compute_executor`),
driven directly by `Settings.max_worker_threads` and active I/O profile (`v0.9.2`).
"""

from __future__ import annotations

import asyncio
import functools
import os
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Literal, TypeVar

from config.settings import Settings, get_settings
from core.metrics import get_metrics_registry

T = TypeVar("T")


def resolve_io_worker_count(
    settings: Settings | None = None,
    effective_io_profile: Literal["hdd", "ssd"] | None = None,
) -> int:
    """
    Compute bounded thread count for storage I/O offloads:
    - Honors `settings.max_worker_threads` when > 0 (clamped `[1, 16]`)
    - Defaults to auto-sized CPU budget when `max_worker_threads == 0`
    - Conservatively caps HDD mode at `min(count, 2)` to avoid random-seek thrashing
    """
    cfg = settings or get_settings()
    raw = int(getattr(cfg, "max_worker_threads", 4) or 0)
    base = raw if raw > 0 else min(8, max(2, os.cpu_count() or 4))
    profile = effective_io_profile or cfg.effective_storage_io_profile
    if profile == "hdd":
        return max(1, min(base, 2))
    return max(1, min(base, 16))


def resolve_cpu_budget_ratio(settings: Settings | None = None) -> float:
    """Return normalized CPU budget fraction `[0.1, 1.0]` from `settings.max_cpu_percent`."""
    cfg = settings or get_settings()
    pct = float(getattr(cfg, "max_cpu_percent", 75.0) or 75.0)
    return max(0.1, min(1.0, pct / 100.0))


def compute_cpu_throttle_sleep_seconds(settings: Settings | None = None) -> float:
    """Compute cooperative inter-batch throttle sleep driven by `max_cpu_percent`."""
    ratio = resolve_cpu_budget_ratio(settings)
    if ratio >= 0.95:
        return 0.0
    return round((1.0 - ratio) * 0.28, 4)


def resolve_compute_worker_count(settings: Settings | None = None) -> int:
    """Compute bounded thread count `[1, 16]` scaled by `max_worker_threads` & `max_cpu_percent`."""
    cfg = settings or get_settings()
    raw = int(getattr(cfg, "max_worker_threads", 4) or 0)
    base = raw if raw > 0 else min(8, max(2, os.cpu_count() or 4))
    ratio = resolve_cpu_budget_ratio(cfg)
    scaled = max(1, int(round(base * ratio)))
    return max(1, min(scaled, 16))


def resolve_inference_worker_count(settings: Settings | None = None) -> int:
    """Compute bounded thread count `[1, 8]` for online inference scaled by `max_cpu_percent`."""
    cfg = settings or get_settings()
    raw = int(getattr(cfg, "max_worker_threads", 4) or 0)
    base = raw if raw > 0 else min(6, max(2, os.cpu_count() or 4))
    ratio = resolve_cpu_budget_ratio(cfg)
    scaled = max(1, int(round(base * ratio)))
    return max(1, min(scaled, 8))


def resolve_training_worker_count(settings: Settings | None = None) -> int:
    """Compute bounded thread count `[1, 4]` for training scaled by `max_cpu_percent`."""
    cfg = settings or get_settings()
    ml_conc = int(getattr(cfg, "ml_max_concurrent_training", 1) or 1)
    ratio = resolve_cpu_budget_ratio(cfg)
    scaled = max(1, int(round(ml_conc * ratio)))
    return max(1, min(4, scaled))


class RuntimeExecutors:
    """
    Bounded `io_executor`, `compute_executor`, `inference_executor`, & `training_executor`
    managed alongside FastAPI lifespan (`v0.9.4` physically isolates training & inference).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._io_executor: ThreadPoolExecutor | None = None
        self._compute_executor: ThreadPoolExecutor | None = None
        self._inference_executor: ThreadPoolExecutor | None = None
        self._training_executor: ThreadPoolExecutor | None = None
        self._io_workers: int = 0
        self._compute_workers: int = 0
        self._inference_workers: int = 0
        self._training_workers: int = 0
        self._pending: dict[str, int] = {
            "io": 0,
            "compute": 0,
            "inference": 0,
            "training": 0,
        }

    def ensure_initialized(
        self,
        settings: Settings | None = None,
        *,
        effective_io_profile: Literal["hdd", "ssd"] | None = None,
    ) -> tuple[ThreadPoolExecutor, ThreadPoolExecutor]:
        cfg = settings or get_settings()
        target_io = resolve_io_worker_count(cfg, effective_io_profile=effective_io_profile)
        target_compute = resolve_compute_worker_count(cfg)
        target_infer = resolve_inference_worker_count(cfg)
        target_train = resolve_training_worker_count(cfg)
        with self._lock:
            if self._io_executor is None:
                self._io_workers = target_io
                self._io_executor = ThreadPoolExecutor(
                    max_workers=target_io,
                    thread_name_prefix="mie-io",
                )
            if self._compute_executor is None:
                self._compute_workers = target_compute
                self._compute_executor = ThreadPoolExecutor(
                    max_workers=target_compute,
                    thread_name_prefix="mie-cpu",
                )
            if self._inference_executor is None:
                self._inference_workers = target_infer
                self._inference_executor = ThreadPoolExecutor(
                    max_workers=target_infer,
                    thread_name_prefix="mie-infer",
                )
            if self._training_executor is None:
                self._training_workers = target_train
                self._training_executor = ThreadPoolExecutor(
                    max_workers=target_train,
                    thread_name_prefix="mie-train",
                )
            return self._io_executor, self._compute_executor

    @property
    def io_executor(self) -> ThreadPoolExecutor:
        io_exec, _ = self.ensure_initialized()
        return io_exec

    @property
    def compute_executor(self) -> ThreadPoolExecutor:
        _, comp_exec = self.ensure_initialized()
        return comp_exec

    @property
    def inference_executor(self) -> ThreadPoolExecutor:
        self.ensure_initialized()
        assert self._inference_executor is not None
        return self._inference_executor

    @property
    def training_executor(self) -> ThreadPoolExecutor:
        self.ensure_initialized()
        assert self._training_executor is not None
        return self._training_executor

    def track_pending(self, bucket: str, delta: int) -> None:
        with self._lock:
            nxt = max(0, int(self._pending.get(bucket, 0)) + delta)
            self._pending[bucket] = nxt
        get_metrics_registry().set_gauge(f"executor.{bucket}_pending", float(nxt))

    @property
    def stats(self) -> dict[str, int | bool]:
        with self._lock:
            return {
                "io_initialized": self._io_executor is not None,
                "compute_initialized": self._compute_executor is not None,
                "inference_initialized": self._inference_executor is not None,
                "training_initialized": self._training_executor is not None,
                "io_max_workers": self._io_workers,
                "compute_max_workers": self._compute_workers,
                "inference_max_workers": self._inference_workers,
                "training_max_workers": self._training_workers,
                "io_pending": self._pending["io"],
                "compute_pending": self._pending["compute"],
                "inference_pending": self._pending["inference"],
                "training_pending": self._pending["training"],
            }

    def shutdown(self, *, wait: bool = True, cancel_futures: bool = False) -> None:
        """Gracefully drain pending tasks and tear down all four thread pools cleanly."""
        with self._lock:
            io_exec = self._io_executor
            comp_exec = self._compute_executor
            infer_exec = self._inference_executor
            train_exec = self._training_executor
            self._io_executor = None
            self._compute_executor = None
            self._inference_executor = None
            self._training_executor = None
            self._io_workers = 0
            self._compute_workers = 0
            self._inference_workers = 0
            self._training_workers = 0
        for pool in (io_exec, comp_exec, infer_exec, train_exec):
            if pool is not None:
                pool.shutdown(wait=wait, cancel_futures=cancel_futures)


_RUNTIME_EXECUTORS = RuntimeExecutors()


def get_runtime_executors() -> RuntimeExecutors:
    """Return process-wide lifecycle-managed executor registry."""
    return _RUNTIME_EXECUTORS


async def _run_tracked(
    bucket: str,
    pool: ThreadPoolExecutor,
    fn: Callable[..., T],
    *args: Any,
    **kwargs: Any,
) -> T:
    loop = asyncio.get_running_loop()
    call = functools.partial(fn, *args, **kwargs) if (args or kwargs) else fn
    _RUNTIME_EXECUTORS.track_pending(bucket, 1)
    try:
        return await loop.run_in_executor(pool, call)
    finally:
        _RUNTIME_EXECUTORS.track_pending(bucket, -1)


async def run_in_io_executor(
    fn: Callable[..., T],
    *args: Any,
    executor: ThreadPoolExecutor | None = None,
    **kwargs: Any,
) -> T:
    """Execute blocking storage/file I/O inside bounded `io_executor`."""
    pool = executor or _RUNTIME_EXECUTORS.io_executor
    return await _run_tracked("io", pool, fn, *args, **kwargs)


async def run_in_compute_executor(
    fn: Callable[..., T],
    *args: Any,
    executor: ThreadPoolExecutor | None = None,
    **kwargs: Any,
) -> T:
    """Execute CPU-bound computations inside bounded `compute_executor`."""
    pool = executor or _RUNTIME_EXECUTORS.compute_executor
    return await _run_tracked("compute", pool, fn, *args, **kwargs)


async def run_in_inference_executor(
    fn: Callable[..., T],
    *args: Any,
    executor: ThreadPoolExecutor | None = None,
    **kwargs: Any,
) -> T:
    """Execute low-latency online inference inside isolated `inference_executor`."""
    pool = executor or _RUNTIME_EXECUTORS.inference_executor
    return await _run_tracked("inference", pool, fn, *args, **kwargs)


async def run_in_training_executor(
    fn: Callable[..., T],
    *args: Any,
    executor: ThreadPoolExecutor | None = None,
    **kwargs: Any,
) -> T:
    """Execute heavy training / Walk-Forward jobs inside isolated `training_executor`."""
    pool = executor or _RUNTIME_EXECUTORS.training_executor
    return await _run_tracked("training", pool, fn, *args, **kwargs)
