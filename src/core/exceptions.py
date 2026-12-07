"""
core/exceptions.py
~~~~~~~~~~~~~~~~~~
Unified business exception hierarchy for Market Insight Engine.

Catching Strategy
-----------------
- Catch `MIEError` to handle any application-level error generically.
- Catch specific subclasses when you need targeted recovery logic.
- Never swallow exceptions silently; always log before re-raising or
  converting to an HTTP error response.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Any


class ErrorCode(StrEnum):
    """Authoritative machine-readable error codes shared across backend & UI."""

    # General & Validation
    MIE_ERROR = "MIE_ERROR"
    INVALID_REQUEST = "INVALID_REQUEST"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    NOT_FOUND = "NOT_FOUND"
    INTERNAL_ERROR = "INTERNAL_ERROR"

    # Auth & Rate Limiting
    AUTH_REQUIRED = "AUTH_REQUIRED"
    AUTH_INVALID_TOKEN = "AUTH_INVALID_TOKEN"
    AUTH_LOCKED = "AUTH_LOCKED"
    RATE_LIMIT_EXCEEDED = "RATE_LIMIT_EXCEEDED"

    # Data Sources & Acquisition
    DATA_SOURCE_UNAVAILABLE = "DATA_SOURCE_UNAVAILABLE"
    DATA_SOURCE_RATE_LIMITED = "DATA_SOURCE_RATE_LIMITED"
    DATA_SOURCE_SSL_ERROR = "DATA_SOURCE_SSL_ERROR"
    DATA_SOURCE_SCHEMA_CHANGED = "DATA_SOURCE_SCHEMA_CHANGED"
    NO_LOCAL_DATA = "NO_LOCAL_DATA"

    # Quality & Storage
    DATA_QUALITY_REJECTED = "DATA_QUALITY_REJECTED"
    DATA_LEAKAGE_DETECTED = "DATA_LEAKAGE_DETECTED"
    STORAGE_ATOMIC_WRITE_FAILED = "STORAGE_ATOMIC_WRITE_FAILED"
    STORAGE_CORRUPTION = "STORAGE_CORRUPTION"
    STORAGE_DISK_SPACE_LOW = "STORAGE_DISK_SPACE_LOW"

    # Prediction & Compute
    MODEL_INTEGRITY_ERROR = "MODEL_INTEGRITY_ERROR"
    PREDICTION_POOL_EXHAUSTED = "PREDICTION_POOL_EXHAUSTED"
    PREDICTION_TIMEOUT = "PREDICTION_TIMEOUT"
    SMALL_SAMPLE_WARNING = "SMALL_SAMPLE_WARNING"
    GPU_UNAVAILABLE = "GPU_UNAVAILABLE"
    GPU_OOM = "GPU_OOM"

    # Cloud LLM Gateway Triage (`0.7.5.5`)
    LLM_NETWORK_PROXY_REQUIRED = "llm_network_proxy_required"
    LLM_INVALID_API = "llm_invalid_api"
    LLM_RATE_LIMITED = "llm_rate_limited"
    LLM_UPSTREAM_ERROR = "llm_upstream_error"


class MIEError(Exception):
    """Root exception for all Market Insight Engine errors."""

    def __init__(
        self,
        message: str,
        code: str = ErrorCode.MIE_ERROR,
        *,
        meta: dict[str, Any] | None = None,
        http_status: int | None = None,
    ) -> None:
        super().__init__(message)
        self.code = str(code)
        self.message = message
        self.meta: dict[str, Any] = dict(meta) if meta else {}
        self.http_status = http_status

    def __repr__(self) -> str:
        return f"{type(self).__name__}(code={self.code!r}, message={self.message!r})"


# ── Data Source & Ingestion ─────────────────────────────────────────────── #


class DataSourceError(MIEError):
    """Base for all external data source failures."""


class DataSourceUnavailableError(DataSourceError):
    """Data source is unreachable (network timeout, 5xx, etc.)."""

    def __init__(self, source_id: str, detail: str = "") -> None:
        super().__init__(
            message=f"Data source '{source_id}' is unavailable. {detail}".strip(),
            code=ErrorCode.DATA_SOURCE_UNAVAILABLE,
            meta={"source_id": source_id},
            http_status=503,
        )
        self.source_id = source_id


class DataSourceRateLimitError(DataSourceError):
    """Request was rejected due to rate limiting (429 / soft-block)."""

    def __init__(self, source_id: str, retry_after: float | None = None) -> None:
        msg = f"Rate limited by '{source_id}'."
        if retry_after:
            msg += f" Retry after {retry_after:.1f}s."
        super().__init__(
            message=msg,
            code=ErrorCode.DATA_SOURCE_RATE_LIMITED,
            meta={"source_id": source_id, "retry_after": retry_after},
            http_status=429,
        )
        self.source_id = source_id
        self.retry_after = retry_after


class DataSourceSSLError(DataSourceError):
    """TLS / SSL handshake or certificate verification failed for an upstream provider."""

    def __init__(self, source_id: str, detail: str = "") -> None:
        super().__init__(
            message=f"SSL/TLS verification failed for '{source_id}'. {detail}".strip(),
            code=ErrorCode.DATA_SOURCE_SSL_ERROR,
            meta={"source_id": source_id},
            http_status=502,
        )
        self.source_id = source_id


class DataSourceSchemaChangedError(DataSourceError):
    """External API returned unexpected fields or structure (breaking change)."""

    def __init__(self, source_id: str, detail: str = "") -> None:
        super().__init__(
            message=f"Schema change detected in '{source_id}'. {detail}".strip(),
            code=ErrorCode.DATA_SOURCE_SCHEMA_CHANGED,
            meta={"source_id": source_id},
            http_status=502,
        )
        self.source_id = source_id


# ── Data Quality ────────────────────────────────────────────────────────── #


class DataQualityError(MIEError):
    """Data failed quality gate and was rejected."""

    def __init__(self, symbol: str, reason: str) -> None:
        super().__init__(
            message=f"Quality check failed for '{symbol}': {reason}",
            code=ErrorCode.DATA_QUALITY_REJECTED,
            meta={"symbol": symbol},
            http_status=422,
        )
        self.symbol = symbol


class DataLeakageDetectedError(MIEError):
    """
    Future information leakage detected in time-series feature computation.
    Raised by anti-leakage guards in the model / analysis layer.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(
            message=f"Point-in-time violation (data leakage): {detail}",
            code=ErrorCode.DATA_LEAKAGE_DETECTED,
            http_status=500,
        )


# ── Storage ─────────────────────────────────────────────────────────────── #


class StorageError(MIEError):
    """Base for local storage failures."""


class AtomicWriteError(StorageError):
    """Atomic rename / commit to production zone failed."""

    def __init__(self, path: str, detail: str = "") -> None:
        super().__init__(
            message=f"Atomic write failed for '{path}'. {detail}".strip(),
            code=ErrorCode.STORAGE_ATOMIC_WRITE_FAILED,
            http_status=500,
        )


class StorageCorruptionError(StorageError):
    """Stored file failed integrity check (checksum mismatch, truncation)."""

    def __init__(self, path: str) -> None:
        super().__init__(
            message=f"Integrity check failed: '{path}' may be corrupted.",
            code=ErrorCode.STORAGE_CORRUPTION,
            http_status=500,
        )


class DiskSpaceLowError(StorageError):
    """Available disk space has fallen below the safety threshold."""

    def __init__(self, available_gb: float, threshold_gb: float) -> None:
        super().__init__(
            message=(
                f"Disk space low: {available_gb:.2f} GB available, "
                f"threshold is {threshold_gb:.2f} GB."
            ),
            code=ErrorCode.STORAGE_DISK_SPACE_LOW,
            meta={"available_gb": available_gb, "threshold_gb": threshold_gb},
            http_status=507,
        )


# ── Hardware / Resource ─────────────────────────────────────────────────── #


class ResourceError(MIEError):
    """Base for local hardware / compute resource failures."""


class GPUUnavailableError(ResourceError):
    """GPU requested but not available; caller should fall back to CPU."""

    def __init__(self, reason: str = "No CUDA-capable GPU detected.") -> None:
        super().__init__(
            message=reason,
            code=ErrorCode.GPU_UNAVAILABLE,
            http_status=503,
        )


class GPUOutOfMemoryError(ResourceError):
    """GPU ran out of VRAM during model execution."""

    def __init__(self, model_name: str = "") -> None:
        msg = "GPU out of memory"
        if model_name:
            msg += f" while running '{model_name}'"
        super().__init__(
            message=msg + ". Fallback to CPU.",
            code=ErrorCode.GPU_OOM,
            meta={"model_name": model_name} if model_name else {},
            http_status=503,
        )


# ── API / Validation ────────────────────────────────────────────────────── #


class InvalidRequestError(MIEError):
    """API received invalid or logically inconsistent parameters."""

    def __init__(self, detail: str) -> None:
        super().__init__(
            message=detail,
            code=ErrorCode.INVALID_REQUEST,
            http_status=422,
        )


class ModelIntegrityError(MIEError):
    """Persisted model artifact failed path containment, schema, or SHA-256 integrity checks."""

    def __init__(self, detail: str) -> None:
        super().__init__(
            message=detail,
            code=ErrorCode.MODEL_INTEGRITY_ERROR,
            http_status=500,
        )


class NotFoundError(MIEError):
    """Requested resource (security, bar data, model) does not exist."""

    def __init__(self, resource: str, identifier: str) -> None:
        super().__init__(
            message=f"{resource} '{identifier}' not found.",
            code=ErrorCode.NOT_FOUND,
            meta={"resource": resource, "identifier": identifier},
            http_status=404,
        )
        self.resource = resource
        self.identifier = identifier


class NoLocalDataError(NotFoundError):
    """Requested symbol has no locally persisted historical market bars."""

    def __init__(self, symbol: str, detail: str = "") -> None:
        msg = f"No local historical data found for '{symbol}'."
        if detail:
            msg = f"{msg} {detail}"
        MIEError.__init__(
            self,
            message=msg,
            code=ErrorCode.NO_LOCAL_DATA,
            meta={"symbol": symbol},
            http_status=404,
        )
        self.resource = "Market data"
        self.identifier = symbol
        self.symbol = symbol


class LLMGatewayError(MIEError):
    """Structured Cloud LLM Gateway invocation failure with machine triage error_code."""

    def __init__(
        self,
        error_code: str,
        message: str,
        *,
        http_status: int = 422,
        provider_preset: str = "",
        meta: dict[str, Any] | None = None,
    ) -> None:
        merged_meta: dict[str, Any] = dict(meta) if meta else {}
        merged_meta["error_code"] = error_code
        if provider_preset:
            merged_meta["provider_preset"] = provider_preset
        super().__init__(
            message=message,
            code=error_code,
            meta=merged_meta,
            http_status=http_status,
        )
        self.error_code = error_code
