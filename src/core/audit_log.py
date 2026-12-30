"""
src/core/audit_log.py
~~~~~~~~~~~~~~~~~~~~~
Structured security & operational audit logging (`v0.9.10`, Schema V16).

Guarantees:
- Recursively redacts any sensitive fields (`key`, `token`, `secret`, `password`,
  `pin`, `authorization`, `cookie`, `credential`) before persisting to `audit_logs`.
- Best-effort write: audit persistence failures never crash primary API operations.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from core.security import redact_sensitive_text

logger = logging.getLogger("core.audit_log")

_SENSITIVE_KEY_RE = re.compile(
    r"(api[_-]?key|token|secret|password|passwd|pin|authorization|cookie|credential|private[_-]?key)",
    re.IGNORECASE,
)


def sanitize_audit_detail(value: Any, *, depth: int = 0) -> Any:
    """Recursively strip/redact secret-like keys and truncate overly long strings."""
    if depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            ks = str(k)
            if _SENSITIVE_KEY_RE.search(ks):
                out[ks] = "[REDACTED]"
            else:
                out[ks] = sanitize_audit_detail(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple)):
        return [sanitize_audit_detail(it, depth=depth + 1) for it in value[:50]]
    if isinstance(value, str):
        return redact_sensitive_text(value)[:400]
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return str(value)[:200]


async def record_audit_event(
    sqlite: Any,
    *,
    action: str,
    target: str = "",
    actor_ip: str = "",
    client_info: str = "",
    status: str = "success",
    detail: dict[str, Any] | None = None,
) -> None:
    """Persist a sanitized structured audit log event into SQLite `audit_logs`."""
    if sqlite is None or not hasattr(sqlite, "insert_audit_log"):
        return
    clean_status = status if status in ("success", "denied", "error") else "error"
    safe_detail = sanitize_audit_detail(detail or {})
    try:
        await sqlite.insert_audit_log(
            action=str(action)[:80],
            target=str(target)[:160],
            actor_ip=str(actor_ip)[:64],
            client_info=str(client_info)[:160],
            status=clean_status,
            detail=safe_detail if isinstance(safe_detail, dict) else {"value": safe_detail},
        )
    except Exception as exc:
        logger.debug("Audit log write skipped (%s): %s", action, exc)
