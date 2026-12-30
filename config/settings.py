"""
config/settings.py
~~~~~~~~~~~~~~~~~~
Centralized application configuration loaded via `pydantic-settings`.

Supports `.env` files and `MIE_*` environment variables, enforces safe
environment canonicalization (fail-closed on unknown environments), and holds
security settings (API auth, CORS, TrustedHost, rate limits, resource caps).
"""

from __future__ import annotations

import ctypes
import os
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CanonicalEnv = Literal["development", "test", "production", "unknown"]
IOProfile = Literal["hdd", "ssd", "auto"]
CompressionCodec = Literal["zstd", "snappy", "lz4", "uncompressed"]

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


@lru_cache(maxsize=8)
def _detect_storage_io_profile_cached(cache_key: str) -> Literal["hdd", "ssd"]:
    """Cached low-level rotational vs SSD detection keyed by drive/resolved path."""
    try:
        if os.name == "nt":
            drive = cache_key.rstrip("\\/")
            if not drive:
                return "hdd"
            windll = getattr(ctypes, "windll", None)
            if windll is None:
                return "hdd"
            kernel32 = windll.kernel32
            from ctypes import wintypes

            kernel32.CreateFileW.argtypes = [
                wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
            ]
            kernel32.CreateFileW.restype = wintypes.HANDLE
            kernel32.DeviceIoControl.argtypes = [
                wintypes.HANDLE, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD,
                wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(ctypes.c_uint32), wintypes.LPVOID,
            ]
            kernel32.DeviceIoControl.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL
            handle = kernel32.CreateFileW(
                f"\\\\.\\{drive}",
                0,
                0x00000001 | 0x00000002,
                None,
                3,
                0,
                None,
            )
            invalid_handle = ctypes.c_void_p(-1).value
            if not handle or handle == invalid_handle:
                return "hdd"
            try:
                class _StoragePropertyQuery(ctypes.Structure):
                    _fields_ = [
                        ("PropertyId", ctypes.c_uint32),
                        ("QueryType", ctypes.c_uint32),
                        ("AdditionalParameters", ctypes.c_ubyte * 1),
                    ]

                class _DeviceSeekPenaltyDescriptor(ctypes.Structure):
                    _fields_ = [
                        ("Version", ctypes.c_uint32),
                        ("Size", ctypes.c_uint32),
                        ("IncursSeekPenalty", ctypes.c_ubyte),
                    ]

                query = _StoragePropertyQuery(PropertyId=7, QueryType=0)
                out = _DeviceSeekPenaltyDescriptor()
                bytes_ret = ctypes.c_uint32(0)
                ok = kernel32.DeviceIoControl(
                    handle,
                    0x002D1400,
                    ctypes.byref(query),
                    ctypes.sizeof(query),
                    ctypes.byref(out),
                    ctypes.sizeof(out),
                    ctypes.byref(bytes_ret),
                    None,
                )
                if ok and bytes_ret.value >= ctypes.sizeof(out):
                    return "hdd" if bool(out.IncursSeekPenalty) else "ssd"
            finally:
                kernel32.CloseHandle(handle)
            return "hdd"

        # POSIX / Linux: inspect /sys/block/<dev>/queue/rotational when available
        sys_block = Path("/sys/block")
        if sys_block.is_dir():
            for rot_file in sys_block.glob("*/queue/rotational"):
                val = rot_file.read_text(encoding="utf-8").strip()
                if val == "1":
                    return "hdd"
    except Exception:
        return "hdd"
    return "hdd"


def detect_storage_io_profile(path: Path) -> Literal["hdd", "ssd"]:
    """
    Detect rotational vs SSD backing media cleanly without repeated syscalls.

    Prioritizes HDD safety: any unrecognized, virtual, or non-provably-SSD
    volume falls back conservatively to `"hdd"`.
    """
    try:
        resolved = path.expanduser().resolve()
        if os.name == "nt":
            drive = resolved.drive.rstrip("\\/").upper()
            if not drive:
                return "hdd"
            return _detect_storage_io_profile_cached(drive)
        return _detect_storage_io_profile_cached(str(resolved))
    except Exception:
        return "hdd"


class StorageSettings(BaseModel):
    """Structured storage tiering, SQLite tuning, and I/O queue configuration."""

    model_config = ConfigDict(frozen=True)

    io_profile: IOProfile = "auto"
    effective_io_profile: Literal["hdd", "ssd"] = "hdd"
    disk_quota_gb: float = 20.0
    hot_retention_days: int = 30
    intraday_retention_days: int = 30
    intraday_1m_retention_days: int = 5
    intraday_max_symbols: int = 50
    intraday_max_total_mb: int = 256
    intraday_on_demand_only: bool = True
    cold_bucket_count: int = 64
    sqlite_cache_mb: int = 64
    batch_commit_size: int = 50
    batch_flush_seconds: float = 2.0
    write_queue_max_size: int = 512
    compaction_compression: CompressionCodec = "zstd"


class AcquisitionSettings(BaseModel):
    """Structured multi-source channel routing and rate-limit governance settings (0.4.2)."""

    model_config = ConfigDict(frozen=True)

    provider_priority: list[str]
    history_provider_priority: list[str]
    fetch_concurrency: int
    provider_qps: float
    min_request_interval_seconds: float
    max_retries: int
    request_timeout_seconds: float
    batch_write_limit: int
    max_backfill_years: int
    em_cooldown_seconds: float = 300.0


def _resolve_app_base_dir() -> Path:
    """Resolve app root across portable launcher (`MIE_APP_ROOT`), source repo, or cwd."""
    env_root = os.getenv("MIE_APP_ROOT", "").strip()
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if candidate.is_dir():
            return candidate
    if (_PROJECT_ROOT / "pyproject.toml").exists() or (_PROJECT_ROOT / "src").is_dir():
        return _PROJECT_ROOT
    return Path.cwd()

_ENV_ALIASES: dict[str, CanonicalEnv] = {
    "dev": "development",
    "development": "development",
    "test": "test",
    "testing": "test",
    "prod": "production",
    "production": "production",
}

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def is_non_loopback_bind(host: object) -> bool:
    """Return True when `host` binds outside strict loopback (`127.0.0.1`/`localhost`/`::1`)."""
    if not isinstance(host, str):
        return False
    normalized = host.strip().lower().strip("[]")
    if not normalized:
        return False
    return normalized not in _LOOPBACK_HOSTS


def canonicalize_env_name(value: object) -> CanonicalEnv:
    """Map environment aliases cleanly; unrecognized or empty values become 'unknown'."""
    if not isinstance(value, str):
        return "unknown"
    return _ENV_ALIASES.get(value.strip().lower(), "unknown")


class Settings(BaseSettings):
    """Typed, immutable-at-runtime configuration for Market Insight Engine."""

    model_config = SettingsConfigDict(
        env_prefix="MIE_",
        env_file=(str(_PROJECT_ROOT / ".env"), ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # Application & Environment (Fail-closed on unknown)
    # ------------------------------------------------------------------ #
    env: CanonicalEnv = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    allow_mock_data: bool = False

    @field_validator("env", mode="before")
    @classmethod
    def canonicalize_env(cls, v: object) -> CanonicalEnv:
        """Map environment aliases cleanly; unrecognized values become 'unknown'."""
        return canonicalize_env_name(v)

    @model_validator(mode="after")
    def enforce_production_mock_isolation(self) -> Settings:
        """Deny mock/synthetic data unconditionally in production or unknown env."""
        if self.env in ("production", "unknown") and self.allow_mock_data:
            object.__setattr__(self, "allow_mock_data", False)
        return self

    # ------------------------------------------------------------------ #
    # Server & Host / CORS Security
    # ------------------------------------------------------------------ #
    host: str = "127.0.0.1"
    port: int = Field(default=8000, ge=1024, le=65535)
    allowed_hosts: list[str] = Field(
        default_factory=lambda: ["127.0.0.1", "localhost", "testserver"]
    )
    cors_origins: list[str] = Field(
        default_factory=lambda: [
            "http://localhost:5173",
            "http://127.0.0.1:5173",
            "http://localhost:3000",
            "http://127.0.0.1:3000",
            "http://localhost:8000",
            "http://127.0.0.1:8000",
        ]
    )
    trusted_proxies: list[str] = Field(default_factory=list)

    # ------------------------------------------------------------------ #
    # Authentication (Local Bearer Token / Tiered Enforcement)
    # ------------------------------------------------------------------ #
    api_token: SecretStr | None = None
    enforce_api_token: bool = False
    auth_require_for_reads: bool = False
    read_only_mode: bool = False

    # ------------------------------------------------------------------ #
    # API Rate Limiting
    # ------------------------------------------------------------------ #
    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    rate_limit_read_max: int = Field(default=120, ge=1)
    rate_limit_heavy_max: int = Field(default=20, ge=1)
    rate_limit_write_max: int = Field(default=10, ge=1)
    rate_limit_auth_fail_max: int = Field(default=10, ge=1)
    rate_limit_prediction_cooldown_seconds: int = Field(default=1, ge=1, le=3600)

    # ------------------------------------------------------------------ #
    # Input / Resource Guardrails
    # ------------------------------------------------------------------ #
    max_task_symbols: int = Field(default=100, ge=1, le=500)
    max_history_range_days: int = Field(default=7300, ge=1, le=10950)
    max_bars_limit: int = Field(default=5000, ge=1, le=10000)
    max_breadth_symbols: int = Field(default=5000, ge=1, le=10000)

    # ------------------------------------------------------------------ #
    # Data Storage & Unified Cache Root
    # ------------------------------------------------------------------ #
    data_root: Path = Path("./data")
    cache_root: Path = Path("./.cache")
    meta_db_path: Path | None = None

    @field_validator("meta_db_path", mode="before")
    @classmethod
    def normalize_empty_optional_path(cls, v: object) -> object:
        """Convert blank `.env` values like `MIE_META_DB_PATH=` to `None` instead of `Path('.')`."""
        if isinstance(v, str) and not v.strip():
            return None
        return v

    @field_validator("data_root", "cache_root", mode="before")
    @classmethod
    def resolve_relative_root(cls, v: str | Path) -> Path:
        p = Path(v).expanduser()
        if not p.is_absolute():
            return (_resolve_app_base_dir() / p).resolve()
        return p.resolve()

    @property
    def meta_db(self) -> Path:
        if self.meta_db_path:
            p = self.meta_db_path.expanduser()
            if not p.is_absolute():
                return (_resolve_app_base_dir() / p).resolve()
            return p.resolve()
        return self.data_root / "meta.db"

    @property
    def raw_dir(self) -> Path:
        return self.data_root / "raw"

    @property
    def parquet_dir(self) -> Path:
        return self.data_root / "parquet"

    @property
    def parquet_hot_dir(self) -> Path:
        return self.parquet_dir / "hot"

    @property
    def parquet_cold_dir(self) -> Path:
        return self.parquet_dir / "cold"

    @property
    def parquet_intraday_dir(self) -> Path:
        return self.parquet_dir / "intraday"

    @property
    def staging_dir(self) -> Path:
        return self.data_root / "staging"

    @property
    def production_dir(self) -> Path:
        return self.data_root / "production"

    @property
    def quarantine_dir(self) -> Path:
        return self.data_root / "quarantine"

    @property
    def models_dir(self) -> Path:
        return self.data_root / "models"

    @property
    def custom_models_dir(self) -> Path:
        return self.models_dir / "custom"

    @property
    def evaluations_dir(self) -> Path:
        return self.data_root / "evaluations"

    @property
    def runtime_token_path(self) -> Path:
        return self.cache_root / "runtime" / "api_token"

    # ------------------------------------------------------------------ #
    # Storage Tiering, SQLite WAL & I/O Queue Tuning (0.4.1)
    # ------------------------------------------------------------------ #
    storage_io_profile: IOProfile = "auto"
    storage_disk_quota_gb: float = Field(default=20.0, gt=0.0, le=10000.0)
    storage_disk_quota_hard_pct: float = Field(default=95.0, ge=50.0, le=100.0)
    storage_raw_archive_queue_max_size: int = Field(default=256, ge=8, le=4096)
    storage_hot_retention_days: int = Field(default=30, ge=1, le=3650)
    storage_intraday_retention_days: int = Field(default=30, ge=1, le=365)
    storage_intraday_1m_retention_days: int = Field(default=5, ge=1, le=30)
    storage_intraday_max_symbols: int = Field(default=50, ge=1, le=5000)
    storage_intraday_max_total_mb: int = Field(default=256, ge=16, le=10240)
    storage_intraday_on_demand_only: bool = True
    storage_cold_bucket_count: int = Field(default=64, ge=16, le=128)
    storage_sqlite_cache_mb: int = Field(default=64, ge=4, le=2048)
    storage_batch_commit_size: int = Field(default=50, ge=1, le=1000)
    storage_batch_flush_seconds: float = Field(default=2.0, gt=0.1, le=60.0)
    storage_write_queue_max_size: int = Field(default=512, ge=8, le=10000)
    storage_compaction_compression: CompressionCodec = "zstd"

    @property
    def effective_storage_io_profile(self) -> Literal["hdd", "ssd"]:
        if self.storage_io_profile == "auto":
            return detect_storage_io_profile(self.data_root)
        return self.storage_io_profile

    @property
    def storage(self) -> StorageSettings:
        """Structured read-only view of tiered storage & I/O configuration."""
        return StorageSettings(
            io_profile=self.storage_io_profile,
            effective_io_profile=self.effective_storage_io_profile,
            disk_quota_gb=self.storage_disk_quota_gb,
            hot_retention_days=self.storage_hot_retention_days,
            intraday_retention_days=self.storage_intraday_retention_days,
            intraday_1m_retention_days=self.storage_intraday_1m_retention_days,
            intraday_max_symbols=self.storage_intraday_max_symbols,
            intraday_max_total_mb=self.storage_intraday_max_total_mb,
            intraday_on_demand_only=self.storage_intraday_on_demand_only,
            cold_bucket_count=self.storage_cold_bucket_count,
            sqlite_cache_mb=self.storage_sqlite_cache_mb,
            batch_commit_size=self.storage_batch_commit_size,
            batch_flush_seconds=self.storage_batch_flush_seconds,
            write_queue_max_size=self.storage_write_queue_max_size,
            compaction_compression=self.storage_compaction_compression,
        )

    # ------------------------------------------------------------------ #
    # Multi-Source Acquisition Governance & Rate Limits (0.4.2)
    # ------------------------------------------------------------------ #
    acq_provider_priority: list[str] = Field(
        default_factory=lambda: ["baostock", "akshare", "yahoo", "tushare", "custom"]
    )
    acq_history_provider_priority: list[str] = Field(
        default_factory=lambda: ["baostock", "akshare", "yahoo", "tushare", "custom"]
    )
    acq_fetch_concurrency: int = Field(default=4, ge=1, le=32)
    acq_provider_qps: float = Field(default=2.0, gt=0.1, le=50.0)
    acq_min_request_interval_seconds: float = Field(default=0.25, ge=0.0, le=30.0)
    acq_max_retries: int = Field(default=3, ge=0, le=10)
    acq_request_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    acq_batch_write_limit: int = Field(default=500, ge=1, le=10000)
    acq_max_backfill_years: int = Field(default=20, ge=1, le=50)
    acq_em_cooldown_seconds: float = Field(default=300.0, ge=0.0, le=3600.0)
    proxy_url: str | None = None

    @property
    def acquisition(self) -> AcquisitionSettings:
        """Structured read-only view of multi-source channel & rate-limit settings."""
        return AcquisitionSettings(
            provider_priority=list(self.acq_provider_priority),
            history_provider_priority=list(self.acq_history_provider_priority),
            fetch_concurrency=self.acq_fetch_concurrency,
            provider_qps=self.acq_provider_qps,
            min_request_interval_seconds=self.acq_min_request_interval_seconds,
            max_retries=self.acq_max_retries,
            request_timeout_seconds=self.acq_request_timeout_seconds,
            batch_write_limit=self.acq_batch_write_limit,
            max_backfill_years=self.acq_max_backfill_years,
            em_cooldown_seconds=self.acq_em_cooldown_seconds,
        )

    # ------------------------------------------------------------------ #
    # Cache & Compute
    # ------------------------------------------------------------------ #
    cache_max_size: int = Field(default=256, ge=1)
    cache_ttl_seconds: int = Field(default=300, ge=0)
    max_worker_threads: int = Field(default=4, ge=0)
    prediction_max_concurrency: int = Field(default=2, ge=1, le=8)
    prediction_task_timeout_seconds: float = Field(default=60.0, ge=5.0, le=600.0)
    ml_max_concurrent_training: int = Field(default=1, ge=1, le=4)
    ml_plugin_timeout_seconds: int = Field(default=30, ge=1, le=300)
    max_cpu_percent: float = Field(default=75.0, ge=10.0, le=100.0)
    enable_gpu: bool = False
    news_retention_days: int = Field(default=90, ge=1, le=3650)
    scheduler_enabled: bool = True

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def ensure_data_dirs(self) -> None:
        """Create all data subdirectories if they do not already exist."""
        for d in (
            self.raw_dir,
            self.parquet_hot_dir,
            self.parquet_cold_dir,
            self.parquet_intraday_dir,
            self.staging_dir,
            self.production_dir,
            self.quarantine_dir,
            self.models_dir,
            self.custom_models_dir,
            self.evaluations_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)

    @property
    def is_development(self) -> bool:
        return self.env == "development"

    @property
    def is_production_or_unknown(self) -> bool:
        return self.env in ("production", "unknown")

    @property
    def mock_data_allowed(self) -> bool:
        return bool(self.allow_mock_data and self.env in ("development", "test"))

    @property
    def effective_auth_require_for_reads(self) -> bool:
        return bool(
            self.auth_require_for_reads
            and (is_non_loopback_bind(self.host) or self.enforce_api_token)
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the singleton Settings instance (cached after first call)."""
    return Settings()
