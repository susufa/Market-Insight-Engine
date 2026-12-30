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
import hashlib
import hmac
import logging
import secrets
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, status

from config.settings import Settings, get_settings, is_non_loopback_bind
from core.security import restrict_local_owner_acl

logger = logging.getLogger("api.auth")

_UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_EPHEMERAL_LOCK = threading.Lock()
_EPHEMERAL_TOKENS: dict[Path, str] = {}
MIE_SESSION_COOKIE_NAME = "mie_session"
MIE_SESSION_TTL_SECONDS = 12 * 3600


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


def is_api_token_required(settings: Settings | None = None) -> bool:
    """
    Determine whether Bearer token verification is enforced:
    - Enforced automatically whenever bound to a non-loopback host (`0.0.0.0`, LAN IP, etc.)
    - Enforced explicitly when `MIE_ENFORCE_API_TOKEN=true`
    - Default loopback binding (`127.0.0.1` / `localhost` / `::1`) without `enforce_api_token`
      preserves zero-barrier local desktop/web access.
    """
    cfg = settings or get_settings()
    if is_non_loopback_bind(cfg.host):
        return True
    return bool(cfg.enforce_api_token)


def _get_configured_expected_token(cfg: Settings) -> str:
    return cfg.api_token.get_secret_value().strip() if cfg.api_token is not None else ""


def resolve_auth_mode_summary(settings: Settings | None = None) -> str:
    """Summarize the effective API authentication mode for startup logs and diagnostics."""
    cfg = settings or get_settings()
    if not is_api_token_required(cfg):
        return "open_local"
    if _get_configured_expected_token(cfg):
        return "enforced_token"
    if is_non_loopback_bind(cfg.host):
        return "non_loopback_fail_closed"
    return "enforced_token_missing"


def is_bearer_token_valid(
    authorization: str | None, settings: Settings | None = None
) -> bool:
    """
    Validate `Authorization: Bearer <token>` using constant-time `hmac.compare_digest`
    when tiered API authentication is enforced (fail-closed if token is missing/blank).
    """
    cfg = settings or get_settings()
    if not is_api_token_required(cfg):
        return True

    expected = _get_configured_expected_token(cfg)
    if not expected:
        return False

    presented = _extract_bearer_token(authorization)
    if not presented:
        return False
    return hmac.compare_digest(presented.encode("utf-8"), expected.encode("utf-8"))


def create_session_cookie_value(
    settings: Settings | None = None,
    *,
    ttl_seconds: int = MIE_SESSION_TTL_SECONDS,
) -> str:
    """Mint an HMAC-SHA256 signed session cookie token without exposing the raw API token."""
    cfg = settings or get_settings()
    expected = _get_configured_expected_token(cfg)
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="MIE_API_TOKEN must be configured before issuing browser auth sessions.",
        )
    exp = int(time.time()) + max(60, int(ttl_seconds))
    nonce = secrets.token_urlsafe(16)
    payload = f"v1.{exp}.{nonce}"
    sig = hmac.new(expected.encode("utf-8"), payload.encode("utf-8"), "sha256").hexdigest()
    return f"{payload}.{sig}"


def is_session_cookie_valid(
    cookie_value: str | None, settings: Settings | None = None
) -> bool:
    """Validate an HMAC-SHA256 signed `mie_session` cookie using constant-time comparison."""
    if not cookie_value or not isinstance(cookie_value, str):
        return False
    parts = cookie_value.strip().split(".")
    if len(parts) != 4:
        return False
    ver, exp_str, nonce, sig = parts
    if ver != "v1" or not exp_str.isdigit() or len(nonce) < 8 or len(sig) != 64:
        return False
    if int(exp_str) <= int(time.time()):
        return False

    cfg = settings or get_settings()
    expected = _get_configured_expected_token(cfg)
    if not expected:
        return False

    payload = f"{ver}.{exp_str}.{nonce}"
    expected_sig = hmac.new(expected.encode("utf-8"), payload.encode("utf-8"), "sha256").hexdigest()
    return hmac.compare_digest(sig, expected_sig)


def is_request_authenticated(
    request: Request, settings: Settings | None = None
) -> bool:
    """Verify request carries either a valid Bearer token or signed HttpOnly session cookie."""
    cfg = settings or get_settings()
    if not is_api_token_required(cfg):
        return True
    if is_bearer_token_valid(request.headers.get("authorization"), cfg):
        return True
    return is_session_cookie_valid(request.cookies.get(MIE_SESSION_COOKIE_NAME), cfg)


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
    """Enforce CSRF Origin checks, forbid URL query tokens, and verify Bearer or session cookie."""
    from api.rate_limit import enforce_auth_failure_not_locked, record_auth_failure  # noqa: PLC0415

    settings = get_settings()
    validate_csrf_origin(request, settings)
    _check_query_token_forbidden(request)
    if is_api_token_required(settings):
        enforce_auth_failure_not_locked(request)
        if not is_request_authenticated(request, settings):
            record_auth_failure(request)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid Authorization Bearer token or active session is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )


def require_read_auth_if_configured(request: Request) -> None:
    """Forbid URL query credentials and enforce Bearer/session auth on reads when configured."""
    from api.rate_limit import enforce_auth_failure_not_locked, record_auth_failure  # noqa: PLC0415

    settings = get_settings()
    _check_query_token_forbidden(request)
    if is_api_token_required(settings) and settings.effective_auth_require_for_reads:
        enforce_auth_failure_not_locked(request)
        if not is_request_authenticated(request, settings):
            record_auth_failure(request)
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Valid Authorization Bearer token or active session is required.",
                headers={"WWW-Authenticate": "Bearer"},
            )


# --------------------------------------------------------------------------- #
# Read-Only Share Mode & Local Salted scrypt PIN Lock (`v0.9.10`)
# --------------------------------------------------------------------------- #

_SEC_LOCK = threading.Lock()
_DYNAMIC_READ_ONLY: bool | None = None
_PIN_FAIL_COUNT: int = 0
_PIN_LOCKED_UNTIL_MONO: float = 0.0
_PIN_MAX_FAILURES: int = 5
_PIN_LOCKOUT_SECONDS: float = 60.0


def reset_security_runtime_state() -> None:
    """Reset runtime read-only override and PIN lockout counters (for tests)."""
    global _DYNAMIC_READ_ONLY, _PIN_FAIL_COUNT, _PIN_LOCKED_UNTIL_MONO
    with _SEC_LOCK:
        _DYNAMIC_READ_ONLY = None
        _PIN_FAIL_COUNT = 0
        _PIN_LOCKED_UNTIL_MONO = 0.0


def is_read_only_mode(settings: Settings | None = None) -> bool:
    cfg = settings or get_settings()
    with _SEC_LOCK:
        if _DYNAMIC_READ_ONLY is not None:
            return _DYNAMIC_READ_ONLY
    return bool(getattr(cfg, "read_only_mode", False))


def set_read_only_mode(enabled: bool) -> bool:
    global _DYNAMIC_READ_ONLY
    with _SEC_LOCK:
        _DYNAMIC_READ_ONLY = bool(enabled)
        return _DYNAMIC_READ_ONLY


def hash_pin(pin: str) -> dict[str, str]:
    """Hash a local PIN with random salt using `hashlib.scrypt`."""
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(
        pin.encode("utf-8"),
        salt=salt,
        n=2**14,
        r=8,
        p=1,
        dklen=32,
    )
    return {
        "alg": "scrypt",
        "salt": salt.hex(),
        "hash": dk.hex(),
    }


def is_effective_https(request: Request, settings: Settings | None = None) -> bool:
    """Determine if request arrived over HTTPS (honoring X-Forwarded-Proto from trusted proxies)."""
    if request.url.scheme.lower() == "https":
        return True
    cfg = settings or get_settings()
    peer_host = (
        request.client.host.strip().lower()
        if request.client and request.client.host
        else ""
    )
    trusted = {str(p).strip().lower() for p in getattr(cfg, "trusted_proxies", ()) if p}
    if peer_host and peer_host in trusted:
        xf_proto = str(request.headers.get("x-forwarded-proto") or "").split(",", 1)[0]
        return xf_proto.strip().lower() == "https"
    return False


_PIN_VERIFY_LOCK = threading.Lock()


def verify_pin_hash(pin: str, stored: dict[str, Any]) -> bool:
    """Serialized constant-time PIN verification with brute-force failure lockout."""
    global _PIN_FAIL_COUNT, _PIN_LOCKED_UNTIL_MONO
    with _PIN_VERIFY_LOCK:
        now = time.monotonic()
        with _SEC_LOCK:
            if now < _PIN_LOCKED_UNTIL_MONO:
                rem = int(_PIN_LOCKED_UNTIL_MONO - now) + 1
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=f"PIN verification temporarily locked ({rem}s remaining).",
                )
        try:
            salt = bytes.fromhex(str(stored.get("salt") or ""))
            expected_hex = str(stored.get("hash") or "")
            dk = hashlib.scrypt(
                pin.encode("utf-8"),
                salt=salt,
                n=2**14,
                r=8,
                p=1,
                dklen=32,
            )
            ok = bool(expected_hex) and hmac.compare_digest(dk.hex(), expected_hex)
        except Exception:
            ok = False
        with _SEC_LOCK:
            if ok:
                _PIN_FAIL_COUNT = 0
                _PIN_LOCKED_UNTIL_MONO = 0.0
            else:
                _PIN_FAIL_COUNT += 1
                if _PIN_FAIL_COUNT >= _PIN_MAX_FAILURES:
                    _PIN_LOCKED_UNTIL_MONO = time.monotonic() + _PIN_LOCKOUT_SECONDS
                    _PIN_FAIL_COUNT = 0
        return ok
