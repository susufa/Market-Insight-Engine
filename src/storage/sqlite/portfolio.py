"""Domain repository mixin `SQLitePortfolioMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.security import validate_symbol
from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLitePortfolioMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    async def create_portfolio_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Insert a private local portfolio account into `portfolio_accounts`."""
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        created_at = str(payload.get("created_at") or now_iso)
        updated_at = str(payload.get("updated_at") or created_at)
        sql = """
        INSERT INTO portfolio_accounts (
            account_id, name, base_currency, initial_cash, available_cash,
            cost_method, notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
        """
        cost_method = str(payload.get("cost_method") or "weighted_avg")
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    str(payload["account_id"]),
                    str(payload["name"]),
                    str(payload.get("base_currency") or "CNY"),
                    str(payload.get("initial_cash") or "0"),
                    str(payload.get("available_cash") or payload.get("initial_cash") or "0"),
                    cost_method,
                    str(payload.get("notes") or ""),
                    created_at,
                    updated_at,
                ),
            )
        return {
            "account_id": str(payload["account_id"]),
            "name": str(payload["name"]),
            "base_currency": str(payload.get("base_currency") or "CNY"),
            "initial_cash": str(payload.get("initial_cash") or "0"),
            "available_cash": str(
                payload.get("available_cash") or payload.get("initial_cash") or "0"
            ),
            "cost_method": cost_method,
            "notes": str(payload.get("notes") or ""),
            "created_at": created_at,
            "updated_at": updated_at,
        }

    async def get_portfolio_account(self, account_id: str) -> dict[str, Any] | None:
        """Fetch a single `portfolio_accounts` record by ID."""
        sql = """
        SELECT account_id, name, base_currency, initial_cash, available_cash,
               cost_method, notes, created_at, updated_at
        FROM portfolio_accounts
        WHERE account_id = ?
        LIMIT 1;
        """
        r = await self._fetch_one(sql, (str(account_id or "").strip(),))
        if r is None:
            return None
        return {
            "account_id": str(r[0]),
            "name": str(r[1]),
            "base_currency": str(r[2]),
            "initial_cash": str(r[3]),
            "available_cash": str(r[4]),
            "cost_method": str(r[5] or "weighted_avg"),
            "notes": str(r[6] or ""),
            "created_at": str(r[7]),
            "updated_at": str(r[8]),
        }

    async def list_portfolio_accounts(self) -> list[dict[str, Any]]:
        """List all private local portfolio accounts ordered by creation time."""
        sql = """
        SELECT account_id, name, base_currency, initial_cash, available_cash,
               cost_method, notes, created_at, updated_at
        FROM portfolio_accounts
        ORDER BY created_at ASC, account_id ASC;
        """
        rows = await self._fetch_all(sql)
        return [
            {
                "account_id": str(r[0]),
                "name": str(r[1]),
                "base_currency": str(r[2]),
                "initial_cash": str(r[3]),
                "available_cash": str(r[4]),
                "cost_method": str(r[5] or "weighted_avg"),
                "notes": str(r[6] or ""),
                "created_at": str(r[7]),
                "updated_at": str(r[8]),
            }
            for r in rows
        ]

    async def update_portfolio_account(
        self, account_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Update editable metadata / initial cash / cost method on a portfolio account."""
        existing = await self.get_portfolio_account(account_id)
        if existing is None:
            return None
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        merged = {
            "name": str(updates.get("name", existing["name"])),
            "base_currency": str(updates.get("base_currency", existing["base_currency"])),
            "initial_cash": str(updates.get("initial_cash", existing["initial_cash"])),
            "available_cash": str(updates.get("available_cash", existing["available_cash"])),
            "cost_method": str(
                updates.get("cost_method", existing.get("cost_method", "weighted_avg"))
            ),
            "notes": str(updates.get("notes", existing["notes"])),
            "updated_at": now_iso,
        }
        sql = """
        UPDATE portfolio_accounts
        SET name = ?, base_currency = ?, initial_cash = ?, available_cash = ?,
            cost_method = ?, notes = ?, updated_at = ?
        WHERE account_id = ?;
        """
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    merged["name"],
                    merged["base_currency"],
                    merged["initial_cash"],
                    merged["available_cash"],
                    merged["cost_method"],
                    merged["notes"],
                    merged["updated_at"],
                    account_id,
                ),
            )
        return {**existing, **merged}

    async def delete_portfolio_account(self, account_id: str) -> bool:
        """Delete a portfolio account and cascade-remove its trades and positions."""
        async with self._write_section(), self.conn.execute(
            "DELETE FROM portfolio_accounts WHERE account_id = ?;",
            (str(account_id or "").strip(),),
        ) as cur:
            deleted = int(cur.rowcount or 0) > 0
        return deleted

    async def insert_portfolio_trade(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Insert a new immutable-key trade/cash/dividend event row."""
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        created_at = str(payload.get("created_at") or now_iso)
        updated_at = str(payload.get("updated_at") or created_at)
        fx_ovr = payload.get("fx_rate_override")
        sql = """
        INSERT INTO portfolio_trades (
            trade_id, account_id, trade_type, symbol, currency,
            price, quantity, fee, fx_rate_override, trade_date,
            notes, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
        """
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    str(payload["trade_id"]),
                    str(payload["account_id"]),
                    str(payload["trade_type"]),
                    str(payload.get("symbol") or ""),
                    str(payload.get("currency") or "CNY"),
                    str(payload.get("price") or "0"),
                    str(payload.get("quantity") or "0"),
                    str(payload.get("fee") or "0"),
                    str(fx_ovr) if fx_ovr is not None else None,
                    str(payload["trade_date"]),
                    str(payload.get("notes") or ""),
                    created_at,
                    updated_at,
                ),
            )
        return {
            "trade_id": str(payload["trade_id"]),
            "account_id": str(payload["account_id"]),
            "trade_type": str(payload["trade_type"]),
            "symbol": str(payload.get("symbol") or ""),
            "currency": str(payload.get("currency") or "CNY"),
            "price": str(payload.get("price") or "0"),
            "quantity": str(payload.get("quantity") or "0"),
            "fee": str(payload.get("fee") or "0"),
            "fx_rate_override": str(fx_ovr) if fx_ovr is not None else None,
            "trade_date": str(payload["trade_date"]),
            "notes": str(payload.get("notes") or ""),
            "created_at": created_at,
            "updated_at": updated_at,
        }

    async def get_portfolio_trade(self, trade_id: str) -> dict[str, Any] | None:
        """Fetch a single trade record by `trade_id`."""
        sql = """
        SELECT trade_id, account_id, trade_type, symbol, currency,
               price, quantity, fee, fx_rate_override, trade_date,
               notes, created_at, updated_at
        FROM portfolio_trades
        WHERE trade_id = ?
        LIMIT 1;
        """
        r = await self._fetch_one(sql, (str(trade_id or "").strip(),))
        if r is None:
            return None
        return {
            "trade_id": str(r[0]),
            "account_id": str(r[1]),
            "trade_type": str(r[2]),
            "symbol": str(r[3] or ""),
            "currency": str(r[4]),
            "price": str(r[5]),
            "quantity": str(r[6]),
            "fee": str(r[7]),
            "fx_rate_override": str(r[8]) if r[8] is not None else None,
            "trade_date": str(r[9]),
            "notes": str(r[10] or ""),
            "created_at": str(r[11]),
            "updated_at": str(r[12]),
        }

    async def list_portfolio_trades(
        self,
        *,
        account_id: str | None = None,
        symbol: str | None = None,
        trade_type: str | None = None,
        descending: bool = False,
    ) -> list[dict[str, Any]]:
        """List portfolio trades filtered by account, symbol, or type."""
        clauses: list[str] = []
        params: list[Any] = []
        if account_id and account_id.strip():
            clauses.append("account_id = ?")
            params.append(account_id.strip())
        if symbol and symbol.strip():
            clauses.append("symbol = ?")
            params.append(validate_symbol(symbol.strip().upper()))
        if trade_type and trade_type.strip():
            clauses.append("trade_type = ?")
            params.append(trade_type.strip().upper())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order = "DESC" if descending else "ASC"
        sql = f"""
        SELECT trade_id, account_id, trade_type, symbol, currency,
               price, quantity, fee, fx_rate_override, trade_date,
               notes, created_at, updated_at
        FROM portfolio_trades
        {where_sql}
        ORDER BY trade_date {order}, created_at {order}, trade_id {order};
        """
        rows = await self._fetch_all(sql, tuple(params))
        return [
            {
                "trade_id": str(r[0]),
                "account_id": str(r[1]),
                "trade_type": str(r[2]),
                "symbol": str(r[3] or ""),
                "currency": str(r[4]),
                "price": str(r[5]),
                "quantity": str(r[6]),
                "fee": str(r[7]),
                "fx_rate_override": str(r[8]) if r[8] is not None else None,
                "trade_date": str(r[9]),
                "notes": str(r[10] or ""),
                "created_at": str(r[11]),
                "updated_at": str(r[12]),
            }
            for r in rows
        ]

    async def update_portfolio_trade(
        self, trade_id: str, updates: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Modify an existing trade row (caller triggers ledger recompute afterwards)."""
        existing = await self.get_portfolio_trade(trade_id)
        if existing is None:
            return None
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        merged = {
            "trade_type": str(updates.get("trade_type", existing["trade_type"])),
            "symbol": str(updates.get("symbol", existing["symbol"])),
            "currency": str(updates.get("currency", existing["currency"])),
            "price": str(updates.get("price", existing["price"])),
            "quantity": str(updates.get("quantity", existing["quantity"])),
            "fee": str(updates.get("fee", existing["fee"])),
            "fx_rate_override": (
                str(updates["fx_rate_override"])
                if updates.get("fx_rate_override") is not None
                else (
                    None
                    if "fx_rate_override" in updates and updates["fx_rate_override"] is None
                    else existing["fx_rate_override"]
                )
            ),
            "trade_date": str(updates.get("trade_date", existing["trade_date"])),
            "notes": str(updates.get("notes", existing["notes"])),
            "updated_at": now_iso,
        }
        sql = """
        UPDATE portfolio_trades
        SET trade_type = ?, symbol = ?, currency = ?, price = ?, quantity = ?,
            fee = ?, fx_rate_override = ?, trade_date = ?, notes = ?, updated_at = ?
        WHERE trade_id = ?;
        """
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    merged["trade_type"],
                    merged["symbol"],
                    merged["currency"],
                    merged["price"],
                    merged["quantity"],
                    merged["fee"],
                    merged["fx_rate_override"],
                    merged["trade_date"],
                    merged["notes"],
                    merged["updated_at"],
                    trade_id,
                ),
            )
        return {**existing, **merged}

    async def delete_portfolio_trade(self, trade_id: str) -> bool:
        """Delete a trade row by ID."""
        async with self._write_section(), self.conn.execute(
            "DELETE FROM portfolio_trades WHERE trade_id = ?;",
            (str(trade_id or "").strip(),),
        ) as cur:
            deleted = int(cur.rowcount or 0) > 0
        return deleted

    async def replace_account_ledger_snapshot(
        self,
        *,
        account_id: str,
        available_cash: str,
        positions: list[dict[str, Any]],
    ) -> None:
        """Atomically persist recomputed `available_cash` and `portfolio_positions` snapshot."""
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self.batch_transaction():
            await self.conn.execute(
                """
                UPDATE portfolio_accounts
                SET available_cash = ?, updated_at = ?
                WHERE account_id = ?;
                """,
                (available_cash, now_iso, account_id),
            )
            await self.conn.execute(
                "DELETE FROM portfolio_nav_cache WHERE account_id = ?;",
                (account_id,),
            )
            await self.conn.execute(
                "DELETE FROM portfolio_positions WHERE account_id = ?;",
                (account_id,),
            )
            if positions:
                sql_pos = """
                INSERT INTO portfolio_positions (
                    account_id, symbol, currency, region, quantity, avg_cost,
                    latest_price, market_value, market_value_base, unrealized_pnl,
                    unrealized_pnl_base, unrealized_pnl_pct, realized_pnl,
                    weight_pct, price_source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """
                await self.conn.executemany(
                    sql_pos,
                    [
                        (
                            account_id,
                            str(p["symbol"]),
                            str(p["currency"]),
                            str(p["region"]),
                            str(p["quantity"]),
                            str(p["avg_cost"]),
                            str(p["latest_price"]),
                            str(p["market_value"]),
                            str(p["market_value_base"]),
                            str(p["unrealized_pnl"]),
                            str(p["unrealized_pnl_base"]),
                            str(p["unrealized_pnl_pct"]),
                            str(p["realized_pnl"]),
                            str(p["weight_pct"]),
                            str(p.get("price_source") or "market"),
                            str(p.get("updated_at") or now_iso),
                        )
                        for p in positions
                    ],
                )

    async def list_portfolio_positions(
        self, account_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Read persisted `portfolio_positions` snapshot rows."""
        if account_id and account_id.strip():
            sql = """
            SELECT account_id, symbol, currency, region, quantity, avg_cost,
                   latest_price, market_value, market_value_base, unrealized_pnl,
                   unrealized_pnl_base, unrealized_pnl_pct, realized_pnl,
                   weight_pct, price_source, updated_at
            FROM portfolio_positions
            WHERE account_id = ?
            ORDER BY symbol ASC;
            """
            params: tuple[Any, ...] = (account_id.strip(),)
        else:
            sql = """
            SELECT account_id, symbol, currency, region, quantity, avg_cost,
                   latest_price, market_value, market_value_base, unrealized_pnl,
                   unrealized_pnl_base, unrealized_pnl_pct, realized_pnl,
                   weight_pct, price_source, updated_at
            FROM portfolio_positions
            ORDER BY account_id ASC, symbol ASC;
            """
            params = ()
        rows = await self._fetch_all(sql, params)
        return [
            {
                "account_id": str(r[0]),
                "symbol": str(r[1]),
                "currency": str(r[2]),
                "region": str(r[3]),
                "quantity": str(r[4]),
                "avg_cost": str(r[5]),
                "latest_price": str(r[6]),
                "market_value": str(r[7]),
                "market_value_base": str(r[8]),
                "unrealized_pnl": str(r[9]),
                "unrealized_pnl_base": str(r[10]),
                "unrealized_pnl_pct": str(r[11]),
                "realized_pnl": str(r[12]),
                "weight_pct": str(r[13]),
                "price_source": str(r[14]),
                "updated_at": str(r[15]),
            }
            for r in rows
        ]

    async def get_portfolio_risk_settings(self) -> dict[str, Any]:
        """Read local portfolio concentration soft-alert thresholds."""
        sql = """
        SELECT max_single_weight_pct, max_sector_weight_pct, updated_at
        FROM portfolio_risk_settings
        WHERE setting_id = 'default'
        LIMIT 1;
        """
        row = await self._fetch_one(sql)
        if row is None:
            return {
                "setting_id": "default",
                "max_single_weight_pct": "30.00",
                "max_sector_weight_pct": "50.00",
                "updated_at": "",
            }
        return {
            "setting_id": "default",
            "max_single_weight_pct": str(row[0]),
            "max_sector_weight_pct": str(row[1]),
            "updated_at": str(row[2] or ""),
        }

    async def upsert_portfolio_risk_settings(
        self,
        *,
        max_single_weight_pct: str,
        max_sector_weight_pct: str,
    ) -> dict[str, Any]:
        """Persist local portfolio concentration soft-alert thresholds."""
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self.batch_transaction():
            await self.conn.execute(
                """
                INSERT INTO portfolio_risk_settings (
                    setting_id, max_single_weight_pct, max_sector_weight_pct, updated_at
                ) VALUES ('default', ?, ?, ?)
                ON CONFLICT(setting_id) DO UPDATE SET
                    max_single_weight_pct = excluded.max_single_weight_pct,
                    max_sector_weight_pct = excluded.max_sector_weight_pct,
                    updated_at = excluded.updated_at;
                """,
                (max_single_weight_pct, max_sector_weight_pct, now_iso),
            )
        return {
            "setting_id": "default",
            "max_single_weight_pct": max_single_weight_pct,
            "max_sector_weight_pct": max_sector_weight_pct,
            "updated_at": now_iso,
        }

    async def upsert_portfolio_price_alert(
        self,
        *,
        account_id: str,
        symbol: str,
        take_profit_price: str | None,
        stop_loss_price: str | None,
        notes: str = "",
    ) -> dict[str, Any]:
        """Insert or update per-symbol soft take-profit / stop-loss price alert."""
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self.batch_transaction():
            await self.conn.execute(
                """
                INSERT INTO portfolio_price_alerts (
                    account_id, symbol, take_profit_price, stop_loss_price, notes, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(account_id, symbol) DO UPDATE SET
                    take_profit_price = excluded.take_profit_price,
                    stop_loss_price = excluded.stop_loss_price,
                    notes = excluded.notes,
                    updated_at = excluded.updated_at;
                """,
                (account_id, symbol, take_profit_price, stop_loss_price, notes, now_iso),
            )
        return {
            "account_id": account_id,
            "symbol": symbol,
            "take_profit_price": take_profit_price,
            "stop_loss_price": stop_loss_price,
            "notes": notes,
            "updated_at": now_iso,
        }

    async def delete_portfolio_price_alert(
        self,
        *,
        account_id: str,
        symbol: str,
    ) -> bool:
        """Delete per-symbol soft price alert if present."""
        async with self.batch_transaction():
            cur = await self.conn.execute(
                "DELETE FROM portfolio_price_alerts WHERE account_id = ? AND symbol = ?;",
                (account_id, symbol),
            )
            return int(cur.rowcount or 0) > 0

    async def list_portfolio_price_alerts(
        self,
        *,
        account_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """List saved per-symbol soft take-profit / stop-loss alerts."""
        if account_id and account_id.strip():
            sql = """
            SELECT account_id, symbol, take_profit_price, stop_loss_price, notes, updated_at
            FROM portfolio_price_alerts
            WHERE account_id = ?
            ORDER BY symbol ASC;
            """
            params: tuple[Any, ...] = (account_id.strip(),)
        else:
            sql = """
            SELECT account_id, symbol, take_profit_price, stop_loss_price, notes, updated_at
            FROM portfolio_price_alerts
            ORDER BY account_id ASC, symbol ASC;
            """
            params = ()
        rows = await self._fetch_all(sql, params)
        return [
            {
                "account_id": str(r[0]),
                "symbol": str(r[1]),
                "take_profit_price": str(r[2]) if r[2] is not None else None,
                "stop_loss_price": str(r[3]) if r[3] is not None else None,
                "notes": str(r[4] or ""),
                "updated_at": str(r[5] or ""),
            }
            for r in rows
        ]

    async def get_portfolio_nav_cache(
        self,
        *,
        cache_key: str,
        write_epoch: int,
    ) -> dict[str, Any] | None:
        """Fetch cached NAV payload matching exact `cache_key` and `write_epoch`."""
        sql = """
        SELECT payload_json
        FROM portfolio_nav_cache
        WHERE cache_key = ? AND write_epoch = ?
        LIMIT 1;
        """
        row = await self._fetch_one(sql, (cache_key, int(write_epoch)))
        if row is None:
            return None
        try:
            parsed = json.loads(str(row[0]))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    async def upsert_portfolio_nav_cache(
        self,
        *,
        cache_key: str,
        account_id: str,
        cost_method: str,
        benchmark: str,
        write_epoch: int,
        payload: dict[str, Any],
    ) -> None:
        """Persist precomputed NAV curve keyed by epoch, method, benchmark, and date range."""
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        payload_json = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        async with self.batch_transaction():
            await self.conn.execute(
                """
                INSERT INTO portfolio_nav_cache (
                    cache_key, account_id, cost_method, benchmark,
                    write_epoch, payload_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(cache_key) DO UPDATE SET
                    account_id = excluded.account_id,
                    cost_method = excluded.cost_method,
                    benchmark = excluded.benchmark,
                    write_epoch = excluded.write_epoch,
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at;
                """,
                (
                    cache_key,
                    account_id,
                    cost_method,
                    benchmark,
                    int(write_epoch),
                    payload_json,
                    now_iso,
                ),
            )

    async def invalidate_portfolio_nav_cache(self, account_id: str | None = None) -> int:
        """Invalidate NAV cache rows for one account or across all accounts."""
        async with self.batch_transaction():
            if account_id and account_id.strip():
                cur = await self.conn.execute(
                    "DELETE FROM portfolio_nav_cache WHERE account_id = ?;",
                    (account_id.strip(),),
                )
            else:
                cur = await self.conn.execute("DELETE FROM portfolio_nav_cache;")
            return int(cur.rowcount or 0)
