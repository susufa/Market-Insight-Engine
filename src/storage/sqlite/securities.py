"""Domain repository mixin `SQLiteSecuritiesMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Any

from acquisition.catalog_seed import (
    clean_security_display_name,
    get_builtin_seed_map,
    is_placeholder_security_name,
    load_builtin_catalog_seed,
    load_global_catalog_seed,
)
from core.entities import (
    AssetType,
    ListingStatus,
    Market,
    Security,
    compute_pinyin_initials,
    infer_security_en_name,
    infer_security_industry,
)
from core.market_profile import get_market_profile, infer_exchange_code, infer_listing_region
from core.security import escape_sql_like, validate_symbol
from storage.parquet_manager import (
    infer_market_from_symbol,
)
from storage.read_cache import (
    CACHE_PREFIX_OVERVIEW,
)
from storage.sqlite._mixin_typing import SQLiteMixinBase
from storage.sqlite.connection import (
    SECURITY_PLACEHOLDER_INSERT_SQL,
    build_placeholder_tuple,
)

logger = logging.getLogger(__name__)


class SQLiteSecuritiesMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    async def ensure_catalog_bootstrapped(
        self,
        *,
        allow_seed: bool = False,
        min_threshold: int = 50,
    ) -> None:
        """Idempotently run startup catalog seed + placeholder repair once under a lock."""
        if self._catalog_bootstrapped:
            return
        state = self._get_loop_state()
        if state.bootstrap_lock is None:
            state.bootstrap_lock = asyncio.Lock()
        async with state.bootstrap_lock:
            if self._catalog_bootstrapped:
                return
            if allow_seed:
                await self.seed_builtin_catalog_if_sparse(min_threshold=min_threshold)
            await self.repair_placeholder_securities()
            self._catalog_bootstrapped = True

    async def upsert_securities(self, securities: list[Security]) -> int:
        """Insert or update securities while protecting real names from placeholders."""
        if not securities:
            return 0
        now_str = datetime.now(UTC).isoformat()
        seed_map = get_builtin_seed_map()
        records = []
        for s in securities:
            clean_sym = s.symbol.upper().strip()
            seed_entry = seed_map.get(clean_sym)
            resolved_name = clean_security_display_name(s.name, clean_sym)
            if is_placeholder_security_name(clean_sym, resolved_name) and seed_entry is not None:
                resolved_name = seed_entry.name
            if not resolved_name:
                resolved_name = clean_sym

            resolved_en = (
                s.en_name
                or (seed_entry.en_name if seed_entry else "")
                or infer_security_en_name(resolved_name, clean_sym)
            )
            resolved_py = (
                s.pinyin_initials
                or (seed_entry.pinyin_initials if seed_entry else "")
                or compute_pinyin_initials(resolved_name, clean_sym)
            )
            resolved_ind = (
                s.industry
                or (seed_entry.industry if seed_entry else "")
                or infer_security_industry(clean_sym)
            )
            resolved_region = (
                getattr(s, "region", "") or infer_listing_region(clean_sym, s.market.value)
            ).upper()
            resolved_exchange = (
                getattr(s, "exchange", "") or infer_exchange_code(clean_sym)
            ).upper()
            records.append(
                (
                    clean_sym,
                    resolved_name,
                    resolved_en,
                    resolved_py,
                    resolved_ind,
                    s.market.value,
                    resolved_region,
                    resolved_exchange,
                    s.asset_type.value,
                    s.listing_status.value,
                    s.listed_date.isoformat() if s.listed_date else None,
                    s.delisted_date.isoformat() if s.delisted_date else None,
                    s.currency,
                    now_str,
                )
            )

        sql = """
            INSERT INTO securities (
                symbol, name, en_name, pinyin_initials, industry,
                market, region, exchange, asset_type, listing_status,
                listed_date, delisted_date, currency, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(symbol) DO UPDATE SET
                name = CASE
                    WHEN TRIM(excluded.name) = ''
                      OR UPPER(TRIM(excluded.name)) = UPPER(securities.symbol)
                      OR UPPER(TRIM(excluded.name)) = UPPER(
                            SUBSTR(securities.symbol, 1, INSTR(securities.symbol || '.', '.') - 1)
                         )
                    THEN CASE
                        WHEN TRIM(securities.name) != '' THEN securities.name
                        ELSE excluded.name
                    END
                    ELSE excluded.name
                END,
                en_name = CASE
                    WHEN excluded.en_name != '' THEN excluded.en_name
                    ELSE securities.en_name
                END,
                pinyin_initials = CASE
                    WHEN excluded.pinyin_initials != '' THEN excluded.pinyin_initials
                    ELSE securities.pinyin_initials
                END,
                industry = CASE
                    WHEN excluded.industry != '' THEN excluded.industry
                    ELSE securities.industry
                END,
                market = excluded.market,
                region = excluded.region,
                exchange = excluded.exchange,
                asset_type = excluded.asset_type,
                listing_status = excluded.listing_status,
                listed_date = COALESCE(excluded.listed_date, securities.listed_date),
                delisted_date = COALESCE(excluded.delisted_date, securities.delisted_date),
                currency = excluded.currency,
                updated_at = excluded.updated_at;
        """
        async with self._write_section(), self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return len(records)

    async def repair_placeholder_securities(self) -> int:
        """Scan existing `securities` rows and backfill real Chinese names for placeholder rows."""
        seed_map = get_builtin_seed_map()
        if not seed_map:
            return 0
        rows = await self._fetch_all(
            "SELECT symbol, name, en_name, pinyin_initials, industry FROM securities;"
        )

        now_str = datetime.now(UTC).isoformat()
        updates: list[tuple[str, str, str, str, str, str]] = []
        for sym_raw, name_raw, en_raw, py_raw, ind_raw in rows:
            sym = str(sym_raw).upper().strip()
            seed = seed_map.get(sym)
            cur_name = str(name_raw or "").strip()
            needs_name = is_placeholder_security_name(sym, cur_name)
            cleaned_cur = clean_security_display_name(cur_name, sym)
            name_has_dirty_ws = bool(cleaned_cur and cleaned_cur != cur_name)

            new_name = cur_name
            if needs_name and seed is not None:
                new_name = seed.name
            elif name_has_dirty_ws:
                new_name = cleaned_cur

            new_en = str(en_raw or "").strip() or (seed.en_name if seed else "")
            new_py = str(py_raw or "").strip() or (
                seed.pinyin_initials if seed else compute_pinyin_initials(new_name or sym, sym)
            )
            new_ind = str(ind_raw or "").strip() or (seed.industry if seed else "")

            if (
                new_name != cur_name
                or new_en != str(en_raw or "")
                or new_py != str(py_raw or "")
                or new_ind != str(ind_raw or "")
            ):
                updates.append((new_name or sym, new_en, new_py, new_ind, now_str, sym))

        if not updates:
            return 0

        async with self._write_section(), self.conn.cursor() as cur:
            await cur.executemany(
                """
                UPDATE securities
                SET name = ?, en_name = ?, pinyin_initials = ?, industry = ?, updated_at = ?
                WHERE symbol = ?;
                """,
                updates,
            )
        if updates:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return len(updates)

    async def seed_builtin_catalog_if_sparse(self, *, min_threshold: int = 50) -> int:
        """Seed full-market CN + global HK/US catalog on cold start or upgrade."""
        row = await self._fetch_one("SELECT COUNT(*) FROM securities;")
        count = int(row[0]) if row else 0
        if count < min_threshold:
            seed_items = list(load_builtin_catalog_seed())
            if not seed_items:
                return 0
            written = await self.upsert_securities(seed_items)
            await self.repair_placeholder_securities()
            return written

        global_items = load_global_catalog_seed()
        if not global_items:
            return 0
        sql_existing = (
            "SELECT symbol FROM securities "
            "WHERE region IN ('HK', 'US', 'TW', 'JP', 'KR') OR market = 'INDEX';"
        )
        existing_rows = await self._fetch_all(sql_existing)
        existing_syms = {str(r[0]).upper().strip() for r in existing_rows}
        missing = [s for s in global_items if s.symbol not in existing_syms]
        if not missing:
            return 0
        return await self.upsert_securities(missing)

    @staticmethod
    def _row_to_security(row: Any) -> Security:
        return Security(
            symbol=row[0],
            name=row[1],
            en_name=row[2] or "",
            pinyin_initials=row[3] or "",
            industry=row[4] or "",
            market=Market(row[5]),
            region=row[6] or infer_listing_region(row[0], row[5]),
            exchange=row[7] or infer_exchange_code(row[0]),
            asset_type=AssetType(row[8]),
            listing_status=ListingStatus(row[9]),
            listed_date=datetime.fromisoformat(row[10]) if row[10] else None,
            delisted_date=datetime.fromisoformat(row[11]) if row[11] else None,
            currency=row[12],
        )

    async def get_security(self, symbol: str) -> Security | None:
        """Fetch Security record by canonical symbol (routed to read-only pool)."""
        sql = """
            SELECT symbol, name, en_name, pinyin_initials, industry,
                   market, region, exchange, asset_type, listing_status,
                   listed_date, delisted_date, currency
            FROM securities WHERE symbol = ?
        """
        row = await self._fetch_one(sql, (symbol.upper().strip(),))
        return self._row_to_security(row) if row else None

    async def get_securities_batch(self, symbols: Sequence[str]) -> dict[str, Security]:
        """Batch fetch Security records in chunked `WHERE symbol IN (...)` queries."""
        cleaned = list(
            dict.fromkeys(str(s or "").upper().strip() for s in symbols if str(s or "").strip())
        )
        if not cleaned:
            return {}
        out: dict[str, Security] = {}
        chunk_size = 400
        for i in range(0, len(cleaned), chunk_size):
            chunk = cleaned[i : i + chunk_size]
            placeholders = ",".join("?" for _ in chunk)
            sql = (
                "SELECT symbol, name, en_name, pinyin_initials, industry, "
                "market, region, exchange, asset_type, listing_status, "
                "listed_date, delisted_date, currency "
                f"FROM securities WHERE symbol IN ({placeholders});"
            )
            rows = await self._fetch_all(sql, chunk)
            for row in rows:
                sec = self._row_to_security(row)
                out[sec.symbol.upper()] = sec
        return out

    async def list_symbols_by_market(self, market: str, *, limit: int = 2000) -> list[str]:
        """Return ordered ticker symbols belonging to a market using the read pool."""
        rows = await self._fetch_all(
            "SELECT symbol FROM securities WHERE market = ? ORDER BY symbol ASC LIMIT ?;",
            (str(market), max(1, int(limit))),
        )
        return [str(r[0]) for r in rows]

    async def ensure_security_placeholder(
        self, symbol: str, market: Market | None = None
    ) -> bool:
        """
        Insert a minimal security row for `symbol` if missing from `securities`.

        Uses INSERT OR IGNORE so existing enriched names (e.g. from AKShare master list)
        are never overwritten when bars are written later.
        """
        clean_symbol = validate_symbol(symbol)
        resolved_market = market or infer_market_from_symbol(clean_symbol)
        params = build_placeholder_tuple(clean_symbol, resolved_market)
        inserted = (await self._execute_write(SECURITY_PLACEHOLDER_INSERT_SQL, params)) > 0
        if inserted:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return inserted

    async def sync_securities_from_coverage(self) -> int:
        """Backfill missing `securities` placeholder rows from existing `bar_coverage` data."""
        sql_missing = """
            SELECT DISTINCT bc.symbol, bc.market
            FROM bar_coverage AS bc
            LEFT JOIN securities AS s ON s.symbol = bc.symbol
            WHERE s.symbol IS NULL;
        """
        missing_rows = await self._fetch_all(sql_missing)

        if not missing_rows:
            return 0

        now_str = datetime.now(UTC).isoformat()
        seed_map = get_builtin_seed_map()
        records: list[tuple[str, str, str, str, str, str, str, str, str, str, str, str]] = []
        seen: set[str] = set()
        for raw_symbol, raw_market in missing_rows:
            try:
                clean_symbol = validate_symbol(str(raw_symbol))
            except Exception:
                continue
            if clean_symbol in seen:
                continue
            seen.add(clean_symbol)
            try:
                resolved_market = Market(str(raw_market))
            except Exception:
                resolved_market = infer_market_from_symbol(clean_symbol)
            resolved_region = infer_listing_region(clean_symbol, resolved_market.value)
            resolved_exchange = infer_exchange_code(clean_symbol)
            asset_type = (
                AssetType.INDEX.value if resolved_market == Market.INDEX else AssetType.STOCK.value
            )
            currency = "HKD" if resolved_market == Market.CN_HK else (
                get_market_profile(resolved_region).currency if resolved_region != "CN" else "CNY"
            )
            seed = seed_map.get(clean_symbol)
            disp_name = seed.name if seed is not None and seed.name else clean_symbol
            records.append(
                (
                    clean_symbol,
                    disp_name,
                    (
                        seed.en_name
                        if seed is not None and seed.en_name
                        else infer_security_en_name(clean_symbol, clean_symbol)
                    ),
                    (
                        seed.pinyin_initials
                        if seed is not None and seed.pinyin_initials
                        else compute_pinyin_initials(disp_name, clean_symbol)
                    ),
                    (
                        seed.industry
                        if seed is not None and seed.industry
                        else infer_security_industry(clean_symbol)
                    ),
                    resolved_market.value,
                    resolved_region,
                    resolved_exchange,
                    asset_type,
                    ListingStatus.LISTED.value,
                    currency,
                    now_str,
                )
            )

        if not records:
            return 0

        sql_insert = """
            INSERT OR IGNORE INTO securities (
                symbol, name, en_name, pinyin_initials, industry,
                market, region, exchange, asset_type, listing_status,
                listed_date, delisted_date, currency, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL, ?, ?);
        """
        async with self._write_section(), self.conn.cursor() as cur:
            await cur.executemany(sql_insert, records)
            inserted_count = cur.rowcount if cur.rowcount and cur.rowcount > 0 else 0
        if inserted_count > 0:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return inserted_count

    async def get_region_counts(self) -> dict[str, int]:
        """Return exact security counts grouped by listing region (`CN/HK/TW/JP/KR/US`)."""
        counts: dict[str, int] = {"CN": 0, "HK": 0, "TW": 0, "JP": 0, "KR": 0, "US": 0}
        sql = (
            "SELECT COALESCE(NULLIF(UPPER(TRIM(region)), ''), 'CN') AS reg, COUNT(*) "
            "FROM securities GROUP BY reg;"
        )
        rows = await self._fetch_all(sql)
        for reg_raw, cnt in rows:
            reg = str(reg_raw or "CN").strip().upper()
            counts[reg] = counts.get(reg, 0) + int(cnt)
        return counts

    async def list_all_securities(
        self,
        *,
        market: str | None = None,
        regions: list[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """List securities with enriched metadata for acquisition pools and preflight."""
        sql = """
        SELECT symbol, name, en_name, pinyin_initials, industry,
               market, region, exchange, asset_type, listing_status,
               listed_date, delisted_date, currency
        FROM securities
        WHERE 1=1
        """
        params: list[Any] = []
        if market:
            sql += " AND market = ?"
            params.append(market.upper())
        if regions:
            clean_regions = [r.strip().upper() for r in regions if r.strip()]
            if clean_regions:
                placeholders = ", ".join("?" for _ in clean_regions)
                sql += f" AND region IN ({placeholders})"
                params.extend(clean_regions)
        sql += " ORDER BY symbol ASC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        sql += ";"
        out: list[dict[str, Any]] = []
        rows = await self._fetch_all(sql, params)
        for r in rows:
            out.append(
                {
                    "symbol": r[0],
                    "name": r[1],
                    "en_name": r[2] or infer_security_en_name(r[0], r[1]),
                    "pinyin_initials": r[3] or compute_pinyin_initials(r[0], r[1]),
                    "industry": r[4] or infer_security_industry(r[0]),
                    "market": r[5],
                    "region": r[6] or infer_listing_region(r[0], r[5]),
                    "exchange": r[7] or infer_exchange_code(r[0]),
                    "asset_type": r[8],
                    "listing_status": r[9],
                    "listed_date": r[10],
                    "delisted_date": r[11],
                    "currency": r[12],
                }
            )
        return out

    async def list_watchlist(self, group_name: str | None = None) -> list[dict[str, Any]]:
        """List saved watchlist items sorted by sort_order ASC, created_at ASC."""
        where_sql = "WHERE w.group_name = ?" if group_name else ""
        params: tuple[Any, ...] = (str(group_name).strip()[:40],) if group_name else ()
        sql = f"""
        SELECT w.symbol, COALESCE(s.name, '') AS name, COALESCE(s.market, '') AS market,
               w.note, w.sort_order, w.created_at, w.updated_at,
               COALESCE(w.group_name, 'observation') AS group_name
        FROM watchlist w LEFT JOIN securities s ON w.symbol = s.symbol
        {where_sql} ORDER BY w.sort_order ASC, w.created_at ASC;
        """
        rows = await self._fetch_all(sql, params)
        return [
            {
                "symbol": r[0], "name": r[1], "market": r[2], "note": r[3],
                "sort_order": int(r[4]), "created_at": r[5], "updated_at": r[6],
                "group_name": str(r[7] or "observation"),
            }
            for r in rows
        ]

    async def count_watchlist(self) -> int:
        """Return total count of persisted watchlist entries."""
        row = await self._fetch_one("SELECT COUNT(*) FROM watchlist;")
        return int(row[0]) if row else 0

    async def get_watchlist_item(self, symbol: str) -> dict[str, Any] | None:
        """Fetch a single watchlist entry with optional security metadata."""
        clean_symbol = symbol.upper().strip()
        sql = """
        SELECT w.symbol, COALESCE(s.name, '') AS name, COALESCE(s.market, '') AS market,
               w.note, w.sort_order, w.created_at, w.updated_at,
               COALESCE(w.group_name, 'observation') AS group_name
        FROM watchlist w LEFT JOIN securities s ON w.symbol = s.symbol
        WHERE w.symbol = ?;
        """
        r = await self._fetch_one(sql, (clean_symbol,))
        if not r:
            return None
        return {
            "symbol": r[0], "name": r[1], "market": r[2], "note": r[3],
            "sort_order": int(r[4]), "created_at": r[5], "updated_at": r[6],
            "group_name": str(r[7] or "observation"),
        }

    async def upsert_watchlist_item(
        self, symbol: str, note: str = "", sort_order: int = 0,
        group_name: str = "observation",
    ) -> dict[str, Any]:
        """Idempotently insert or update a watchlist symbol entry."""
        clean_symbol = symbol.upper().strip()
        clean_group = str(group_name or "observation").strip()[:40] or "observation"
        now_str = datetime.now(UTC).isoformat()
        sql = """
        INSERT INTO watchlist (symbol, note, sort_order, group_name, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(symbol) DO UPDATE SET
            note = excluded.note, sort_order = excluded.sort_order,
            group_name = excluded.group_name, updated_at = excluded.updated_at;
        """
        async with self._write_section():
            await self.conn.execute(
                sql, (clean_symbol, note, int(sort_order), clean_group, now_str, now_str)
            )
        self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        item = await self.get_watchlist_item(clean_symbol)
        assert item is not None
        return item

    async def delete_watchlist_item(self, symbol: str) -> bool:
        """Delete a watchlist symbol entry; return True if a row was removed."""
        clean_symbol = symbol.upper().strip()
        async with self._write_section(), self.conn.execute(
            "DELETE FROM watchlist WHERE symbol = ?;", (clean_symbol,)
        ) as cur:
            removed = (cur.rowcount or 0) > 0
        if removed:
            self.read_cache.invalidate_prefix(CACHE_PREFIX_OVERVIEW)
        return removed

    async def upsert_trading_calendar_entries(self, entries: list[dict[str, Any]]) -> int:
        """Idempotently upsert dynamic trading calendar overrides into `trading_calendar`."""
        if not entries:
            return 0
        now_str = datetime.now(UTC).isoformat()
        records: list[tuple[str, str, int, str, str, str]] = []
        for entry in entries:
            raw_market = entry.get("market", Market.CN_A)
            market_val = (
                raw_market.value
                if isinstance(raw_market, Market)
                else Market(str(raw_market)).value
            )
            raw_date = entry.get("trade_date")
            if isinstance(raw_date, datetime):
                date_str = raw_date.date().isoformat()
            elif isinstance(raw_date, date):
                date_str = raw_date.isoformat()
            elif isinstance(raw_date, str):
                date_str = date.fromisoformat(raw_date.strip()[:10]).isoformat()
            else:
                raise ValueError("trading_calendar entry requires a valid 'trade_date'.")

            is_open_int = 1 if bool(entry.get("is_open", True)) else 0
            holiday_name = str(entry.get("holiday_name", "") or "")
            source = str(entry.get("source", "") or "")
            records.append(
                (market_val, date_str, is_open_int, holiday_name, source, now_str)
            )

        sql = """
        INSERT INTO trading_calendar (
            market, trade_date, is_open, holiday_name, source, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(market, trade_date) DO UPDATE SET
            is_open = excluded.is_open,
            holiday_name = excluded.holiday_name,
            source = excluded.source,
            updated_at = excluded.updated_at;
        """
        async with self._write_section(), self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        return len(records)

    async def get_trading_calendar_overrides(self, market: Market) -> dict[date, bool]:
        """Fetch persisted dynamic open/closed overrides for `market`."""
        sql = "SELECT trade_date, is_open FROM trading_calendar WHERE market = ?;"
        rows = await self._fetch_all(sql, (market.value,))
        overrides: dict[date, bool] = {}
        for row in rows:
            with contextlib.suppress(ValueError):
                overrides[date.fromisoformat(str(row[0])[:10])] = bool(row[1])
        return overrides

    async def upsert_sector_constituents(self, rows: list[dict[str, Any]]) -> int:
        """Idempotently upsert sector constituent mappings into `sector_constituents`."""
        if not rows:
            return 0
        now_str = datetime.now(UTC).isoformat()
        records: list[tuple[str, str, str, str, str]] = []
        for row in rows:
            sector_name = str(row.get("sector_name", "") or "").strip()
            if not sector_name:
                raise ValueError("sector_constituents row requires non-empty 'sector_name'.")
            clean_symbol = validate_symbol(str(row.get("symbol", "")))
            sec_name = str(row.get("security_name") or row.get("name") or clean_symbol).strip()
            source = str(row.get("source", "") or "")
            records.append((sector_name, clean_symbol, sec_name, source, now_str))

        sql = """
        INSERT INTO sector_constituents (
            sector_name, symbol, security_name, source, updated_at
        ) VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(sector_name, symbol) DO UPDATE SET
            security_name = excluded.security_name,
            source = excluded.source,
            updated_at = excluded.updated_at;
        """
        async with self._write_section(), self.conn.cursor() as cur:
            await cur.executemany(sql, records)
        return len(records)

    async def list_sector_constituents(self) -> dict[str, list[tuple[str, str]]]:
        """Return sector-grouped constituent `(symbol, security_name)` lists."""
        sql = """
        SELECT sector_name, symbol, security_name
        FROM sector_constituents
        ORDER BY sector_name ASC, symbol ASC;
        """
        grouped: dict[str, list[tuple[str, str]]] = {}
        rows = await self._fetch_all(sql)
        for row in rows:
            sec_name = str(row[0])
            sym = str(row[1])
            sec_title = str(row[2]) or sym
            grouped.setdefault(sec_name, []).append((sym, sec_title))
        return grouped

    async def search_securities_paginated(
        self,
        *,
        market: Market | None = None,
        region_filters: Sequence[str] | None = None,
        search_text: str | None = None,
        fts_expr: str | None = None,
        limit: int = 50,
        offset: int = 0,
        cached_total: int | None = None,
    ) -> tuple[list[Security], int]:
        """Paginated filtered search across `securities` using read pool."""
        sql = (
            "SELECT symbol, name, en_name, pinyin_initials, industry, "
            "market, region, exchange, asset_type, listing_status, "
            "listed_date, delisted_date, currency "
            "FROM securities WHERE 1=1"
        )
        params: list[Any] = []
        if market:
            sql += " AND market = ?"
            params.append(market.value)
        if region_filters:
            placeholders = ", ".join("?" for _ in region_filters)
            sql += f" AND region IN ({placeholders})"
            params.extend(region_filters)
        if search_text:
            if fts_expr is not None:
                sql += (
                    " AND securities.rowid IN "
                    "(SELECT rowid FROM securities_fts WHERE securities_fts MATCH ?)"
                )
                params.append(fts_expr)
            else:
                esc = escape_sql_like(search_text)
                sql += (
                    " AND (LOWER(symbol) LIKE LOWER(?) ESCAPE '\\' "
                    "OR LOWER(name) LIKE LOWER(?) ESCAPE '\\' "
                    "OR LOWER(en_name) LIKE LOWER(?) ESCAPE '\\' "
                    "OR LOWER(pinyin_initials) LIKE LOWER(?) ESCAPE '\\' "
                    "OR LOWER(industry) LIKE LOWER(?) ESCAPE '\\')"
                )
                term = f"%{esc}%"
                params.extend([term, term, term, term, term])
        total = cached_total
        if total is None:
            count_row = await self._fetch_one(f"SELECT count(*) as cnt FROM ({sql})", params)
            total = int(count_row[0]) if count_row else 0
        rows = await self._fetch_all(
            f"{sql} ORDER BY symbol ASC LIMIT ? OFFSET ?", [*params, limit, offset]
        )
        return [self._row_to_security(r) for r in rows], total

    async def list_sector_symbols(self, sector_name: str) -> list[str]:
        """Return ordered symbols belonging to a named sector/pool."""
        sql = (
            "SELECT symbol FROM sector_constituents "
            "WHERE LOWER(sector_name) = ? ORDER BY symbol ASC;"
        )
        rows = await self._fetch_all(sql, (sector_name.strip().lower(),))
        return [str(r[0]) for r in rows]

    async def clear_sector_constituents(self, source: str | None = None) -> int:
        """Clear persisted sector constituents (all or matching `source`)."""
        if source is not None:
            sql = "DELETE FROM sector_constituents WHERE source = ?;"
            params: tuple[Any, ...] = (source,)
        else:
            sql = "DELETE FROM sector_constituents;"
            params = ()
        async with self._write_section(), self.conn.execute(sql, params) as cur:
            removed = int(cur.rowcount or 0)
        return removed
