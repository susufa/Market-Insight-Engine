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
from pathlib import Path
from typing import Literal

from rich.console import Console
from rich.logging import RichHandler

from core.security import redact_sensitive_text

_console = Console(stderr=True)
_MANAGED_HANDLERS: list[logging.Handler] = []


class SecretRedactingFilter(logging.Filter):
    """Logging filter that scrubs credentials and Bearer tokens from log output."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_sensitive_text(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
            elif isinstance(record.msg, str):
                record.msg = redact_sensitive_text(record.msg)
        except Exception:
            if isinstance(record.msg, str):
                record.msg = redact_sensitive_text(record.msg)
        return True


def shutdown_logging() -> None:
    """Flush, close, and detach MIE-managed logging handlers idempotently."""
    root = logging.getLogger()
    for handler in list(_MANAGED_HANDLERS):
        with contextlib.suppress(Exception):
            handler.flush()
        with contextlib.suppress(Exception):
            root.removeHandler(handler)
        with contextlib.suppress(Exception):
            handler.close()
    _MANAGED_HANDLERS.clear()


def configure_logging(
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO",
    log_dir: Path | None = None,
) -> None:
    """
    Configure the root logger with secret redaction, Rich console, and file logs.
    Safely closes previously MIE-managed handlers without leaking open file handles
    or disrupting external test capture handlers.
    """
    root = logging.getLogger()
    root.setLevel(level)
    shutdown_logging()

    env_val = os.getenv("MIE_ENV", "development").strip().lower()
    is_dev = env_val in ("dev", "development")
    redact_filter = SecretRedactingFilter()

    # Console handler (via Rich)
    console_handler = RichHandler(
        console=_console,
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

    # File handler
    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_dir / "mie.log", encoding="utf-8")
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
