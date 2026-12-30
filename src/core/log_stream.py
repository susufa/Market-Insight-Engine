"""
src/core/log_stream.py
~~~~~~~~~~~~~~~~~~~~~~
Centralized log sanitization, daily rotating `logs/mie_YYYYMMDD.log` persistence,
thread-safe 2000-entry ring buffer, and non-blocking multi-subscriber SSE hub.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import re
import threading
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from core.security import (
    clear_registered_secrets,
    list_registered_secrets,
    register_sensitive_secret,
    unregister_sensitive_secret,
)

LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
LogModule = Literal["acquisition", "storage", "api", "system"]

__all__ = [
    "DailySanitizedFileHandler",
    "LogEntry",
    "LogLevel",
    "LogModule",
    "LogStreamBuffer",
    "RingBufferLogHandler",
    "classify_log_module",
    "clear_registered_secrets",
    "get_log_buffer",
    "read_recent_log_file_tail",
    "register_sensitive_secret",
    "sanitize_log_text",
    "unregister_sensitive_secret",
]

_BEARER_TOKEN_RE = re.compile(
    r"(?i)(Authorization\s*:\s*Bearer\s+|Bearer\s+)([A-Za-z0-9._~+/=-]{4,})"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b("
    r"MIE_API_TOKEN|MIE_FINNHUB_API_KEY|MIE_ALPHAVANTAGE_API_KEY|MIE_MARKETAUX_API_KEY|"
    r"MIE_LLM_API_KEY|MIE_LLM_FALLBACK_API_KEY|"
    r"tushare_token|api_token|access_token|refresh_token|apikey|"
    r"api_key|secret_key|x-finnhub-token|x-api-key|password|passwd|secret|token|authorization"
    r")\b(\s*[:=]\s*)([\"']?)([^\s,;&\"']+)\3"
)
_PREF_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_-])("
    r"sk-(?:proj-|live-|ant-)?[A-Za-z0-9_-]{8,}|"
    r"AIza[A-Za-z0-9_-]{16,}"
    r")(?![A-Za-z0-9_-])"
)
_WIN_USER_PATH_RE = re.compile(r"([A-Za-z]:\\Users\\)([^\\/\s'\",;\]\)]+)", re.IGNORECASE)
_UNIX_USER_PATH_RE = re.compile(r"(/(?:Users|home)/)([^/\s'\",;\]\)]+)")
_DAILY_LOG_FILE_RE = re.compile(r"^mie_(\d{8})\.log$")


def sanitize_log_text(text: str) -> str:
    """
    Scrub registered dynamic secrets, Bearer tokens, cloud API keys (`sk-...`, `AIza...`),
    environment/API credentials, and local OS username paths.
    Always replaces credentials with `***REDACTED***` and local user segments with `***`.
    """
    if not text:
        return ""
    scrubbed = str(text)
    for sec in list_registered_secrets():
        if sec in scrubbed:
            scrubbed = scrubbed.replace(sec, "***REDACTED***")
    scrubbed = _BEARER_TOKEN_RE.sub(r"\1***REDACTED***", scrubbed)
    scrubbed = _KV_SECRET_RE.sub(r"\1\2\3***REDACTED***\3", scrubbed)
    scrubbed = _PREF_KEY_RE.sub("***REDACTED***", scrubbed)
    scrubbed = _WIN_USER_PATH_RE.sub(r"\1***", scrubbed)
    scrubbed = _UNIX_USER_PATH_RE.sub(r"\1***", scrubbed)
    return scrubbed


def classify_log_module(logger_name: str) -> LogModule:
    """Map an arbitrary Python logger name into one of four UI module buckets."""
    lower = logger_name.lower()
    if any(
        kw in lower
        for kw in (
            "acquisition",
            "akshare",
            "baostock",
            "normalizer",
            "provider",
            "taskmanager",
            "news",
        )
    ):
        return "acquisition"
    if any(
        kw in lower
        for kw in ("storage", "parquet", "duckdb", "sqlite", "writequeue", "write_queue")
    ):
        return "storage"
    if any(
        kw in lower
        for kw in ("api", "uvicorn", "fastapi", "auth", "rate_limit", "starlette", "httpx", "llm")
    ):
        return "api"
    return "system"


def _normalize_level(level_name: str) -> LogLevel:
    upper = level_name.upper().strip()
    if upper in ("ERROR", "CRITICAL", "FATAL"):
        return "ERROR"
    if upper in ("WARN", "WARNING"):
        return "WARNING"
    if upper == "DEBUG":
        return "DEBUG"
    return "INFO"


@dataclass(frozen=True, slots=True)
class LogEntry:
    """Structured, pre-sanitized log record stored in the ring buffer."""

    id: int
    ts: str
    level: LogLevel
    module: LogModule
    logger: str
    message: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "ts": self.ts,
            "level": self.level,
            "module": self.module,
            "logger": self.logger,
            "message": self.message,
        }


def _enqueue_drop_oldest(queue: asyncio.Queue[LogEntry], entry: LogEntry) -> None:
    """Non-blocking put inside subscriber event loop, dropping oldest entry if congested."""
    if queue.full():
        with contextlib.suppress(asyncio.QueueEmpty):
            queue.get_nowait()
    with contextlib.suppress(asyncio.QueueFull):
        queue.put_nowait(entry)


class LogStreamBuffer:
    """
    Thread-safe bounded ring buffer (`maxlen=2000`) with real-time bounded-queue
    SSE pub/sub fan-out across concurrent browser/desktop clients.
    """

    def __init__(self, maxlen: int = 2000, subscriber_queue_size: int = 512) -> None:
        self._maxlen = max(10, maxlen)
        self._subscriber_queue_size = max(16, subscriber_queue_size)
        self._lock = threading.RLock()
        self._entries: deque[LogEntry] = deque(maxlen=self._maxlen)
        self._next_id = 1
        self._next_sub_id = 1
        self._subscribers: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Queue[LogEntry]]] = {}

    @property
    def maxlen(self) -> int:
        return self._maxlen

    def clear(self) -> None:
        """Clear buffered entries (primarily for isolated tests)."""
        with self._lock:
            self._entries.clear()

    def append_record(
        self,
        *,
        level: str,
        logger_name: str,
        message: str,
        ts: str | None = None,
    ) -> LogEntry:
        """Sanitize, store, and fan-out a log record without blocking caller threads."""
        clean_msg = sanitize_log_text(message)
        clean_logger = sanitize_log_text(logger_name or "root")
        entry_ts = ts or datetime.now(UTC).isoformat()
        norm_level = _normalize_level(level)
        module = classify_log_module(clean_logger)

        with self._lock:
            entry = LogEntry(
                id=self._next_id,
                ts=entry_ts,
                level=norm_level,
                module=module,
                logger=clean_logger,
                message=clean_msg,
            )
            self._next_id += 1
            self._entries.append(entry)
            subs = list(self._subscribers.values())

        for loop, queue in subs:
            if loop.is_closed():
                continue
            with contextlib.suppress(RuntimeError):
                loop.call_soon_threadsafe(_enqueue_drop_oldest, queue, entry)

        return entry

    def query(
        self,
        *,
        level: str | None = None,
        module: str | None = None,
        q: str | None = None,
        after_id: int | None = None,
        limit: int = 200,
    ) -> dict[str, Any]:
        """Filter buffered logs by level, module, keyword, and cursor `after_id`."""
        capped_limit = max(1, min(int(limit), self._maxlen))
        level_filter = level.upper().strip() if level else "ALL"
        if level_filter == "WARN":
            level_filter = "WARNING"
        module_filter = module.lower().strip() if module else "all"
        needle = sanitize_log_text(q).lower().strip() if q else ""

        with self._lock:
            snapshot = list(self._entries)

        latest_id = snapshot[-1].id if snapshot else 0
        counts: dict[str, int] = {
            "ALL": len(snapshot),
            "DEBUG": 0,
            "INFO": 0,
            "WARNING": 0,
            "ERROR": 0,
        }
        for item in snapshot:
            counts[item.level] = counts.get(item.level, 0) + 1

        filtered: list[dict[str, Any]] = []
        for item in snapshot:
            if after_id is not None and item.id <= after_id:
                continue
            if level_filter != "ALL" and item.level != level_filter:
                continue
            if module_filter != "all" and item.module != module_filter:
                continue
            if needle and (
                needle not in item.message.lower()
                and needle not in item.logger.lower()
                and needle not in item.module.lower()
            ):
                continue
            filtered.append(item.to_dict())

        if len(filtered) > capped_limit:
            filtered = filtered[-capped_limit:]

        return {
            "items": filtered,
            "total": len(filtered),
            "latest_id": latest_id,
            "error_count": counts["ERROR"],
            "counts": counts,
        }

    def subscribe(
        self,
        *,
        tail: int = 100,
    ) -> tuple[int, asyncio.Queue[LogEntry], list[LogEntry]]:
        """Register an async SSE subscriber and return recent history tail atomically."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[LogEntry] = asyncio.Queue(maxsize=self._subscriber_queue_size)
        with self._lock:
            sub_id = self._next_sub_id
            self._next_sub_id += 1
            self._subscribers[sub_id] = (loop, queue)
            history = list(self._entries)[-max(0, min(tail, self._maxlen)) :] if tail > 0 else []
        return sub_id, queue, history

    def unsubscribe(self, sub_id: int) -> None:
        """Detach an SSE subscriber queue."""
        with self._lock:
            self._subscribers.pop(sub_id, None)


_GLOBAL_LOG_BUFFER = LogStreamBuffer(maxlen=2000)


def get_log_buffer() -> LogStreamBuffer:
    """Return the process-wide thread-safe sanitized log buffer singleton."""
    return _GLOBAL_LOG_BUFFER


class RingBufferLogHandler(logging.Handler):
    """Logging handler forwarding sanitized records into the global `LogStreamBuffer`."""

    def __init__(self, buffer: LogStreamBuffer | None = None) -> None:
        super().__init__(level=logging.DEBUG)
        self._buffer = buffer or get_log_buffer()

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record) if self.formatter else record.getMessage()
            ts = datetime.fromtimestamp(record.created, tz=UTC).isoformat()
            self._buffer.append_record(
                level=record.levelname,
                logger_name=record.name,
                message=msg,
                ts=ts,
            )
        except Exception:
            self.handleError(record)


class DailySanitizedFileHandler(logging.Handler):
    """
    Daily rotating file handler writing `mie_YYYYMMDD.log` into `log_dir`
    with forced sanitization and 14-day automatic retention cleanup.
    """

    def __init__(
        self,
        log_dir: Path,
        *,
        retention_days: int = 14,
        level: int = logging.DEBUG,
    ) -> None:
        super().__init__(level=level)
        self.log_dir = Path(log_dir)
        self.retention_days = max(1, int(retention_days))
        self._io_lock = threading.RLock()
        self._current_date: str = ""
        self._stream: Any = None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        self._ensure_stream_for_date(self._today_key())

    @staticmethod
    def _today_key() -> str:
        return datetime.now().strftime("%Y%m%d")

    @property
    def current_file_path(self) -> Path:
        key = self._current_date or self._today_key()
        return self.log_dir / f"mie_{key}.log"

    def _prune_old_logs(self) -> None:
        cutoff = (datetime.now() - timedelta(days=self.retention_days)).strftime("%Y%m%d")
        with contextlib.suppress(OSError):
            for candidate in self.log_dir.iterdir():
                if not candidate.is_file():
                    continue
                match = _DAILY_LOG_FILE_RE.fullmatch(candidate.name)
                if match and match.group(1) < cutoff:
                    with contextlib.suppress(OSError):
                        candidate.unlink()

    def _ensure_stream_for_date(self, date_key: str) -> None:
        if self._stream is not None and self._current_date == date_key:
            return
        if self._stream is not None:
            with contextlib.suppress(Exception):
                self._stream.flush()
            with contextlib.suppress(Exception):
                self._stream.close()
            self._stream = None
        self.log_dir.mkdir(parents=True, exist_ok=True)
        target = self.log_dir / f"mie_{date_key}.log"
        self._stream = target.open("a", encoding="utf-8")
        self._current_date = date_key
        self._prune_old_logs()

    def emit(self, record: logging.LogRecord) -> None:
        with self._io_lock:
            try:
                date_key = self._today_key()
                self._ensure_stream_for_date(date_key)
                rendered = self.format(record) if self.formatter else record.getMessage()
                safe_line = sanitize_log_text(rendered)
                self._stream.write(safe_line + "\n")
                self._stream.flush()
            except Exception:
                self.handleError(record)

    def flush(self) -> None:
        with self._io_lock:
            if self._stream is not None:
                with contextlib.suppress(Exception):
                    self._stream.flush()

    def close(self) -> None:
        with self._io_lock:
            if self._stream is not None:
                with contextlib.suppress(Exception):
                    self._stream.flush()
                with contextlib.suppress(Exception):
                    self._stream.close()
                self._stream = None
        super().close()


_LOG_LINE_RE = re.compile(
    r"^(?P<ts>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:\d{2})?)\s*"
    r"\|\s*(?P<level>[A-Za-z]+)\s*\|\s*(?P<logger>[^|]+?)\s*\|\s*(?P<msg>.*)$"
)


def _read_tail_lines_from_file(
    file_path: Path,
    *,
    max_lines: int = 500,
    chunk_size: int = 32768,
) -> list[str]:
    """Read the last `max_lines` UTF-8 text lines from `file_path` by seeking from EOF in chunks."""
    if max_lines <= 0 or not file_path.is_file():
        return []
    safe_chunk = max(1024, int(chunk_size))
    chunks: list[bytes] = []
    newline_count = 0
    with file_path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        remaining = fh.tell()
        if remaining <= 0:
            return []
        while remaining > 0 and newline_count <= max_lines:
            read_len = min(safe_chunk, remaining)
            remaining -= read_len
            fh.seek(remaining, os.SEEK_SET)
            buf = fh.read(read_len)
            newline_count += buf.count(b"\n")
            chunks.append(buf)
    raw_bytes = b"".join(reversed(chunks))
    text = raw_bytes.decode("utf-8", errors="replace")
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return lines[-max_lines:]


def read_recent_log_file_tail(
    log_dir: Path,
    *,
    level: str | None = None,
    module: str | None = None,
    q: str | None = None,
    after_id: int | None = None,
    limit: int = 200,
    chunk_size: int = 32768,
) -> dict[str, Any]:
    """
    Fast HDD-safe tail query reading only the trailing chunks of the latest `mie_YYYYMMDD.log`.
    Avoids full-file linear scans on multi-megabyte log files.
    """
    capped_limit = max(1, min(int(limit), 2000))
    empty_res: dict[str, Any] = {
        "items": [],
        "total": 0,
        "latest_id": 0,
        "error_count": 0,
        "counts": {"ALL": 0, "DEBUG": 0, "INFO": 0, "WARNING": 0, "ERROR": 0},
    }
    if after_id is not None or not log_dir.is_dir():
        return empty_res

    candidates: list[tuple[str, Path]] = []
    with contextlib.suppress(OSError):
        for p in log_dir.iterdir():
            if not p.is_file():
                continue
            m = _DAILY_LOG_FILE_RE.fullmatch(p.name)
            if m:
                candidates.append((m.group(1), p))
    if not candidates:
        return empty_res

    candidates.sort(key=lambda pair: pair[0], reverse=True)
    _, latest_file = candidates[0]
    raw_lines = _read_tail_lines_from_file(
        latest_file,
        max_lines=max(capped_limit, 500),
        chunk_size=chunk_size,
    )
    if not raw_lines:
        return empty_res

    entries: list[LogEntry] = []
    for idx, line in enumerate(raw_lines, start=1):
        match = _LOG_LINE_RE.match(line)
        if match:
            ts_str = match.group("ts").strip()
            lvl = _normalize_level(match.group("level"))
            lgr = sanitize_log_text(match.group("logger").strip())
            msg = sanitize_log_text(match.group("msg").strip())
        else:
            ts_str = datetime.now(UTC).isoformat()
            lvl = "INFO"
            lgr = "mie.file"
            msg = sanitize_log_text(line.strip())
        entries.append(
            LogEntry(
                id=idx,
                ts=ts_str,
                level=lvl,
                module=classify_log_module(lgr),
                logger=lgr,
                message=msg,
            )
        )

    counts: dict[str, int] = {
        "ALL": len(entries),
        "DEBUG": 0,
        "INFO": 0,
        "WARNING": 0,
        "ERROR": 0,
    }
    for entry in entries:
        counts[entry.level] = counts.get(entry.level, 0) + 1

    level_filter = level.upper().strip() if level else "ALL"
    if level_filter == "WARN":
        level_filter = "WARNING"
    module_filter = module.lower().strip() if module else "all"
    needle = sanitize_log_text(q).lower().strip() if q else ""

    filtered: list[dict[str, Any]] = []
    for entry in entries:
        if level_filter != "ALL" and entry.level != level_filter:
            continue
        if module_filter != "all" and entry.module != module_filter:
            continue
        if needle and (
            needle not in entry.message.lower()
            and needle not in entry.logger.lower()
            and needle not in entry.module.lower()
        ):
            continue
        filtered.append(entry.to_dict())

    if len(filtered) > capped_limit:
        filtered = filtered[-capped_limit:]

    return {
        "items": filtered,
        "total": len(filtered),
        "latest_id": entries[-1].id,
        "error_count": counts["ERROR"],
        "counts": counts,
    }
