"""
storage/sqlite_meta.py
~~~~~~~~~~~~~~~~~~~~~~
Backward-compatible Facade re-exporting `SQLiteMetadataManager`, schema version
constants, and migration functions from the modular `storage.sqlite` package (`v0.10.2`).
"""

from __future__ import annotations

import time  # noqa: F401 - preserved for legacy patch compatibility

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
    _detect_fts5_tokenizer,
    _ensure_column,
    _migrate_v1,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v2,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v3,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v4,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v5,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v6,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v7,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v8,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v9,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v10,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v11,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v12,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v13,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v14,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v15,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v16,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v17,  # noqa: F401 - facade re-export in dynamic __all__
    _migrate_v18,  # noqa: F401 - facade re-export
    _migrate_v19,  # noqa: F401 - facade re-export
)

__all__ = [
    "BAR_COVERAGE_UPSERT_SQL",
    "DEFAULT_MAINTENANCE_SCHEDULES",
    "LATEST_SCHEMA_VERSION",
    "MIGRATIONS",
    "SECURITY_PLACEHOLDER_INSERT_SQL",
    "SQLiteMetadataManager",
    "build_placeholder_tuple",
    "_detect_fts5_tokenizer",
    "_ensure_column",
    "_migrate_v1",
    "_migrate_v2",
    "_migrate_v3",
    "_migrate_v4",
    "_migrate_v5",
    "_migrate_v6",
    "_migrate_v7",
    "_migrate_v8",
    "_migrate_v9",
    "_migrate_v10",
    "_migrate_v11",
    "_migrate_v12",
    "_migrate_v13",
    "_migrate_v14",
    "_migrate_v15",
    "_migrate_v16",
    "_migrate_v17",
    "_migrate_v18",
    "_migrate_v19",
]
