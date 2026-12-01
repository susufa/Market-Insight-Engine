"""
Market Insight Engine - Structured Logging Configuration
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Call `configure_logging()` once at application startup.
All subsequent `logging.getLogger(name)` calls inherit this config.
Redacts credentials/Bearer tokens and limits traceback locals across logs.
"""

from __future__ import annotations

import contextlib
import logging
import os
import sys
from pathlib import Path
from typing import Literal

from rich.console import Console
from rich.logging import RichHandler

from core.log_stream import (
    DailySanitizedFileHandler,
    RingBufferLogHandler,
    sanitize_log_text,
)

_MANAGED_HANDLERS: list[logging.Handler] = []
_STREAM_HANDLER: RingBufferLogHandler | None = None


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs credentials, Bearer tokens, and user paths from logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = sanitize_log_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            elif isinstance(record.msg, str):
                record.msg = sanitize_log_text(record.msg)
        except Exception:
            if isinstance(record.msg, str):
                record.msg = sanitize_log_text(record.msg)
        return True


def shutdown_logging() -> None:
    """Flush, close, and detach MIE-managed logging handlers idempotently."""
    global _STREAM_HANDLER
    root = logging.getLogger()
    for handler in list(_MANAGED_HANDLERS):
        with contextlib.suppress(Exception):
            handler.flush()
        with contextlib.suppress(Exception):
            root.removeHandler(handler)
        with contextlib.suppress(Exception):
            handler.close()
    _MANAGED_HANDLERS.clear()
    if _STREAM_HANDLER is not None:
        with contextlib.suppress(Exception):
            _STREAM_HANDLER.flush()
        with contextlib.suppress(Exception):
            root.removeHandler(_STREAM_HANDLER)
        with contextlib.suppress(Exception):
            _STREAM_HANDLER.close()
        _STREAM_HANDLER = None


def configure_logging(
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO",
    log_dir: Path | None = None,
) -> None:
    """
    Configure the root logger with secret redaction, Rich console, daily rotating logs,
    and in-memory SSE ring buffer streaming.
    """
    global _STREAM_HANDLER
    root = logging.getLogger()
    root.setLevel(level)
    shutdown_logging()

    env_val = os.getenv("MIE_ENV", "development").strip().lower()
    is_dev = env_val in ("dev", "development")
    redact_filter = SecretRedactingFilter()

    # Console handler (via Rich; skipped cleanly under windowless pythonw.exe if stderr is None)
    stderr_stream = sys.stderr
    if stderr_stream is not None and hasattr(stderr_stream, "write"):
        console_handler = RichHandler(
            console=Console(stderr=True),
            show_time=True,
            show_path=is_dev,
            rich_tracebacks=is_dev,
            tracebacks_show_locals=False,
        )
        console_handler.setLevel(level)
        console_handler.setFormatter(logging.Formatter("%(message)s"))
        console_handler.addFilter(redact_filter)
        root.addHandler(console_handler)
        _MANAGED_HANDLERS.append(console_handler)

    # Ring-buffer & SSE handler (captures INFO/WARNING/ERROR across modules)
    stream_handler = RingBufferLogHandler()
    stream_handler.setLevel(level)
    stream_handler.setFormatter(logging.Formatter("%(message)s"))
    stream_handler.addFilter(redact_filter)
    root.addHandler(stream_handler)
    _STREAM_HANDLER = stream_handler

    # Daily rotating file handler (logs/mie_YYYYMMDD.log, 14-day retention)
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = DailySanitizedFileHandler(log_dir=log_dir, retention_days=14)
        file_handler.setLevel("DEBUG")
        file_fmt = logging.Formatter(
            fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
        file_handler.setFormatter(file_fmt)
        file_handler.addFilter(redact_filter)
        root.addHandler(file_handler)
        _MANAGED_HANDLERS.append(file_handler)

    for noisy in ("urllib3", "httpx", "httpcore", "akshare"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
