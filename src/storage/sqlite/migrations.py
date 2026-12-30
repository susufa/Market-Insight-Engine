"""Schema version registry and migration exports (`v1..v18`)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import aiosqlite

from storage.sqlite.migrations_v1_v8 import (
    _ensure_column,
    _migrate_v1,
    _migrate_v2,
    _migrate_v3,
    _migrate_v4,
    _migrate_v5,
    _migrate_v6,
    _migrate_v7,
    _migrate_v8,
)
from storage.sqlite.migrations_v9_v17 import (
    _detect_fts5_tokenizer,
    _migrate_v9,
    _migrate_v10,
    _migrate_v11,
    _migrate_v12,
    _migrate_v13,
    _migrate_v14,
    _migrate_v15,
    _migrate_v16,
    _migrate_v17,
)
from storage.sqlite.migrations_v18 import _migrate_v18
from storage.sqlite.migrations_v19 import _migrate_v19

LATEST_SCHEMA_VERSION: int = 19

DEFAULT_MAINTENANCE_SCHEDULES: tuple[dict[str, Any], ...] = (
    {
        "job_id": "auto_compaction",
        "enabled": 1,
        "interval_seconds": 3600,
        "cron_expr": None,
    },
    {
        "job_id": "intraday_prune",
        "enabled": 1,
        "interval_seconds": 3600,
        "cron_expr": None,
    },
    {
        "job_id": "retention_gc",
        "enabled": 1,
        "interval_seconds": 86400,
        "cron_expr": None,
    },
    {
        "job_id": "daily_market_sync",
        "enabled": 0,
        "interval_seconds": 86400,
        "cron_expr": "30 15 * * 1-5",
    },
    {
        "job_id": "news_semantic_index_sync",
        "enabled": 1,
        "interval_seconds": 900,
        "cron_expr": None,
    },
    {
        "job_id": "alert_rule_evaluator",
        "enabled": 1,
        "interval_seconds": 120,
        "cron_expr": None,
    },
    {
        "job_id": "fundamentals_sync",
        "enabled": 1,
        "interval_seconds": 86400,
        "cron_expr": None,
    },
    {
        "job_id": "macro_calendar_sync",
        "enabled": 1,
        "interval_seconds": 43200,
        "cron_expr": None,
    },
)


MIGRATIONS: tuple[tuple[int, Callable[[aiosqlite.Connection], Awaitable[None]]], ...] = (
    (1, _migrate_v1),
    (2, _migrate_v2),
    (3, _migrate_v3),
    (4, _migrate_v4),
    (5, _migrate_v5),
    (6, _migrate_v6),
    (7, _migrate_v7),
    (8, _migrate_v8),
    (9, _migrate_v9),
    (10, _migrate_v10),
    (11, _migrate_v11),
    (12, _migrate_v12),
    (13, _migrate_v13),
    (14, _migrate_v14),
    (15, _migrate_v15),
    (16, _migrate_v16),
    (17, _migrate_v17),
    (18, _migrate_v18),
    (19, _migrate_v19),
)

__all__ = [
    "DEFAULT_MAINTENANCE_SCHEDULES",
    "LATEST_SCHEMA_VERSION",
    "MIGRATIONS",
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
