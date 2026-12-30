"""Typing-only host base for SQLite repository mixins (`mypy --strict`, zero runtime cost)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import sqlite3
    from collections.abc import Sequence
    from contextlib import AbstractAsyncContextManager
    from datetime import datetime
    from pathlib import Path
    from typing import Any

    import aiosqlite

    from storage.read_cache import ShortTTLCache
    from storage.sqlite.connection import _LoopWriteState

    class SQLiteMixinBase:
        """Static contract provided by `SQLiteConnectionMixin` and sibling mixins."""

        db_path: Path
        read_cache: ShortTTLCache
        _conn: aiosqlite.Connection | None
        _catalog_bootstrapped: bool

        @property
        def conn(self) -> aiosqlite.Connection: ...

        def _get_loop_state(self) -> _LoopWriteState: ...

        def _write_section(self) -> AbstractAsyncContextManager[None]: ...

        def batch_transaction(
            self, *, immediate: bool = False
        ) -> AbstractAsyncContextManager[None]: ...

        async def _fetch_one(
            self, sql: str, params: Sequence[Any] = ()
        ) -> aiosqlite.Row | tuple[Any, ...] | None: ...

        async def _fetch_all(
            self, sql: str, params: Sequence[Any] = ()
        ) -> list[aiosqlite.Row | tuple[Any, ...]]: ...

        async def _execute_write(self, sql: str, params: Sequence[Any] = ()) -> int: ...

        def get_sync_connection(self) -> sqlite3.Connection: ...

        def build_fts5_match_expr(self, raw_query: str) -> str | None: ...

        @staticmethod
        def _format_utc_iso(value: datetime | str) -> str: ...

        async def prune_expired_news(self, retention_days: int = 90) -> int: ...

        async def get_watchlist_item(self, symbol: str) -> dict[str, Any] | None: ...
else:
    class SQLiteMixinBase:
        """Empty runtime base so MRO and initialization stay untouched."""


__all__ = ["SQLiteMixinBase"]
