"""
config/settings.py
~~~~~~~~~~~~~~~~~~
Centralized application configuration loaded via `pydantic-settings`.

Supports `.env` files and `MIE_*` environment variables, enforces safe
environment canonicalization (fail-closed on unknown environments), and holds
security settings (API auth, CORS, TrustedHost, rate limits, resource caps).
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

CanonicalEnv = Literal["development", "test", "production", "unknown"]

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_app_base_dir() -> Path:
    """Resolve source repo root in source checkouts, or cwd when package-installed."""
    if (_PROJECT_ROOT / "pyproject.toml").exists():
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
    # Authentication (Local Bearer Token)
    # ------------------------------------------------------------------ #
    api_token: SecretStr | None = None
    auth_require_for_reads: bool = False

    # ------------------------------------------------------------------ #
    # API Rate Limiting
    # ------------------------------------------------------------------ #
    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=3600)
    rate_limit_read_max: int = Field(default=120, ge=1)
    rate_limit_heavy_max: int = Field(default=20, ge=1)
    rate_limit_write_max: int = Field(default=10, ge=1)
    rate_limit_auth_fail_max: int = Field(default=10, ge=1)
    rate_limit_prediction_cooldown_seconds: int = Field(default=3, ge=1, le=3600)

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
    def evaluations_dir(self) -> Path:
        return self.data_root / "evaluations"

    @property
    def runtime_token_path(self) -> Path:
        return self.cache_root / "runtime" / "api_token"

    # ------------------------------------------------------------------ #
    # Cache & Compute
    # ------------------------------------------------------------------ #
    cache_max_size: int = Field(default=256, ge=1)
    cache_ttl_seconds: int = Field(default=300, ge=0)
    max_worker_threads: int = Field(default=4, ge=0)
    prediction_max_concurrency: int = Field(default=2, ge=1, le=8)
    prediction_task_timeout_seconds: float = Field(default=60.0, ge=5.0, le=600.0)
    max_cpu_percent: float = Field(default=75.0, ge=10.0, le=100.0)
    enable_gpu: bool = False

    # ------------------------------------------------------------------ #
    # Helpers
    # ------------------------------------------------------------------ #
    def ensure_data_dirs(self) -> None:
        """Create all data subdirectories if they do not already exist."""
        for d in (
            self.raw_dir,
            self.staging_dir,
            self.production_dir,
            self.quarantine_dir,
            self.models_dir,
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
        return bool(self.auth_require_for_reads or self.env in ("production", "unknown"))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the singleton Settings instance (cached after first call)."""
    return Settings()
