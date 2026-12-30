"""Schema migration v19 (`v0.11.3`): append-only paper journal & reproducible research runs."""

from __future__ import annotations

import aiosqlite


async def _migrate_v19(conn: aiosqlite.Connection) -> None:
    """
    Version 19 extension (`v0.11.3`):
    - 3C: Append-only forward paper trading tables strictly separated from real portfolio tables:
      `paper_signals`, `paper_fills`, `paper_journal_state`, `paper_audit_log`.
    - 3D: Frozen reproducible `research_runs` table for deterministic report export & replay.
    """
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_signals (
                signal_id TEXT PRIMARY KEY,
                strategy_version TEXT NOT NULL,
                symbol TEXT NOT NULL,
                signal_date TEXT NOT NULL,
                generated_at TEXT NOT NULL,
                data_digest TEXT NOT NULL,
                model_id TEXT,
                params_json TEXT NOT NULL DEFAULT '{}',
                target_weight REAL NOT NULL,
                planned_entry_date TEXT,
                planned_exit_date TEXT,
                status TEXT NOT NULL DEFAULT 'PENDING',
                UNIQUE(strategy_version, symbol, signal_date)
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_paper_signals_strategy_date "
            "ON paper_signals(strategy_version, signal_date ASC);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_fills (
                fill_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                signal_id TEXT NOT NULL REFERENCES paper_signals(signal_id),
                strategy_version TEXT NOT NULL,
                symbol TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                side TEXT NOT NULL,
                quantity REAL NOT NULL,
                price REAL NOT NULL,
                fee REAL NOT NULL DEFAULT 0.0,
                status TEXT NOT NULL DEFAULT 'FILLED',
                reason TEXT NOT NULL DEFAULT '',
                recorded_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_paper_fills_strategy_date "
            "ON paper_fills(strategy_version, trade_date ASC, recorded_at ASC);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_journal_state (
                strategy_version TEXT PRIMARY KEY,
                frozen INTEGER NOT NULL DEFAULT 0,
                freeze_reason TEXT NOT NULL DEFAULT '',
                affected_range_json TEXT NOT NULL DEFAULT '{}',
                last_data_digest_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            """
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS paper_audit_log (
                event_id TEXT PRIMARY KEY,
                strategy_version TEXT NOT NULL,
                event_type TEXT NOT NULL,
                reason TEXT NOT NULL,
                details_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_paper_audit_strategy_time "
            "ON paper_audit_log(strategy_version, created_at DESC);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS research_runs (
                run_id TEXT PRIMARY KEY,
                report_type TEXT NOT NULL,
                data_snapshot_sha256 TEXT NOT NULL,
                title TEXT NOT NULL,
                basket_json TEXT NOT NULL DEFAULT '[]',
                params_json TEXT NOT NULL DEFAULT '{}',
                model_provenance_json TEXT NOT NULL DEFAULT '[]',
                metrics_json TEXT NOT NULL DEFAULT '{}',
                series_json TEXT NOT NULL DEFAULT '[]',
                trades_json TEXT NOT NULL DEFAULT '[]',
                engine_version TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_research_runs_created "
            "ON research_runs(created_at DESC);"
        )
