from __future__ import annotations

import contextlib
import json
import sqlite3
from datetime import UTC, datetime
from typing import Any, Literal

import aiosqlite

from storage.sqlite.migrations_v1_v8 import _ensure_column

DEFAULT_MAINTENANCE_SCHEDULES: tuple[dict[str, Any], ...] = (
    {"job_id": "auto_compaction", "enabled": 1, "interval_seconds": 3600, "cron_expr": None},
    {"job_id": "intraday_prune", "enabled": 1, "interval_seconds": 3600, "cron_expr": None},
    {"job_id": "retention_gc", "enabled": 1, "interval_seconds": 86400, "cron_expr": None},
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
    {"job_id": "alert_rule_evaluator", "enabled": 1, "interval_seconds": 120, "cron_expr": None},
    {"job_id": "fundamentals_sync", "enabled": 1, "interval_seconds": 86400, "cron_expr": None},
    {"job_id": "macro_calendar_sync", "enabled": 1, "interval_seconds": 43200, "cron_expr": None},
)


async def _migrate_v9(conn: aiosqlite.Connection) -> None:
    """
    Version 9 extension: add private local portfolio ledger tables
    (`portfolio_accounts`, `portfolio_trades`, `portfolio_positions`).
    All monetary values/prices/quantities persist as exact decimal TEXT strings.
    """
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_accounts (
                account_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                base_currency TEXT NOT NULL DEFAULT 'CNY',
                initial_cash TEXT NOT NULL DEFAULT '0',
                available_cash TEXT NOT NULL DEFAULT '0',
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_trades (
                trade_id TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                trade_type TEXT NOT NULL,
                symbol TEXT NOT NULL DEFAULT '',
                currency TEXT NOT NULL DEFAULT 'CNY',
                price TEXT NOT NULL DEFAULT '0',
                quantity TEXT NOT NULL DEFAULT '0',
                fee TEXT NOT NULL DEFAULT '0',
                fx_rate_override TEXT,
                trade_date TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(account_id) REFERENCES portfolio_accounts(account_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_portfolio_trades_account_date "
            "ON portfolio_trades(account_id, trade_date ASC, created_at ASC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_portfolio_trades_symbol "
            "ON portfolio_trades(symbol);"
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_positions (
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                currency TEXT NOT NULL,
                region TEXT NOT NULL DEFAULT 'CN',
                quantity TEXT NOT NULL,
                avg_cost TEXT NOT NULL,
                latest_price TEXT NOT NULL,
                market_value TEXT NOT NULL,
                market_value_base TEXT NOT NULL,
                unrealized_pnl TEXT NOT NULL,
                unrealized_pnl_base TEXT NOT NULL,
                unrealized_pnl_pct TEXT NOT NULL,
                realized_pnl TEXT NOT NULL DEFAULT '0',
                weight_pct TEXT NOT NULL,
                price_source TEXT NOT NULL DEFAULT 'market',
                updated_at TEXT NOT NULL,
                PRIMARY KEY(account_id, symbol),
                FOREIGN KEY(account_id) REFERENCES portfolio_accounts(account_id) ON DELETE CASCADE
            );
            """
        )


async def _migrate_v10(conn: aiosqlite.Connection) -> None:
    """
    Version 10 extension: add private local portfolio risk concentration thresholds
    (`portfolio_risk_settings`) and per-symbol soft take-profit / stop-loss price
    alerts (`portfolio_price_alerts`).
    """
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_risk_settings (
                setting_id TEXT PRIMARY KEY DEFAULT 'default',
                max_single_weight_pct TEXT NOT NULL DEFAULT '30.00',
                max_sector_weight_pct TEXT NOT NULL DEFAULT '50.00',
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_price_alerts (
                account_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                take_profit_price TEXT,
                stop_loss_price TEXT,
                notes TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY(account_id, symbol),
                FOREIGN KEY(account_id) REFERENCES portfolio_accounts(account_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_portfolio_price_alerts_symbol "
            "ON portfolio_price_alerts(symbol);"
        )


async def _detect_fts5_tokenizer(
    conn: aiosqlite.Connection,
) -> Literal["trigram", "unicode61"] | None:
    """Probe available SQLite FTS5 tokenizer preferring `trigram`, falling back to `unicode61`."""
    for tok in ("trigram", "unicode61"):
        try:
            await conn.execute(
                f"CREATE VIRTUAL TABLE IF NOT EXISTS __mie_fts5_probe "
                f"USING fts5(sample, tokenize='{tok}');"
            )
            await conn.execute("DROP TABLE IF EXISTS __mie_fts5_probe;")
            return tok
        except sqlite3.OperationalError:
            with contextlib.suppress(Exception):
                await conn.execute("DROP TABLE IF EXISTS __mie_fts5_probe;")
    return None


async def _migrate_v11(conn: aiosqlite.Connection) -> None:
    """
    Version 11 extension (`v0.9.2`):
    - Normalized `news_item_symbols` junction table + backfill from JSON
    - `news_items.latest_analysis_id` + `idx_news_analyses_news_created` eliminating ROW_NUMBER()
    - `idx_bar_coverage_tf_end` covering incremental freshness scans
    - `acquisition_tasks.skipped_symbols` materialized column eliminating subqueries
    - External-content FTS5 virtual tables (`securities_fts`, `news_fts`) + sync triggers
    """
    async with conn.cursor() as cur:
        # 1. Normalized news symbol junction table
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS news_item_symbols (
                news_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                PRIMARY KEY (news_id, symbol),
                FOREIGN KEY (news_id) REFERENCES news_items(news_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_news_item_symbols_symbol "
            "ON news_item_symbols(symbol, news_id);"
        )

        # Backfill existing news_item_symbols from related_symbols_json
        await cur.execute("SELECT news_id, related_symbols_json FROM news_items;")
        news_sym_rows = await cur.fetchall()
        junction_pairs: list[tuple[str, str]] = []
        for nid, raw_json in news_sym_rows:
            if not nid or not raw_json:
                continue
            with contextlib.suppress(Exception):
                parsed = json.loads(str(raw_json))
                if isinstance(parsed, list):
                    for raw_sym in parsed:
                        clean_s = str(raw_sym or "").strip().upper()
                        if clean_s:
                            junction_pairs.append((str(nid), clean_s))
        if junction_pairs:
            await cur.executemany(
                "INSERT OR IGNORE INTO news_item_symbols (news_id, symbol) VALUES (?, ?);",
                junction_pairs,
            )

        # 2. Latest analysis pointer & covering index
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_news_analyses_news_created "
            "ON news_analyses(news_id, created_at DESC, analysis_id DESC);"
        )
        await cur.execute("PRAGMA table_info(news_items);")
        news_cols = {str(r[1]) for r in await cur.fetchall()}
        if "latest_analysis_id" not in news_cols:
            await cur.execute("ALTER TABLE news_items ADD COLUMN latest_analysis_id TEXT;")
        await cur.execute(
            """
            UPDATE news_items
            SET latest_analysis_id = (
                SELECT a.analysis_id
                FROM news_analyses a
                WHERE a.news_id = news_items.news_id
                ORDER BY a.created_at DESC, a.analysis_id DESC
                LIMIT 1
            )
            WHERE EXISTS (
                SELECT 1 FROM news_analyses a WHERE a.news_id = news_items.news_id
            );
            """
        )

        # 3. Composite bar_coverage index
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_bar_coverage_tf_end "
            "ON bar_coverage(timeframe, end_date);"
        )

        # 4. Materialized skipped_symbols counter on acquisition_tasks
        await cur.execute("PRAGMA table_info(acquisition_tasks);")
        task_cols = {str(r[1]) for r in await cur.fetchall()}
        if "skipped_symbols" not in task_cols:
            await cur.execute(
                "ALTER TABLE acquisition_tasks "
                "ADD COLUMN skipped_symbols INTEGER NOT NULL DEFAULT 0;"
            )
        await cur.execute(
            """
            UPDATE acquisition_tasks
            SET skipped_symbols = (
                SELECT COUNT(*) FROM acquisition_checkpoints c
                WHERE c.task_id = acquisition_tasks.task_id AND c.status = 'skipped'
            );
            """
        )

    # 5. FTS5 virtual tables (`securities_fts`, `news_fts`) + sync triggers
    tok = await _detect_fts5_tokenizer(conn)
    if tok is not None:
        async with conn.cursor() as cur:
            await cur.execute(
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS securities_fts USING fts5(
                    symbol, name, en_name, pinyin_initials, industry,
                    content='securities',
                    content_rowid='rowid',
                    tokenize='{tok}'
                );
                """
            )
            await cur.execute(
                """
                CREATE TRIGGER IF NOT EXISTS securities_ai AFTER INSERT ON securities BEGIN
                    INSERT INTO securities_fts(
                        rowid, symbol, name, en_name, pinyin_initials, industry
                    ) VALUES (
                        new.rowid, new.symbol, new.name, new.en_name,
                        new.pinyin_initials, new.industry
                    );
                END;
                """
            )
            await cur.execute(
                """
                CREATE TRIGGER IF NOT EXISTS securities_ad AFTER DELETE ON securities BEGIN
                    INSERT INTO securities_fts(
                        securities_fts, rowid, symbol, name, en_name, pinyin_initials, industry
                    ) VALUES (
                        'delete', old.rowid, old.symbol, old.name, old.en_name,
                        old.pinyin_initials, old.industry
                    );
                END;
                """
            )
            await cur.execute(
                """
                CREATE TRIGGER IF NOT EXISTS securities_au
                AFTER UPDATE OF symbol, name, en_name, pinyin_initials, industry
                ON securities BEGIN
                    INSERT INTO securities_fts(
                        securities_fts, rowid, symbol, name, en_name, pinyin_initials, industry
                    ) VALUES (
                        'delete', old.rowid, old.symbol, old.name, old.en_name,
                        old.pinyin_initials, old.industry
                    );
                    INSERT INTO securities_fts(
                        rowid, symbol, name, en_name, pinyin_initials, industry
                    ) VALUES (
                        new.rowid, new.symbol, new.name, new.en_name,
                        new.pinyin_initials, new.industry
                    );
                END;
                """
            )
            await cur.execute("INSERT INTO securities_fts(securities_fts) VALUES('rebuild');")

            await cur.execute(
                f"""
                CREATE VIRTUAL TABLE IF NOT EXISTS news_fts USING fts5(
                    title, summary, source_name,
                    content='news_items',
                    content_rowid='rowid',
                    tokenize='{tok}'
                );
                """
            )
            await cur.execute(
                """
                CREATE TRIGGER IF NOT EXISTS news_items_ai AFTER INSERT ON news_items BEGIN
                    INSERT INTO news_fts(rowid, title, summary, source_name)
                    VALUES (new.rowid, new.title, new.summary, new.source_name);
                END;
                """
            )
            await cur.execute(
                """
                CREATE TRIGGER IF NOT EXISTS news_items_ad AFTER DELETE ON news_items BEGIN
                    INSERT INTO news_fts(news_fts, rowid, title, summary, source_name)
                    VALUES ('delete', old.rowid, old.title, old.summary, old.source_name);
                END;
                """
            )
            await cur.execute(
                """
                CREATE TRIGGER IF NOT EXISTS news_items_au
                AFTER UPDATE OF title, summary, source_name ON news_items BEGIN
                    INSERT INTO news_fts(news_fts, rowid, title, summary, source_name)
                    VALUES ('delete', old.rowid, old.title, old.summary, old.source_name);
                    INSERT INTO news_fts(rowid, title, summary, source_name)
                    VALUES (new.rowid, new.title, new.summary, new.source_name);
                END;
                """
            )
            await cur.execute("INSERT INTO news_fts(news_fts) VALUES('rebuild');")


async def _migrate_v12(conn: aiosqlite.Connection) -> None:
    """
    Version 12 extension (`v0.9.3`):
    - Persistent `maintenance_schedules` job config & runtime telemetry
    - Persistent `quality_reports` audit history
    - Persistent `quarantine_records` workflow table (QUARANTINED/RELEASED/REFETCHED/DISMISSED)
    """
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS maintenance_schedules (
                job_id TEXT PRIMARY KEY,
                enabled INTEGER NOT NULL DEFAULT 1,
                interval_seconds INTEGER NOT NULL DEFAULT 3600,
                cron_expr TEXT,
                last_run_at TEXT,
                next_run_at TEXT,
                last_status TEXT NOT NULL DEFAULT 'IDLE',
                last_summary_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            """
        )
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        for spec in DEFAULT_MAINTENANCE_SCHEDULES:
            await cur.execute(
                """
                INSERT OR IGNORE INTO maintenance_schedules (
                    job_id, enabled, interval_seconds, cron_expr, last_status,
                    last_summary_json, updated_at
                ) VALUES (?, ?, ?, ?, 'IDLE', '{}', ?);
                """,
                (
                    spec["job_id"],
                    int(spec["enabled"]),
                    int(spec["interval_seconds"]),
                    spec["cron_expr"],
                    now_iso,
                ),
            )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS quality_reports (
                report_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                status TEXT NOT NULL,
                total_bars_checked INTEGER NOT NULL DEFAULT 0,
                violation_count INTEGER NOT NULL DEFAULT 0,
                violations_json TEXT NOT NULL DEFAULT '[]',
                checked_at TEXT NOT NULL,
                source_id TEXT NOT NULL DEFAULT '',
                quarantine_id TEXT
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_quality_reports_checked "
            "ON quality_reports(checked_at DESC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_quality_reports_symbol "
            "ON quality_reports(symbol, timeframe, checked_at DESC);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS quarantine_records (
                quarantine_id TEXT PRIMARY KEY,
                report_id TEXT,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                provider_id TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'QUARANTINED',
                row_count INTEGER NOT NULL DEFAULT 0,
                reason_summary TEXT NOT NULL DEFAULT '',
                violations_json TEXT NOT NULL DEFAULT '[]',
                parquet_path TEXT,
                report_path TEXT,
                created_at TEXT NOT NULL,
                resolved_at TEXT,
                resolution_note TEXT
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_quarantine_status_created "
            "ON quarantine_records(status, created_at DESC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_quarantine_symbol "
            "ON quarantine_records(symbol, created_at DESC);"
        )


async def _migrate_v13(conn: aiosqlite.Connection) -> None:
    """
    Version 13 extension (`v0.9.7`):
    - Add `cost_method` (`weighted_avg` | `fifo`) onto `portfolio_accounts`
    - Add persistent `portfolio_nav_cache` table keyed by epoch & method
    """
    await _ensure_column(
        conn,
        "portfolio_accounts",
        "cost_method",
        "TEXT NOT NULL DEFAULT 'weighted_avg'",
    )
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS portfolio_nav_cache (
                cache_key TEXT PRIMARY KEY,
                account_id TEXT NOT NULL,
                cost_method TEXT NOT NULL,
                benchmark TEXT NOT NULL,
                write_epoch INTEGER NOT NULL DEFAULT 0,
                payload_json TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                FOREIGN KEY(account_id) REFERENCES portfolio_accounts(account_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_portfolio_nav_cache_account "
            "ON portfolio_nav_cache(account_id, write_epoch DESC);"
        )


async def _migrate_v14(conn: aiosqlite.Connection) -> None:
    """
    Version 14 extension (`v0.9.8`):
    - Add `news_semantic_index_meta` watermark/telemetry table
    - Register `news_semantic_index_sync` maintenance schedule
    """
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS news_semantic_index_meta (
                index_id TEXT PRIMARY KEY,
                backend TEXT NOT NULL DEFAULT 'tfidf_svd',
                indexed_count INTEGER NOT NULL DEFAULT 0,
                dimensions INTEGER NOT NULL DEFAULT 0,
                vocab_size INTEGER NOT NULL DEFAULT 0,
                content_digest TEXT NOT NULL DEFAULT '',
                dirty INTEGER NOT NULL DEFAULT 1,
                last_indexed_at TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            INSERT OR IGNORE INTO news_semantic_index_meta (
                index_id, backend, indexed_count, dimensions, vocab_size,
                content_digest, dirty, last_indexed_at, updated_at
            ) VALUES ('default', 'tfidf_svd', 0, 0, 0, '', 1, NULL, ?);
            """,
            (now_iso,),
        )
        await cur.execute(
            """
            INSERT OR IGNORE INTO maintenance_schedules (
                job_id, enabled, interval_seconds, cron_expr, last_status,
                last_summary_json, updated_at
            ) VALUES ('news_semantic_index_sync', 1, 900, NULL, 'IDLE', '{}', ?);
            """,
            (now_iso,),
        )


async def _migrate_v15(conn: aiosqlite.Connection) -> None:
    """
    Version 15 extension (`v0.9.9`):
    - Add `alert_rules` and `alert_events` tables for the local 4-rule Alert Engine
    - Register `alert_rule_evaluator` maintenance schedule
    """
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_rules (
                rule_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                rule_type TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                params_json TEXT NOT NULL DEFAULT '{}',
                cooldown_minutes INTEGER NOT NULL DEFAULT 60,
                desktop_notify INTEGER NOT NULL DEFAULT 0,
                last_triggered_at TEXT,
                last_observed_value TEXT,
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_alert_rules_symbol_enabled "
            "ON alert_rules(symbol, enabled);"
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS alert_events (
                event_id TEXT PRIMARY KEY,
                rule_id TEXT,
                symbol TEXT NOT NULL,
                rule_type TEXT NOT NULL,
                severity TEXT NOT NULL DEFAULT 'info',
                title TEXT NOT NULL,
                message TEXT NOT NULL,
                observed_value TEXT,
                payload_json TEXT NOT NULL DEFAULT '{}',
                is_read INTEGER NOT NULL DEFAULT 0,
                triggered_at TEXT NOT NULL,
                read_at TEXT,
                FOREIGN KEY (rule_id) REFERENCES alert_rules(rule_id) ON DELETE SET NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_alert_events_triggered "
            "ON alert_events(triggered_at DESC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_alert_events_unread "
            "ON alert_events(is_read, triggered_at DESC);"
        )
        await cur.execute(
            """
            INSERT OR IGNORE INTO maintenance_schedules (
                job_id, enabled, interval_seconds, cron_expr, last_status,
                last_summary_json, updated_at
            ) VALUES ('alert_rule_evaluator', 1, 120, NULL, 'IDLE', '{}', ?);
            """,
            (now_iso,),
        )


async def _migrate_v16(conn: aiosqlite.Connection) -> None:
    """
    Version 16 extension (`v0.9.10`):
    - Add `audit_logs` table for structured redacted operational auditing
    - Add `security_state` KV table for persisted PIN hash & read-only mode flag
    - Add `plugin_trust` table for zero-trust SHA-256 / Ed25519 plugin pinning
    """
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                action TEXT NOT NULL,
                target TEXT NOT NULL DEFAULT '',
                actor_ip TEXT NOT NULL DEFAULT '',
                client_info TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'success',
                detail_json TEXT NOT NULL DEFAULT '{}'
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_logs_timestamp "
            "ON audit_logs(timestamp DESC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_logs_action_status "
            "ON audit_logs(action, status, timestamp DESC);"
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS security_state (
                key TEXT PRIMARY KEY,
                value_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS plugin_trust (
                plugin_id TEXT PRIMARY KEY,
                sha256 TEXT NOT NULL,
                signature TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'trusted',
                trusted_at TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )


async def _migrate_v17(conn: aiosqlite.Connection) -> None:
    """
    Version 17 extension (`v0.9.11`):
    - Add `fundamentals_snapshots` and `index_constituents` tables
    - Add `macro_calendar_events` table with unique `event_key`
    - Register low-frequency `fundamentals_sync` & `macro_calendar_sync` schedules
    """
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS fundamentals_snapshots (
                symbol TEXT PRIMARY KEY,
                as_of_date TEXT NOT NULL,
                pe_ttm REAL,
                pb REAL,
                ps_ttm REAL,
                dividend_yield REAL,
                roe REAL,
                revenue_yoy REAL,
                net_income_yoy REAL,
                market_cap REAL,
                float_market_cap REAL,
                eps_ttm REAL,
                bvps REAL,
                currency TEXT NOT NULL DEFAULT 'CNY',
                source TEXT NOT NULL DEFAULT 'offline',
                raw_json TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS index_constituents (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                index_symbol TEXT NOT NULL,
                constituent_symbol TEXT NOT NULL,
                constituent_name TEXT NOT NULL DEFAULT '',
                weight_pct REAL,
                effective_date TEXT NOT NULL,
                change_type TEXT NOT NULL DEFAULT 'held',
                source TEXT NOT NULL DEFAULT 'offline',
                updated_at TEXT NOT NULL,
                UNIQUE(index_symbol, constituent_symbol, effective_date)
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_index_constituents_lookup "
            "ON index_constituents(index_symbol, effective_date DESC);"
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS macro_calendar_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_key TEXT UNIQUE NOT NULL,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                country_or_market TEXT NOT NULL DEFAULT 'US',
                symbol TEXT,
                event_date TEXT NOT NULL,
                event_time_utc TEXT NOT NULL,
                importance TEXT NOT NULL DEFAULT 'medium',
                actual TEXT,
                forecast TEXT,
                previous TEXT,
                source TEXT NOT NULL DEFAULT 'seed',
                notes TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_macro_calendar_time "
            "ON macro_calendar_events(event_time_utc ASC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_macro_calendar_symbol "
            "ON macro_calendar_events(symbol, event_date);"
        )
        for job_id, interval_s in (
            ("fundamentals_sync", 86400),
            ("macro_calendar_sync", 43200),
        ):
            await cur.execute(
                """
                INSERT OR IGNORE INTO maintenance_schedules (
                    job_id, enabled, interval_seconds, cron_expr, last_status,
                    last_summary_json, updated_at
                ) VALUES (?, 1, ?, NULL, 'IDLE', '{}', ?);
                """,
                (job_id, interval_s, now_iso),
            )
