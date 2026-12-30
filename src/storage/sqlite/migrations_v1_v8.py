from __future__ import annotations

import aiosqlite

from core.market_profile import get_market_profile, infer_exchange_code, infer_listing_region


async def _migrate_v1(conn: aiosqlite.Connection) -> None:
    """Version 1 baseline: create the 7 core market, audit, and acquisition tables."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS securities (
                symbol TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                market TEXT NOT NULL,
                asset_type TEXT NOT NULL,
                listing_status TEXT NOT NULL,
                listed_date TEXT,
                delisted_date TEXT,
                currency TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS adjustment_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                ex_date TEXT NOT NULL,
                cash_dividend REAL NOT NULL,
                bonus_ratio REAL NOT NULL,
                rights_ratio REAL NOT NULL,
                rights_price REAL NOT NULL,
                source_id TEXT NOT NULL,
                created_at TEXT NOT NULL,
                UNIQUE(symbol, ex_date, cash_dividend, bonus_ratio)
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS bar_coverage (
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                market TEXT NOT NULL,
                start_date TEXT,
                end_date TEXT,
                row_count INTEGER NOT NULL DEFAULT 0,
                file_path TEXT NOT NULL,
                file_hash TEXT NOT NULL,
                quality_status TEXT NOT NULL,
                last_updated_at TEXT NOT NULL,
                PRIMARY KEY (symbol, timeframe)
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS raw_response_audit (
                id TEXT PRIMARY KEY,
                provider_name TEXT NOT NULL,
                source_interface TEXT NOT NULL,
                request_ts TEXT NOT NULL,
                request_params TEXT NOT NULL,
                response_status TEXT NOT NULL,
                response_ts TEXT NOT NULL,
                raw_response_hash TEXT NOT NULL,
                normalized_data_hash TEXT NOT NULL,
                symbol TEXT NOT NULL,
                market TEXT NOT NULL,
                row_count INTEGER NOT NULL,
                raw_payload_path TEXT,
                transformation_version TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS data_revision_audit (
                id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                revised_ts_count INTEGER NOT NULL,
                sample_diffs TEXT NOT NULL,
                old_fingerprint TEXT NOT NULL,
                new_fingerprint TEXT NOT NULL,
                revised_at TEXT NOT NULL,
                reason TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS acquisition_tasks (
                task_id TEXT PRIMARY KEY,
                status TEXT NOT NULL,
                symbols_json TEXT NOT NULL,
                timeframe TEXT NOT NULL,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                total_symbols INTEGER NOT NULL,
                completed_symbols INTEGER NOT NULL DEFAULT 0,
                failed_symbols INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                last_heartbeat_at TEXT,
                error_message TEXT,
                params_json TEXT
            );
            """
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS acquisition_task_items (
                item_id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                status TEXT NOT NULL,
                row_count INTEGER DEFAULT 0,
                provider_used TEXT,
                source_interface TEXT,
                execution_latency_ms REAL,
                error_message TEXT,
                started_at TEXT,
                finished_at TEXT,
                FOREIGN KEY(task_id) REFERENCES acquisition_tasks(task_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_adj_symbol ON adjustment_events(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_raw_audit_symbol ON raw_response_audit(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_raw_audit_hash "
            "ON raw_response_audit(raw_response_hash);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_rev_audit_symbol ON data_revision_audit(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_task_status ON acquisition_tasks(status);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_task_heartbeat "
            "ON acquisition_tasks(last_heartbeat_at);"
        )
        await cur.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_acq_item_task_symbol "
            "ON acquisition_task_items(task_id, symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_item_status ON acquisition_task_items(status);"
        )


async def _migrate_v2(conn: aiosqlite.Connection) -> None:
    """Version 2 extension: watchlist, prediction_tasks, sector_constituents, trading_calendar."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS watchlist (
                symbol TEXT PRIMARY KEY,
                note TEXT NOT NULL DEFAULT '',
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_watchlist_sort ON watchlist(sort_order, created_at);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS prediction_tasks (
                task_id TEXT PRIMARY KEY,
                operation TEXT NOT NULL,
                symbol TEXT NOT NULL,
                model_name TEXT NOT NULL,
                horizon INTEGER NOT NULL,
                status TEXT NOT NULL,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                worker_active INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                error TEXT,
                result_json TEXT
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_tasks_status ON prediction_tasks(status);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_tasks_symbol ON prediction_tasks(symbol);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_pred_tasks_created ON prediction_tasks(created_at);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sector_constituents (
                sector_name TEXT NOT NULL,
                symbol TEXT NOT NULL,
                security_name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (sector_name, symbol)
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_sector_const_symbol ON sector_constituents(symbol);"
        )

        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS trading_calendar (
                market TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                is_open INTEGER NOT NULL,
                holiday_name TEXT NOT NULL DEFAULT '',
                source TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (market, trade_date)
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_trading_cal_market_open "
            "ON trading_calendar(market, is_open);"
        )


async def _ensure_column(
    conn: aiosqlite.Connection,
    table_name: str,
    col_name: str,
    col_def: str,
) -> None:
    """Safely add a column to an existing SQLite table if not already present."""
    async with conn.execute(f"PRAGMA table_info({table_name});") as cur:
        rows = await cur.fetchall()
    existing = {str(r[1]) for r in rows}
    if col_name not in existing:
        await conn.execute(f"ALTER TABLE {table_name} ADD COLUMN {col_name} {col_def};")


async def _migrate_v3(conn: aiosqlite.Connection) -> None:
    """Version 3 extension: checkpoints, enriched securities, and task device fields."""
    await _ensure_column(conn, "securities", "en_name", "TEXT NOT NULL DEFAULT ''")
    await _ensure_column(conn, "securities", "pinyin_initials", "TEXT NOT NULL DEFAULT ''")
    await _ensure_column(conn, "securities", "industry", "TEXT NOT NULL DEFAULT ''")

    await _ensure_column(
        conn, "acquisition_tasks", "task_type", "TEXT NOT NULL DEFAULT 'acquisition'"
    )
    await _ensure_column(
        conn, "acquisition_tasks", "compute_device", "TEXT NOT NULL DEFAULT 'auto'"
    )
    await _ensure_column(
        conn, "prediction_tasks", "task_type", "TEXT NOT NULL DEFAULT 'prediction'"
    )
    await _ensure_column(
        conn, "prediction_tasks", "compute_device", "TEXT NOT NULL DEFAULT 'auto'"
    )

    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS acquisition_checkpoints (
                task_id TEXT NOT NULL,
                symbol TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                fetched_rows INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (task_id, symbol),
                FOREIGN KEY(task_id) REFERENCES acquisition_tasks(task_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_acq_chk_task_status "
            "ON acquisition_checkpoints(task_id, status);"
        )


async def _migrate_v4(conn: aiosqlite.Connection) -> None:
    """Version 4 extension: reserve `model_registry` metadata table for 0.5.x ML lifecycle."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS model_registry (
                model_id TEXT PRIMARY KEY,
                symbol TEXT,
                model_name TEXT NOT NULL,
                model_version TEXT NOT NULL,
                horizon INTEGER NOT NULL,
                timeframe TEXT DEFAULT '1d',
                artifact_path TEXT NOT NULL,
                metrics_json TEXT,
                status TEXT DEFAULT 'ready',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_model_registry_lookup "
            "ON model_registry(symbol, model_name, horizon);"
        )


async def _migrate_v5(conn: aiosqlite.Connection) -> None:
    """Version 5 extension: add `region`, `exchange`, composite index & currency backfill."""
    async with conn.execute("PRAGMA table_info(securities);") as cur:
        cols_info = await cur.fetchall()
    existing_cols = {str(r[1]) for r in cols_info}

    async with conn.cursor() as cur:
        if "region" not in existing_cols:
            await cur.execute(
                "ALTER TABLE securities ADD COLUMN region TEXT NOT NULL DEFAULT 'CN';"
            )
        if "exchange" not in existing_cols:
            await cur.execute(
                "ALTER TABLE securities ADD COLUMN exchange TEXT NOT NULL DEFAULT '';"
            )

        async with conn.execute("SELECT symbol, market, currency FROM securities;") as read_cur:
            existing_rows = await read_cur.fetchall()

        updates: list[tuple[str, str, str, str]] = []
        for sym_raw, market_raw, currency_raw in existing_rows:
            sym = str(sym_raw or "").upper().strip()
            mkt = str(market_raw or "").strip()
            region = infer_listing_region(sym, mkt)
            exchange = infer_exchange_code(sym)
            cur_ccy = str(currency_raw or "").strip().upper()
            resolved_ccy = cur_ccy
            if not resolved_ccy:
                resolved_ccy = get_market_profile(region).currency
            elif region == "CN" and mkt == "CN_HK":
                resolved_ccy = "HKD"
            elif region != "CN" and resolved_ccy == "CNY":
                resolved_ccy = get_market_profile(region).currency
            updates.append((region, exchange, resolved_ccy, sym))

        if updates:
            await cur.executemany(
                "UPDATE securities SET region = ?, exchange = ?, currency = ? WHERE symbol = ?;",
                updates,
            )

        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_securities_region_symbol "
            "ON securities(region, symbol);"
        )


async def _migrate_v6(conn: aiosqlite.Connection) -> None:
    """Version 6 extension: expand `model_registry` and add `ml_training_tasks`."""
    async with conn.execute("PRAGMA table_info(model_registry);") as cur:
        cols_info = await cur.fetchall()
    existing_cols = {str(r[1]) for r in cols_info}

    async with conn.cursor() as cur:
        if "model_family" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN model_family TEXT DEFAULT 'ridge';"
            )
        if "feature_schema_version" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry "
                "ADD COLUMN feature_schema_version TEXT DEFAULT '0.6.5.v1';"
            )
        if "sha256" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN sha256 TEXT DEFAULT '';"
            )
        if "file_size_bytes" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN file_size_bytes INTEGER DEFAULT 0;"
            )
        if "is_default" not in existing_cols:
            await cur.execute(
                "ALTER TABLE model_registry ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0;"
            )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_model_registry_default "
            "ON model_registry(symbol, horizon, is_default);"
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS ml_training_tasks (
                task_id TEXT PRIMARY KEY,
                task_type TEXT NOT NULL DEFAULT 'training',
                symbol TEXT NOT NULL,
                horizons_json TEXT NOT NULL,
                model_family TEXT NOT NULL DEFAULT 'lgbm',
                status TEXT NOT NULL DEFAULT 'queued',
                stage TEXT NOT NULL DEFAULT 'queued',
                progress_pct INTEGER NOT NULL DEFAULT 0,
                stage_timings_json TEXT,
                set_as_default INTEGER NOT NULL DEFAULT 1,
                results_json TEXT,
                error TEXT,
                created_at TEXT NOT NULL,
                started_at TEXT,
                finished_at TEXT,
                updated_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_ml_training_tasks_created "
            "ON ml_training_tasks(created_at DESC);"
        )


async def _migrate_v7(conn: aiosqlite.Connection) -> None:
    """Version 7 extension: add `ml_arena_runs` leaderboard & fairness snapshot table."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS ml_arena_runs (
                arena_id TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                horizon INTEGER NOT NULL,
                window_start TEXT NOT NULL,
                window_end TEXT NOT NULL,
                oos_sample_count INTEGER NOT NULL,
                fold_count INTEGER NOT NULL,
                oos_dates_hash TEXT NOT NULL,
                champion_model_id TEXT,
                champion_family TEXT,
                payload_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_ml_arena_runs_lookup "
            "ON ml_arena_runs(symbol, horizon, created_at DESC);"
        )


async def _migrate_v8(conn: aiosqlite.Connection) -> None:
    """Version 8 extension: add `news_items` knowledge store and `news_analyses` table."""
    async with conn.cursor() as cur:
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS news_items (
                news_id TEXT PRIMARY KEY,
                url_hash TEXT UNIQUE NOT NULL,
                title TEXT NOT NULL,
                summary TEXT NOT NULL DEFAULT '',
                source_name TEXT NOT NULL,
                source_tier TEXT NOT NULL,
                category TEXT NOT NULL,
                published_at TEXT NOT NULL,
                related_symbols_json TEXT NOT NULL DEFAULT '[]',
                raw_url TEXT NOT NULL,
                provider_id TEXT NOT NULL,
                language TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_news_items_published "
            "ON news_items(published_at DESC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_news_items_category_published "
            "ON news_items(category, published_at DESC);"
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_news_items_provider_published "
            "ON news_items(provider_id, published_at DESC);"
        )
        await cur.execute(
            """
            CREATE TABLE IF NOT EXISTS news_analyses (
                analysis_id TEXT PRIMARY KEY,
                news_id TEXT NOT NULL,
                model_provider TEXT NOT NULL DEFAULT '',
                model_name TEXT NOT NULL DEFAULT '',
                authenticity_score REAL,
                importance_level TEXT,
                sentiment_polarity TEXT,
                price_reaction_json TEXT NOT NULL DEFAULT '{}',
                summary_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                FOREIGN KEY(news_id) REFERENCES news_items(news_id) ON DELETE CASCADE
            );
            """
        )
        await cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_news_analyses_news_id "
            "ON news_analyses(news_id);"
        )
