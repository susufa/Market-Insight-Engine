"""
Central security validation and boundary containment helpers.

Provides canonical symbol validation, safe path resolution within allowed root
directories, filename component sanitization, and error/log redaction helpers.
"""

from __future__ import annotations

import contextlib
import getpass
import logging
import os
import re
import shutil
import subprocess
import threading
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

from core.exceptions import InvalidRequestError

_SEC_LOGGER = logging.getLogger("core.security")

_DYNAMIC_SECRETS_LOCK = threading.RLock()
_DYNAMIC_SECRETS: set[str] = set()
_MIN_DYNAMIC_SECRET_LEN = 6


def register_sensitive_secret(secret: str | None) -> None:
    """Register a runtime secret so all error/log sanitizers scrub it unconditionally."""
    clean = str(secret or "").strip()
    if len(clean) < _MIN_DYNAMIC_SECRET_LEN:
        return
    with _DYNAMIC_SECRETS_LOCK:
        _DYNAMIC_SECRETS.add(clean)


def unregister_sensitive_secret(secret: str | None) -> None:
    """Remove a retired runtime secret from the dynamic redaction set."""
    clean = str(secret or "").strip()
    if not clean:
        return
    with _DYNAMIC_SECRETS_LOCK:
        _DYNAMIC_SECRETS.discard(clean)


def clear_registered_secrets() -> None:
    """Clear all dynamically registered runtime secrets (primarily for isolated tests)."""
    with _DYNAMIC_SECRETS_LOCK:
        _DYNAMIC_SECRETS.clear()


def list_registered_secrets() -> tuple[str, ...]:
    """Return length-descending snapshot of dynamically registered runtime secrets."""
    with _DYNAMIC_SECRETS_LOCK:
        return tuple(sorted(_DYNAMIC_SECRETS, key=len, reverse=True))

# Canonical security ticker/symbol allowlist:
# Must start and end with ASCII alphanumeric characters, total length 1..32,
# internal separators restricted to '.', '_', '-'. Path separators, '..', '%',
# control chars, whitespace, colons, and drive/UNC markers are forbidden.
SYMBOL_PATTERN = re.compile(r"^[A-Z0-9](?:[A-Z0-9._-]{0,30}[A-Z0-9])?$")

SAFE_COMPONENT_PATTERN = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]{0,62}[A-Za-z0-9])?$")

_WINDOWS_RESERVED_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)


def _has_control_or_null(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def validate_symbol(raw_symbol: str) -> str:
    """
    Validate and canonicalize a financial instrument symbol.

    Rejects path traversal payloads (`..`, `/`, `\\`, `%2e`, null bytes, drive
    letters, UNC paths, whitespace inside symbols, and Windows device names).
    Raises `InvalidRequestError` (HTTP 422 at API boundary).
    """
    if not isinstance(raw_symbol, str) or not raw_symbol:
        raise InvalidRequestError("Symbol must be a non-empty string.")

    if _has_control_or_null(raw_symbol):
        raise InvalidRequestError("Invalid symbol: control or null characters are forbidden.")

    # Reject URL-encoded payloads or path characters even prior to normalization
    decoded = urllib.parse.unquote(raw_symbol)
    if "%" in raw_symbol or decoded != raw_symbol:
        raise InvalidRequestError("Invalid symbol: percent-encoded sequences are forbidden.")

    cleaned = raw_symbol.strip().upper()
    if not cleaned:
        raise InvalidRequestError("Symbol must not be blank.")

    if any(ch.isspace() for ch in cleaned):
        raise InvalidRequestError("Invalid symbol: internal whitespace is forbidden.")

    if ".." in cleaned or "/" in cleaned or "\\" in cleaned or ":" in cleaned:
        raise InvalidRequestError("Invalid symbol: path or drive characters are forbidden.")

    if not SYMBOL_PATTERN.fullmatch(cleaned):
        raise InvalidRequestError(
            "Invalid symbol format: allowed characters are A-Z, 0-9, '.', '_', '-' (1-32 chars)."
        )

    stem = cleaned.split(".", 1)[0]
    if stem in _WINDOWS_RESERVED_NAMES:
        raise InvalidRequestError("Invalid symbol: reserved device identifier is forbidden.")

    return cleaned


def sanitize_path_component(value: str, *, field_name: str = "component") -> str:
    """Validate a single non-traversing relative filename or directory component."""
    if not isinstance(value, str) or not value:
        raise InvalidRequestError(f"Invalid {field_name}: must be a non-empty string.")

    if _has_control_or_null(value) or "%" in value:
        raise InvalidRequestError(f"Invalid {field_name}: illegal characters detected.")

    cleaned = value.strip()
    if (
        not cleaned
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or ":" in cleaned
        or cleaned.startswith(".")
        or not SAFE_COMPONENT_PATTERN.fullmatch(cleaned)
    ):
        raise InvalidRequestError(f"Invalid {field_name}: unsafe path component.")

    stem = cleaned.split(".", 1)[0].upper()
    if stem in _WINDOWS_RESERVED_NAMES:
        raise InvalidRequestError(f"Invalid {field_name}: reserved identifier.")

    return cleaned


def resolve_safe_path(
    base_dir: Path,
    *parts: str | Path,
    allow_symlinks: bool = False,
) -> Path:
    """
    Join relative path components onto `base_dir` and enforce strict containment.

    Prevents directory traversal, absolute-path overrides, UNC/drive prefixes,
    null bytes, and symlink escapes outside `base_dir`.
    """
    if not parts:
        raise InvalidRequestError("At least one relative path segment is required.")

    base_resolved = base_dir.resolve()
    cur = base_resolved

    for raw_part in parts:
        part_str = str(raw_part)
        if not part_str or _has_control_or_null(part_str) or "%" in part_str:
            raise InvalidRequestError("Unsafe path segment detected.")
        if ":" in part_str or part_str.startswith(("\\\\", "//", "\\", "/")):
            raise InvalidRequestError("Absolute or UNC path segment is forbidden.")
        part_path = Path(part_str)
        if part_path.is_absolute():
            raise InvalidRequestError("Absolute path segment is forbidden.")
        for seg in part_path.parts:
            if seg in ("", ".", "..") or "/" in seg or "\\" in seg or ":" in seg:
                raise InvalidRequestError("Directory traversal segment is forbidden.")
            cur = cur / seg
            if not allow_symlinks and cur.exists() and cur.is_symlink():
                raise InvalidRequestError("Symlink path traversal is forbidden.")

    target_resolved = cur.resolve()
    if target_resolved == base_resolved or not target_resolved.is_relative_to(base_resolved):
        raise InvalidRequestError("Resolved path escapes allowed storage boundary.")

    return target_resolved


_TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MODEL_NAME_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,64}$")

_BEARER_RE = re.compile(
    r"(?i)(Bearer\s+)"
    r"(?=[A-Za-z0-9._~+/=-]*(?:[0-9_~+/=-]|\.(?=[A-Za-z0-9])|[A-Za-z0-9._~+/=-]{16,}))"
    r"[A-Za-z0-9._~+/=-]{6,}"
)
_KV_SECRET_RE = re.compile(
    r"(?i)\b(token|apikey|api_key|api_token|access_token|password|secret|authorization|x-finnhub-token|x-api-key)\b\s*([:=])\s*([^\s,;&'\"]+)"
)
_PREF_KEY_RE = re.compile(
    r"(?<![A-Za-z0-9_-])(sk-(?:proj-|live-|ant-)?[A-Za-z0-9_-]{8,}|AIza[A-Za-z0-9_-]{16,})(?![A-Za-z0-9_-])"
)
_WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\s'\",;\]\)]+")
_UNIX_PATH_RE = re.compile(
    r"/(?:Users|home|etc|var|opt|srv|root|tmp|mnt|app|private)/[^\s'\",;\]\)]+"
)


def parse_iso_date(value: str, *, field_name: str = "date") -> datetime:
    """Parse strict YYYY-MM-DD date string into UTC midnight datetime."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value.strip()):
        raise InvalidRequestError(f"Invalid {field_name}: expected YYYY-MM-DD.")
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%d").replace(tzinfo=UTC)
    except ValueError as exc:
        raise InvalidRequestError(f"Invalid {field_name}: calendar date does not exist.") from exc


def validate_date_range(
    start: datetime,
    end: datetime,
    *,
    max_days: int = 7300,
) -> tuple[datetime, datetime]:
    """Ensure timezone-aware UTC bounds with start <= end and span <= max_days."""
    norm_start = start.replace(tzinfo=UTC) if start.tzinfo is None else start.astimezone(UTC)
    norm_end = end.replace(tzinfo=UTC) if end.tzinfo is None else end.astimezone(UTC)
    if norm_start > norm_end:
        raise InvalidRequestError("Start date must be earlier than or equal to end date.")
    if (norm_end - norm_start).days > max_days:
        raise InvalidRequestError(f"Requested date range exceeds maximum allowed {max_days} days.")
    return norm_start, norm_end


def validate_task_id(task_id: str) -> str:
    """Validate task ID characters against path traversal or SQL injection payloads."""
    if not isinstance(task_id, str) or not _TASK_ID_PATTERN.fullmatch(task_id):
        raise InvalidRequestError("Invalid task_id format.")
    return task_id


def validate_model_name(model_name: str) -> str:
    """Validate model identifier format safely."""
    if not isinstance(model_name, str) or not _MODEL_NAME_PATTERN.fullmatch(model_name):
        raise InvalidRequestError("Invalid model_name format.")
    return model_name


def escape_sql_like(term: str) -> str:
    """Escape SQL LIKE wildcard metacharacters using backslash."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def escape_csv_cell(value: object) -> object:
    """Neutralize spreadsheet formula injection by prefixing dangerous leading chars with `'`."""
    if isinstance(value, str) and value and value[0] in _CSV_FORMULA_PREFIXES:
        return f"'{value}"
    return value


def redact_sensitive_text(text: str) -> str:
    """Scrub registered runtime secrets, Bearer tokens, cloud API keys, and kv secrets."""
    masked = str(text or "")
    for sec in list_registered_secrets():
        if sec in masked:
            masked = masked.replace(sec, "[REDACTED]")
    masked = _BEARER_RE.sub(r"\1[REDACTED]", masked)
    masked = _KV_SECRET_RE.sub(r"\1\2[REDACTED]", masked)
    return _PREF_KEY_RE.sub("[REDACTED]", masked)


def sanitize_public_error(text: str) -> str:
    """Redact credentials and local filesystem paths from external error messages."""
    scrubbed = redact_sensitive_text(text)
    scrubbed = _WIN_PATH_RE.sub("[path]", scrubbed)
    return _UNIX_PATH_RE.sub("[path]", scrubbed)


def restrict_local_owner_acl(target: Path, *, recursive: bool = False) -> None:
    """
    Harden local filesystem permissions so unintended local OS users cannot read or tamper.

    - On POSIX: sets `0o700` for directories and `0o600` for files.
    - On Windows NTFS: uses `icacls` to disable inheritance and grant Full Control
      exclusively to the current user principal and `NT AUTHORITY\\SYSTEM`.
    """
    is_dir = target.is_dir()
    with contextlib.suppress(OSError):
        os.chmod(target, 0o700 if is_dir else 0o600)

    if os.name != "nt" or not target.exists():
        return

    icacls_exe = shutil.which("icacls")
    if not icacls_exe:
        return

    user = os.environ.get("USERNAME") or getpass.getuser()
    domain = os.environ.get("USERDOMAIN")
    principal = f"{domain}\\{user}" if domain and "\\" not in user else user
    if not principal:
        return

    def _apply(item: Path, dir_flag: bool) -> None:
        grant_suffix = "(OI)(CI)(F)" if dir_flag else "(F)"
        try:
            proc = subprocess.run(
                [
                    icacls_exe,
                    str(item),
                    "/inheritance:r",
                    "/grant:r",
                    f"{principal}:{grant_suffix}",
                    f"NT AUTHORITY\\SYSTEM:{grant_suffix}",
                ],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            if proc.returncode != 0:
                _SEC_LOGGER.warning(
                    "Unable to tighten Windows ACL for %s (exit=%d)",
                    item.name,
                    proc.returncode,
                )
        except (OSError, subprocess.SubprocessError) as exc:
            _SEC_LOGGER.warning("Failed tightening Windows ACL for %s: %s", item.name, exc)

    _apply(target, is_dir)
    if recursive and is_dir:
        for child in target.rglob("*"):
            if child.is_symlink():
                continue
            with contextlib.suppress(OSError):
                os.chmod(child, 0o700 if child.is_dir() else 0o600)
            _apply(child, child.is_dir())

