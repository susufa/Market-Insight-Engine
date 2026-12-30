"""Bounded asynchronous gzip raw payload archive queue extracted from `acquisition.service`."""

from __future__ import annotations

import contextlib
import gzip
import logging
import queue
import threading
import time
from pathlib import Path

from config import get_settings

logger = logging.getLogger("AcquisitionService")


class AsyncRawArchiveQueue:
    """
    Bounded asynchronous gzip archival writer (`v0.9.10`).

    Offloads raw payload compression & disk writes off the acquisition hot path,
    supports graceful `flush()` drain on shutdown, and applies non-blocking
    backpressure (counting dropped archives) whenever the bounded queue is full.
    """

    def __init__(self, max_size: int = 256) -> None:
        self._queue: queue.Queue[tuple[Path, str] | None] = queue.Queue(
            maxsize=max(4, int(max_size))
        )
        self._lock = threading.Lock()
        self._drained_cond = threading.Condition(self._lock)
        self._worker: threading.Thread | None = None
        self.written_count: int = 0
        self.dropped_count: int = 0
        self.error_count: int = 0

    def _ensure_worker_locked(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            return
        self._worker = threading.Thread(
            target=self._run_loop,
            name="mie-raw-archive-writer",
            daemon=True,
        )
        self._worker.start()

    def _run_loop(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is None:
                    return
                gz_file, payload_text = item
                gz_file.parent.mkdir(parents=True, exist_ok=True)
                with gzip.open(gz_file, "wt", encoding="utf-8") as gz:
                    gz.write(payload_text)
                with self._lock:
                    self.written_count += 1
            except Exception as gz_err:
                with self._lock:
                    self.error_count += 1
                logger.warning("Could not persist compressed raw payload: %s", gz_err)
            finally:
                self._queue.task_done()
                if self._queue.unfinished_tasks == 0:
                    with self._drained_cond:
                        self._drained_cond.notify_all()

    def enqueue(self, gz_file: Path, payload_text: str) -> bool:
        with self._lock:
            self._ensure_worker_locked()
        try:
            self._queue.put_nowait((gz_file, payload_text))
            return True
        except queue.Full:
            with self._lock:
                self.dropped_count += 1
            logger.warning("Raw archive queue full; dropping archive for %s", gz_file.name)
            return False

    def flush(self, timeout_seconds: float = 10.0) -> bool:
        """Wait using a Condition variable until all queued archives finish persisting."""
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        with self._drained_cond:
            while self._queue.unfinished_tasks > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._drained_cond.wait(timeout=remaining)
            return True

    def shutdown(self, timeout_seconds: float = 5.0) -> bool:
        """Flush pending archives, enqueue None sentinel, and join background worker."""
        drained = self.flush(timeout_seconds=timeout_seconds)
        with self._lock:
            worker = self._worker
        if worker is not None and worker.is_alive():
            with contextlib.suppress(queue.Full):
                self._queue.put(None, timeout=max(0.1, min(1.0, float(timeout_seconds))))
            worker.join(timeout=max(0.1, float(timeout_seconds)))
        with self._lock:
            if self._worker is not None and not self._worker.is_alive():
                self._worker = None
        return drained


_RAW_ARCHIVE_QUEUE: AsyncRawArchiveQueue | None = None


def get_raw_archive_queue() -> AsyncRawArchiveQueue:
    global _RAW_ARCHIVE_QUEUE
    if _RAW_ARCHIVE_QUEUE is None:
        max_sz = int(getattr(get_settings(), "storage_raw_archive_queue_max_size", 256) or 256)
        _RAW_ARCHIVE_QUEUE = AsyncRawArchiveQueue(max_size=max_sz)
    return _RAW_ARCHIVE_QUEUE


def shutdown_raw_archive_queue(timeout_seconds: float = 5.0) -> bool:
    """Gracefully drain and stop the global `AsyncRawArchiveQueue` worker thread."""
    global _RAW_ARCHIVE_QUEUE
    q = _RAW_ARCHIVE_QUEUE
    if q is None:
        return True
    drained = q.shutdown(timeout_seconds=timeout_seconds)
    _RAW_ARCHIVE_QUEUE = None
    return drained



__all__ = ["AsyncRawArchiveQueue", "get_raw_archive_queue", "shutdown_raw_archive_queue"]
