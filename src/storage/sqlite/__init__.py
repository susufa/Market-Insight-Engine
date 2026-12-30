"""Modular SQLite WAL storage package (`v0.10.2`)."""

from __future__ import annotations

from storage.sqlite.connection import (
    BAR_COVERAGE_UPSERT_SQL,
    SECURITY_PLACEHOLDER_INSERT_SQL,
    build_placeholder_tuple,
)
from storage.sqlite.manager import SQLiteMetadataManager
from storage.sqlite.migrations import (
    DEFAULT_MAINTENANCE_SCHEDULES,
    LATEST_SCHEMA_VERSION,
    MIGRATIONS,
)

__all__ = [
    "BAR_COVERAGE_UPSERT_SQL",
    "DEFAULT_MAINTENANCE_SCHEDULES",
    "LATEST_SCHEMA_VERSION",
    "MIGRATIONS",
    "SECURITY_PLACEHOLDER_INSERT_SQL",
    "SQLiteMetadataManager",
    "build_placeholder_tuple",
]
