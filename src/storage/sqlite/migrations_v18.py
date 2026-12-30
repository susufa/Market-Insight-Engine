"""Schema migration v18 (`v0.10.5`): watchlist groups, chart drawings, ML batch metadata."""

from __future__ import annotations

import aiosqlite

from storage.sqlite.migrations_v1_v8 import _ensure_column


async def _migrate_v18(conn: aiosqlite.Connection) -> None:
    """
    Version 18 extension (`v0.10.5`):
    - B-1: Add optional `batch_id`, `batch_index`, `batch_total` to `ml_training_tasks`
    - B-2: Add `group_name` to `watchlist` with covering index
    - B-5: Add `chart_drawings` table keyed by `(symbol, timeframe)`
    """
    async with conn.cursor() as cur:
        # B-1: Persisted batch training queue metadata
        await _ensure_column(conn, "ml_training_tasks", "batch_id", "TEXT")
        await _ensure_column(
            conn, "ml_training_tasks", "batch_index", "INTEGER NOT NULL DEFAULT 0"
        )
        await _ensure_column(
            conn, "ml_training_tasks", "batch_total", "INTEGER NOT NULL DEFAULT 0"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_ml_training_tasks_batch "
            "ON ml_training_tasks(batch_id, batch_index);"
        )

        # B-2: Watchlist multi-group support
        await _ensure_column(
            conn,
            "watchlist",
            "group_name",
            "TEXT NOT NULL DEFAULT 'observation'",
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_watchlist_group_sort "
            "ON watchlist(group_name, sort_order, created_at);"
        )

        # B-5: Chart drawing persistence
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS chart_drawings (
                drawing_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL DEFAULT '1d',
                drawing_type TEXT NOT NULL,
                points_json TEXT NOT NULL,
                style_json TEXT NOT NULL DEFAULT '{}',
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_chart_drawings_sym_tf "
            "ON chart_drawings(symbol, timeframe, created_at ASC);"
        )
