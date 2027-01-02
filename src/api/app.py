"""
src/api/app.py
~~~~~~~~~~~~~~
FastAPI application factory for Market Insight Engine.

Usage
-----
    # From the project root directory:
    uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000 --reload
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import os
import re
import sys
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.trustedhost import TrustedHostMiddleware

from api.rate_limit import SlidingWindowRateLimiter, _is_trusted_proxy
from config import configure_logging, get_settings, shutdown_logging
from core.exceptions import (
    DataSourceRateLimitError,
    ErrorCode,
    InvalidRequestError,
    MIEError,
    NotFoundError,
    StorageError,
)
from core.executors import get_runtime_executors
from core.security import sanitize_public_error
from core.version import APP_VERSION, STEP_VERSION

logger = logging.getLogger(__name__)


class SafeGZipMiddleware:
    """
    GZip response compression (>= 1 KiB) that strictly bypasses SSE streams
    (`text/event-stream`, `/events`, `/stream`) so live task/log frames flush
    immediately without buffering (`v0.9.2`).
    """

    def __init__(self, app: Any, minimum_size: int = 1024, compresslevel: int = 5) -> None:
        self.app = app
        self._gzip = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path = str(scope.get("path", "") or "")
        if path.endswith(("/events", "/stream")):
            await self.app(scope, receive, send)
            return

        headers = scope.get("headers") or []
        for raw_key, raw_val in headers:
            if raw_key.lower() == b"accept" and b"text/event-stream" in raw_val.lower():
                await self.app(scope, receive, send)
                return

        await self._gzip(scope, receive, send)


# --------------------------------------------------------------------------- #
# Lifespan (startup / shutdown)
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    """Initialise resources on startup; clean up on shutdown."""
    settings = get_settings()
    get_runtime_executors().ensure_initialized(settings)
    configure_logging(
        level=settings.log_level,
        log_dir=settings.data_root.parent / "logs",
    )
    settings.ensure_data_dirs()

    # Hydrate saved local API secrets & env keys into log scrubber immediately at boot
    with contextlib.suppress(Exception):
        from llm.secret_store import hydrate_registered_llm_secrets  # noqa: PLC0415
        from news.secret_store import list_news_provider_views  # noqa: PLC0415

        hydrate_registered_llm_secrets(settings)
        list_news_provider_views(settings)
    from api.auth import resolve_auth_mode_summary  # noqa: PLC0415

    logger.info(
        "Market Insight Engine starting",
        extra={
            "env": settings.env,
            "data_root": settings.data_root.name,
            "auth_mode": resolve_auth_mode_summary(settings),
        },
    )

    from analysis.cache import warmup_storage_and_watchlist_caches  # noqa: PLC0415
    from api.container import create_default_container  # noqa: PLC0415
    from api.v1 import analysis as analysis_api  # noqa: PLC0415

    container = getattr(app.state, "container", None)
    if container is None:
        container = create_default_container(settings)
        app.state.container = container

    # Restore persisted read-only share mode immediately on startup (API-02)
    try:
        from api.auth import set_read_only_mode  # noqa: PLC0415

        _boot_storage = await container.get_storage()
        _ro_state = await _boot_storage.sqlite.get_security_state("read_only_mode")
        if _ro_state is not None and "enabled" in _ro_state:
            set_read_only_mode(bool(_ro_state.get("enabled")))
    except Exception as _ro_exc:
        logger.warning("Failed to restore persisted read_only_mode on startup: %s", _ro_exc)

    # Run interrupted-task recovery once BEFORE yielding to accept new tasks (J01).
    try:
        _boot_storage = await container.get_storage()
        await _boot_storage.sqlite.mark_interrupted_tasks()
        app.state.interrupted_recovery_done = True
        from api.v1 import prediction as _pred_api  # noqa: PLC0415

        _pred_mgr = _pred_api.get_execution_manager()
        _pred_mgr.bind_task_store(_boot_storage.sqlite)
        _pred_mgr._startup_recovered = True  # type: ignore[attr-defined]
    except Exception as _rec_exc:
        logger.warning("Startup interrupted-task recovery failed: %s", _rec_exc)

    scheduler = container.get_scheduler()
    should_run_scheduler = bool(
        settings.scheduler_enabled
        and settings.env != "test"
        and ("pytest" not in sys.modules or os.getenv("MIE_FORCE_SCHEDULER_LIFESPAN") == "1")
    )

    async def _background_warmup() -> None:
        try:
            await asyncio.sleep(0)
            storage = await container.get_storage()
            allow_seed = settings.env != "test" and (
                "pytest" not in sys.modules or os.getenv("MIE_AUTO_SEED_CATALOG") == "1"
            )
            await storage.sqlite.ensure_catalog_bootstrapped(
                allow_seed=allow_seed, min_threshold=50
            )
            if should_run_scheduler:
                with contextlib.suppress(Exception):
                    await scheduler.startup_catchup(
                        skip_interrupted_recovery=bool(
                            getattr(app.state, "interrupted_recovery_done", False)
                        )
                    )
                scheduler.start()
            summary = await warmup_storage_and_watchlist_caches(
                storage, analytics_cache=analysis_api._analytics_cache
            )
            logger.info("Startup cache warmup complete: %s", summary)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("Startup cache warmup skipped cleanly: %s", exc)

    warmup_task = asyncio.create_task(_background_warmup())

    yield  # ← application runs here

    if not warmup_task.done():
        warmup_task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await warmup_task

    with contextlib.suppress(Exception):
        from api.v1.jobs import get_unified_jobs_hub  # noqa: PLC0415

        await get_unified_jobs_hub().shutdown()

    await container.shutdown()

    logger.info("Market Insight Engine shutting down cleanly.")
    shutdown_logging()


# --------------------------------------------------------------------------- #
# Application factory
# --------------------------------------------------------------------------- #


def create_app() -> FastAPI:
    settings = get_settings()

    app = FastAPI(
        title="Market Insight Engine API",
        version=APP_VERSION,
        description=(
            "Local-first stock market data analysis platform. "
            "All predictions are for research reference only and do NOT "
            "constitute investment advice."
        ),
        docs_url="/docs" if settings.is_development else None,
        redoc_url="/redoc" if settings.is_development else None,
        lifespan=lifespan,
    )
    from api.container import create_default_container  # noqa: PLC0415

    app.state.rate_limiter = SlidingWindowRateLimiter()
    app.state.container = create_default_container(settings)

    # ── Safe GZip compression (minimum 1024B; SSE bypassed) ───────────── #
    app.add_middleware(SafeGZipMiddleware, minimum_size=1024, compresslevel=5)

    # ── Trusted Host protection (SEC-08) ───────────────────────────────── #
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.allowed_hosts)

    # ── CORS (strict local origins & explicit headers, SEC-08) ─────────── #
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
    )

    _REQ_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
    _UI_CSP = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self' data:; "
        "connect-src 'self'; "
        "frame-ancestors 'none'; "
        "base-uri 'self'"
    )

    _RO_ALLOW_UNSAFE_PATHS = frozenset(
        {
            "/api/v1/system/security/read-only",
            "/api/v1/system/security/pin/verify",
            "/api/v1/system/auth/session",
        }
    )
    _RO_BLOCKED_READ_PREFIXES = (
        "/api/v1/system/provider-config",
        "/api/v1/system/audit-logs",
        "/api/v1/system/diagnostics/export",
        "/api/v1/system/diagnostics/quick-check",
        "/api/v1/system/info",
        "/api/v1/system/metrics",
        "/api/v1/system/security/status",
        "/api/v1/system/logs",
        "/api/v1/news/providers",
        "/api/v1/alerts/webhook",
        "/api/v1/portfolio",
        "/api/v1/llm/config",
        "/api/v1/news/config",
    )

    @app.middleware("http")
    async def request_context_and_security_headers(
        request: Request,
        call_next: Callable[[Request], Any],
    ) -> Response:
        import time  # noqa: PLC0415

        from api.auth import is_read_only_mode  # noqa: PLC0415
        from core.metrics import classify_api_route, get_metrics_registry  # noqa: PLC0415

        t_req_start = time.perf_counter()
        incoming_id = request.headers.get("x-request-id", "").strip()
        req_id = incoming_id if _REQ_ID_RE.fullmatch(incoming_id) else uuid4().hex[:16]
        request.state.request_id = req_id

        req_path = request.url.path.rstrip("/") or "/"
        req_method = request.method.upper()
        if is_read_only_mode(settings) and req_path.startswith("/api/"):
            blocked_unsafe = (
                req_method in ("POST", "PUT", "PATCH", "DELETE")
                and req_path not in _RO_ALLOW_UNSAFE_PATHS
            )
            blocked_sensitive_read = req_method == "GET" and any(
                req_path == p or req_path.startswith(p + "/")
                for p in _RO_BLOCKED_READ_PREFIXES
            )
            if blocked_unsafe or blocked_sensitive_read:
                return JSONResponse(
                    status_code=403,
                    content={
                        "code": "READ_ONLY_MODE_ACTIVE",
                        "detail": "Read-only share mode is active; operation blocked.",
                        "meta": {},
                        "request_id": req_id,
                    },
                    headers={"X-Request-ID": req_id, "Cache-Control": "no-store"},
                )

        response: Response = await call_next(request)
        if req_path.startswith("/api/"):
            _reg = get_metrics_registry()
            _sc = int(response.status_code)
            if 200 <= _sc < 300:
                _reg.inc_counter("http_2xx", 1)
            elif 400 <= _sc < 500:
                _reg.inc_counter("http_4xx", 1)
                if _sc == 429:
                    _reg.inc_counter("http_429", 1)
            elif _sc >= 500:
                _reg.inc_counter("http_5xx", 1)
            _content_type = response.headers.get("content-type", "").lower()
            _is_sse_stream = (
                _content_type.startswith("text/event-stream")
                or req_path.endswith("/stream")
                or (req_path.endswith("/events") and req_path != "/api/v1/alerts/events")
            )
            if not _is_sse_stream:
                _elapsed_ms = (time.perf_counter() - t_req_start) * 1000.0
                _reg.observe_latency(classify_api_route(req_path), _elapsed_ms)
        response.headers["X-Request-ID"] = req_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        if request.url.path.startswith("/api/"):
            if "etag" in response.headers:
                response.headers.setdefault("Cache-Control", "no-cache")
            else:
                response.headers["Cache-Control"] = "no-store"
        else:
            response.headers["Content-Security-Policy"] = _UI_CSP

        if not settings.is_development:
            peer_host = request.client.host if request.client and request.client.host else ""
            fwd_proto = (
                request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
            )
            trusted_https = bool(
                settings.trusted_proxies
                and _is_trusted_proxy(peer_host, settings.trusted_proxies)
                and fwd_proto == "https"
            )
            if request.url.scheme == "https" or trusted_https:
                response.headers["Strict-Transport-Security"] = (
                    "max-age=31536000; includeSubDomains"
                )
        return response

    def _req_id(request: Request) -> str:
        return str(getattr(request.state, "request_id", uuid4().hex[:16]))

    def _sanitize_meta_value(value: Any) -> Any:
        if isinstance(value, str):
            return sanitize_public_error(value)
        if isinstance(value, dict):
            return {str(k): _sanitize_meta_value(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [_sanitize_meta_value(v) for v in value]
        if isinstance(value, (int, float, bool)) or value is None:
            return value
        return sanitize_public_error(str(value))

    def _sanitize_meta(raw_meta: dict[str, Any] | None) -> dict[str, Any]:
        if not raw_meta:
            return {}
        return {str(k): _sanitize_meta_value(v) for k, v in raw_meta.items()}

    def _resolve_http_error_payload(
        exc: StarletteHTTPException, headers: dict[str, str]
    ) -> tuple[str, str, dict[str, Any]]:
        if isinstance(exc.detail, dict):
            raw_code = exc.detail.get("code")
            raw_msg = exc.detail.get("detail", exc.detail.get("message", ""))
            raw_meta = exc.detail.get("meta")
            code = str(raw_code) if raw_code else f"HTTP_{exc.status_code}"
            meta = _sanitize_meta(raw_meta if isinstance(raw_meta, dict) else {})
            return code, sanitize_public_error(str(raw_msg)), meta

        detail_str = str(exc.detail)
        meta_out: dict[str, Any] = {}
        if exc.status_code == 401:
            code = (
                ErrorCode.AUTH_INVALID_TOKEN.value
                if "query" in detail_str.lower() or "invalid" in detail_str.lower()
                else ErrorCode.AUTH_REQUIRED.value
            )
            return code, sanitize_public_error(detail_str), meta_out

        if exc.status_code == 429:
            retry_hdr = headers.get("Retry-After") or headers.get("retry-after")
            if retry_hdr is not None:
                meta_out["retry_after"] = sanitize_public_error(str(retry_hdr))
            code = (
                ErrorCode.AUTH_LOCKED.value
                if "authentication" in detail_str.lower()
                else ErrorCode.RATE_LIMIT_EXCEEDED.value
            )
            return code, sanitize_public_error(detail_str), meta_out

        return f"HTTP_{exc.status_code}", sanitize_public_error(detail_str), meta_out

    # ── Global exception handlers (SEC-06 sanitized structured responses) ─ #
    @app.exception_handler(NotFoundError)
    async def not_found_handler(request: Request, exc: NotFoundError) -> JSONResponse:
        rid = _req_id(request)
        return JSONResponse(
            status_code=exc.http_status or 404,
            content={
                "code": exc.code,
                "detail": sanitize_public_error(exc.message),
                "meta": _sanitize_meta(exc.meta),
                "request_id": rid,
            },
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(InvalidRequestError)
    async def invalid_request_handler(request: Request, exc: InvalidRequestError) -> JSONResponse:
        rid = _req_id(request)
        return JSONResponse(
            status_code=exc.http_status or 422,
            content={
                "code": exc.code,
                "detail": sanitize_public_error(exc.message),
                "meta": _sanitize_meta(exc.meta),
                "request_id": rid,
            },
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(MIEError)
    async def generic_mie_handler(request: Request, exc: MIEError) -> JSONResponse:
        rid = _req_id(request)
        logger.error("Unhandled MIEError [request_id=%s]: %s", rid, exc)
        is_storage = isinstance(exc, StorageError)
        detail = (
            "Storage operation failed. Check server logs with request_id."
            if is_storage
            else sanitize_public_error(exc.message)
        )
        meta = {} if is_storage else _sanitize_meta(exc.meta)
        headers: dict[str, str] = {"X-Request-ID": rid}
        if isinstance(exc, DataSourceRateLimitError) and exc.retry_after:
            headers["Retry-After"] = str(max(1, math.ceil(exc.retry_after)))
        elif exc.code == ErrorCode.LLM_RATE_LIMITED.value and meta.get("retry_after"):
            with contextlib.suppress(TypeError, ValueError):
                headers["Retry-After"] = str(max(1, math.ceil(float(meta["retry_after"]))))
        payload: dict[str, Any] = {
            "code": exc.code,
            "detail": detail,
            "meta": meta,
            "request_id": rid,
        }
        if "error_code" in meta:
            payload["error_code"] = meta["error_code"]
        return JSONResponse(
            status_code=exc.http_status or 500,
            content=payload,
            headers=headers,
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        rid = _req_id(request)
        headers = dict(exc.headers) if exc.headers else {}
        headers["X-Request-ID"] = rid
        code, detail, meta = _resolve_http_error_payload(exc, headers)
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "code": code,
                "detail": detail,
                "meta": meta,
                "request_id": rid,
            },
            headers=headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        rid = _req_id(request)
        safe_errors = [
            {
                "loc": [str(part) for part in err.get("loc", ())],
                "msg": sanitize_public_error(str(err.get("msg", "Invalid parameter."))),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content={
                "code": ErrorCode.VALIDATION_ERROR.value,
                "detail": "Request parameter validation failed.",
                "meta": {"error_count": len(safe_errors)},
                "errors": safe_errors,
                "request_id": rid,
            },
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        rid = _req_id(request)
        logger.exception("Unhandled server exception [request_id=%s]: %s", rid, exc)
        return JSONResponse(
            status_code=500,
            content={
                "code": ErrorCode.INTERNAL_ERROR.value,
                "detail": "An unexpected internal error occurred.",
                "meta": {},
                "request_id": rid,
            },
            headers={"X-Request-ID": rid},
        )

    from core.exceptions import ModelIntegrityError  # noqa: PLC0415
    from models.execution import (  # noqa: PLC0415
        PredictionExecutionTimeoutError,
        PredictionPoolExhaustedError,
    )
    from storage.parquet_manager import DiskQuotaExceededError  # noqa: PLC0415

    @app.exception_handler(PredictionExecutionTimeoutError)
    async def prediction_timeout_handler(
        request: Request, exc: PredictionExecutionTimeoutError
    ) -> JSONResponse:
        rid = _req_id(request)
        return JSONResponse(
            status_code=504,
            content={
                "code": "PREDICTION_TIMEOUT",
                "detail": sanitize_public_error(str(exc) or "Prediction execution timed out."),
                "meta": {},
                "request_id": rid,
            },
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(PredictionPoolExhaustedError)
    async def prediction_pool_exhausted_handler(
        request: Request, exc: PredictionPoolExhaustedError
    ) -> JSONResponse:
        rid = _req_id(request)
        return JSONResponse(
            status_code=503,
            content={
                "code": "PREDICTION_POOL_BUSY",
                "detail": "Prediction worker pool is busy; retry shortly.",
                "meta": {},
                "request_id": rid,
            },
            headers={"X-Request-ID": rid, "Retry-After": "2"},
        )

    @app.exception_handler(ModelIntegrityError)
    async def model_integrity_handler(
        request: Request, exc: ModelIntegrityError
    ) -> JSONResponse:
        rid = _req_id(request)
        return JSONResponse(
            status_code=exc.http_status or 500,
            content={
                "code": exc.code,
                "detail": sanitize_public_error(str(exc)),
                "meta": _sanitize_meta(exc.meta),
                "request_id": rid,
            },
            headers={"X-Request-ID": rid},
        )

    @app.exception_handler(DiskQuotaExceededError)
    async def disk_quota_handler(request: Request, exc: DiskQuotaExceededError) -> JSONResponse:
        rid = getattr(request.state, "request_id", uuid4().hex[:16])
        return JSONResponse(
            status_code=507,
            content={
                "code": "INSUFFICIENT_STORAGE",
                "detail": sanitize_public_error(str(exc)),
                "meta": {
                    "used_pct": exc.used_pct,
                    "hard_pct": exc.hard_pct,
                    "free_mb": exc.free_mb,
                    "quota_gb": exc.quota_gb,
                },
                "request_id": rid,
            },
            headers={"X-Request-ID": rid},
        )

    # ── Routers ────────────────────────────────────────────────────────── #
    _src_dir = str(Path(__file__).resolve().parent.parent)
    if _src_dir not in sys.path:
        sys.path.insert(0, _src_dir)
    from api.v1.acquisition import router as acquisition_router  # noqa: PLC0415
    from api.v1.alerts import router as alerts_router  # noqa: PLC0415
    from api.v1.analysis import router as analysis_router  # noqa: PLC0415
    from api.v1.fundamentals import router as fundamentals_router  # noqa: PLC0415
    from api.v1.jobs import router as jobs_router  # noqa: PLC0415
    from api.v1.llm import router as llm_router  # noqa: PLC0415
    from api.v1.market import router as market_router  # noqa: PLC0415
    from api.v1.ml import router as ml_router  # noqa: PLC0415
    from api.v1.news import router as news_router  # noqa: PLC0415
    from api.v1.portfolio import router as portfolio_router  # noqa: PLC0415
    from api.v1.prediction import router as prediction_router  # noqa: PLC0415
    from api.v1.system import router as system_router  # noqa: PLC0415
    from api.v1.system import storage_router as storage_router  # noqa: PLC0415

    app.include_router(system_router, prefix="/api/v1")
    app.include_router(storage_router, prefix="/api/v1")
    app.include_router(market_router, prefix="/api/v1")
    app.include_router(analysis_router, prefix="/api/v1")
    app.include_router(prediction_router, prefix="/api/v1")
    app.include_router(acquisition_router, prefix="/api/v1")
    app.include_router(ml_router, prefix="/api/v1")
    app.include_router(news_router, prefix="/api/v1")
    app.include_router(llm_router, prefix="/api/v1")
    app.include_router(portfolio_router, prefix="/api/v1")
    app.include_router(alerts_router, prefix="/api/v1")
    app.include_router(fundamentals_router, prefix="/api/v1")
    app.include_router(jobs_router, prefix="/api/v1")

    @app.get("/ui/custom-theme.css", include_in_schema=False)
    def custom_theme_stylesheet() -> Response:
        """
        Serve editable external CSS theme overrides (`config/custom_theme.css`)
        without requiring Node.js rebuild or launcher recompilation.
        """
        theme_path = _resolve_custom_theme_path()
        css_text = ""
        if theme_path is not None and theme_path.is_file():
            with contextlib.suppress(OSError):
                css_text = theme_path.read_text(encoding="utf-8")
        return Response(
            content=css_text,
            status_code=200,
            media_type="text/css; charset=utf-8",
            headers={"Cache-Control": "no-cache"},
        )

    web_dist = _resolve_web_dist_dir()

    @app.get("/", include_in_schema=False, response_model=None)
    def root() -> Response | dict[str, str]:
        if web_dist is not None:
            from fastapi.responses import RedirectResponse

            return RedirectResponse(url="/ui/")
        return {
            "service": "Market Insight Engine",
            "version": APP_VERSION,
            "step": STEP_VERSION,
            "status": "ok",
        }

    if web_dist is not None:
        from fastapi.staticfiles import StaticFiles  # noqa: PLC0415

        app.mount("/ui", StaticFiles(directory=str(web_dist), html=True), name="ui")

    return app


def _resolve_app_root() -> Path:
    """Resolve runtime application root (`MIE_APP_ROOT` > repo/portable layout > cwd)."""
    env_root = os.getenv("MIE_APP_ROOT", "").strip()
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if candidate.is_dir():
            return candidate
    repo_root = Path(__file__).resolve().parent.parent.parent
    if (repo_root / "src").is_dir() or (repo_root / "config").is_dir():
        return repo_root
    return Path.cwd()


def _resolve_custom_theme_path() -> Path | None:
    """Resolve `config/custom_theme.css` under active app root for live UI theming."""
    env_theme = os.getenv("MIE_CUSTOM_THEME_PATH", "").strip()
    if env_theme:
        return Path(env_theme).expanduser().resolve()
    return _resolve_app_root() / "config" / "custom_theme.css"


def _resolve_web_dist_dir() -> Path | None:
    """Resolve built frontend dist dir across external hot-swap, source, and pkg layouts."""
    candidates: list[Path] = []
    env_dir = os.getenv("MIE_WEB_DIST_DIR")
    if env_dir:
        candidates.append(Path(env_dir).expanduser().resolve())
    candidates.append(_resolve_app_root() / "web" / "dist")
    candidates.append(Path(__file__).resolve().parent.parent.parent / "web" / "dist")
    candidates.append(Path.cwd() / "web" / "dist")
    candidates.append(Path(__file__).resolve().parent / "static" / "ui")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


_DEFAULT_APP: FastAPI | None = None


def __getattr__(name: str) -> Any:
    """Lazily instantiate `app` only when explicitly imported (avoids import side effects)."""
    if name == "app":
        global _DEFAULT_APP
        if _DEFAULT_APP is None:
            _DEFAULT_APP = create_app()
        return _DEFAULT_APP
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def run() -> None:
    """Entrypoint to launch API server bound to local host (default: 127.0.0.1)."""
    import uvicorn

    settings = get_settings()
    logger.info("Binding API to %s:%d", settings.host, settings.port)
    uvicorn.run(
        "api.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        reload=settings.is_development,
    )


if __name__ == "__main__":
    run()
