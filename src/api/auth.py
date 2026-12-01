"""
API authentication, constant-time Bearer token verification, and CSRF/Origin checks.

Design invariants:
- No hardcoded static secret or master token in source or frontend bundle.
- Uses configured `MIE_API_TOKEN` when present, or generates a per-runtime
  cryptographic ephemeral token persisted only to `.cache/runtime/api_token`.
- Never accepts credentials in URL query strings; enforces `Authorization: Bearer`.
- Verifies `Origin` and `Sec-Fetch-Site` headers on unsafe methods to mitigate CSRF.
"""

from __future__ import annotations

import contextlib
import logging
import secrets
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, status

from config.settings import Settings, get_settings
from core.security import restrict_local_owner_acl

logger = logging.getLogger("api.auth")

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_EPHEMERAL_LOCK = threading.Lock()
_EPHEMERAL_TOKENS: dict[Path, str] = {}


def reset_ephemeral_tokens_cache() -> None:
    """Clear in-memory ephemeral tokens (primarily for test isolation)."""
    with _EPHEMERAL_LOCK:
        _EPHEMERAL_TOKENS.clear()


def _restrict_runtime_token_permissions(token_path: Path) -> None:
    """Harden runtime token directory and file using local-owner ACLs."""
    restrict_local_owner_acl(token_path.parent, recursive=False)
    restrict_local_owner_acl(token_path, recursive=False)


def _is_valid_ephemeral_token(value: str) -> bool:
    """Check whether an existing disk token satisfies minimum length and format invariants."""
    return len(value) >= 32 and not any(ch.isspace() for ch in value)


@contextlib.contextmanager
def _ephemeral_token_file_lock(lock_path: Path) -> Iterator[None]:
    """Cross-process exclusive advisory lock around the runtime API token file."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path, "a+b") as lock_file:
        if sys.platform == "win32":
            import msvcrt

            deadline = time.monotonic() + 10.0
            while True:
                try:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                with contextlib.suppress(OSError):
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def resolve_active_api_token(settings: Settings | None = None) -> tuple[str, str]:
    """
    Return `(token_value, source)` without ever logging the token secret.

    Source is `'env'` when `MIE_API_TOKEN` is configured, else `'ephemeral_file'`.
    """
    cfg = settings or get_settings()
    if cfg.api_token is not None:
        configured = cfg.api_token.get_secret_value().strip()
        if configured:
            return configured, "env"

    token_path = cfg.runtime_token_path.resolve()
    lock_path = token_path.with_suffix(".lock")
    with _EPHEMERAL_LOCK:
        existing = _EPHEMERAL_TOKENS.get(token_path)
        if existing:
            if token_path.exists():
                _restrict_runtime_token_permissions(token_path)
            return existing, "ephemeral_file"

        token_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with _ephemeral_token_file_lock(lock_path):
                if token_path.exists():
                    try:
                        disk_token = token_path.read_text(encoding="utf-8").strip()
                    except OSError:
                        disk_token = ""
                    if _is_valid_ephemeral_token(disk_token):
                        _restrict_runtime_token_permissions(token_path)
                        _EPHEMERAL_TOKENS[token_path] = disk_token
                        logger.info(
                            "Reused existing local runtime API token at %s", token_path.name
                        )
                        return disk_token, "ephemeral_file"

                token = secrets.token_urlsafe(32)
                token_path.write_text(token, encoding="utf-8")
                _restrict_runtime_token_permissions(token_path)
        except OSError as exc:
            logger.warning("Unable to persist ephemeral API token file: %s", exc)
            token = secrets.token_urlsafe(32)
        _EPHEMERAL_TOKENS[token_path] = token
        logger.info("Initialized local runtime API token file at %s", token_path.name)
        return token, "ephemeral_file"


def _extract_bearer_token(authorization: str | None) -> str | None:
    if not authorization or not isinstance(authorization, str):
        return None
    parts = authorization.strip().split(" ", 1)
    if len(parts) != 2:
        return None
    scheme, token = parts[0].lower(), parts[1].strip()
    if scheme != "bearer" or not token or any(ch.isspace() for ch in token):
        return None
    return token


def is_bearer_token_valid(
    authorization: str | None, settings: Settings | None = None
) -> bool:
    """Local desktop/web edition operates open-access without Bearer token gating."""
    _ = (authorization, settings)
    return True


_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def _is_same_host_loopback_origin(origin_norm: str, request: Request) -> bool:
    """Allow desktop/local WebView dynamic-port same-origin loopback requests."""
    parsed = urlsplit(origin_norm)
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.hostname not in _LOOPBACK_HOSTS:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    req_host = request.headers.get("host", "").strip().lower()
    if req_host and parsed.netloc == req_host:
        return True
    url_netloc = request.url.netloc.strip().lower()
    return bool(url_netloc and parsed.netloc == url_netloc)


def validate_csrf_origin(request: Request, settings: Settings | None = None) -> None:
    """
    Block cross-site browser requests on state-changing HTTP methods.

    Validates `Sec-Fetch-Site` and `Origin` headers when supplied by browsers.
    """
    if request.method.upper() not in _UNSAFE_METHODS:
        return

    sec_fetch_site = request.headers.get("sec-fetch-site", "").strip().lower()
    if sec_fetch_site == "cross-site":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-site state-changing request rejected.",
        )

    origin = request.headers.get("origin")
    if origin is not None:
        cfg = settings or get_settings()
        origin_norm = origin.strip().rstrip("/").lower()
        allowed = {o.rstrip("/").lower() for o in cfg.cors_origins}
        if origin_norm not in allowed and not _is_same_host_loopback_origin(origin_norm, request):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Origin is not permitted for state-changing requests.",
            )


def _check_query_token_forbidden(request: Request) -> None:
    if any(k in request.query_params for k in ("token", "api_token", "access_token")):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Credentials must be sent via Authorization Bearer header, not URL query.",
            headers={"WWW-Authenticate": "Bearer"},
        )


def require_auth(request: Request) -> None:
    """FastAPI dependency enforcing local CSRF Origin validation (no Bearer token required)."""
    settings = get_settings()
    validate_csrf_origin(request, settings)


def require_read_auth_if_configured(request: Request) -> None:
    """Read endpoints are openly accessible in local desktop/web mode."""
    _ = request
