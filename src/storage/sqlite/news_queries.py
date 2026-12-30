"""Domain repository mixin `SQLiteNewsQueriesMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import UTC, datetime
from typing import Any

from core.market_profile import infer_listing_region
from core.security import escape_sql_like, validate_symbol
from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLiteNewsQueriesMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    async def get_news_semantic_index_meta(self) -> dict[str, Any]:
        """Read current news semantic index watermark & telemetry metadata."""
        sql = """
        SELECT index_id, backend, indexed_count, dimensions, vocab_size,
               content_digest, dirty, last_indexed_at, updated_at
        FROM news_semantic_index_meta
        WHERE index_id = 'default'
        LIMIT 1;
        """
        row = await self._fetch_one(sql)
        if row is None:
            return {
                "index_id": "default",
                "backend": "tfidf_svd",
                "indexed_count": 0,
                "dimensions": 0,
                "vocab_size": 0,
                "content_digest": "",
                "dirty": True,
                "last_indexed_at": None,
                "updated_at": "",
            }
        return {
            "index_id": str(row[0]),
            "backend": str(row[1]),
            "indexed_count": int(row[2] or 0),
            "dimensions": int(row[3] or 0),
            "vocab_size": int(row[4] or 0),
            "content_digest": str(row[5] or ""),
            "dirty": bool(int(row[6] or 0)),
            "last_indexed_at": str(row[7]) if row[7] else None,
            "updated_at": str(row[8] or ""),
        }

    async def upsert_news_semantic_index_meta(
        self,
        *,
        backend: str,
        indexed_count: int,
        dimensions: int,
        vocab_size: int,
        content_digest: str,
        dirty: bool,
        last_indexed_at: str | None,
    ) -> dict[str, Any]:
        """Persist semantic index telemetry atomically using reentrant write lock."""
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            await self.conn.execute(
                """
                INSERT INTO news_semantic_index_meta (
                    index_id, backend, indexed_count, dimensions, vocab_size,
                    content_digest, dirty, last_indexed_at, updated_at
                ) VALUES ('default', ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(index_id) DO UPDATE SET
                    backend = excluded.backend,
                    indexed_count = excluded.indexed_count,
                    dimensions = excluded.dimensions,
                    vocab_size = excluded.vocab_size,
                    content_digest = excluded.content_digest,
                    dirty = excluded.dirty,
                    last_indexed_at = excluded.last_indexed_at,
                    updated_at = excluded.updated_at;
                """,
                (
                    backend,
                    int(indexed_count),
                    int(dimensions),
                    int(vocab_size),
                    content_digest,
                    1 if dirty else 0,
                    last_indexed_at,
                    now_iso,
                ),
            )
        return {
            "index_id": "default",
            "backend": backend,
            "indexed_count": int(indexed_count),
            "dimensions": int(dimensions),
            "vocab_size": int(vocab_size),
            "content_digest": content_digest,
            "dirty": bool(dirty),
            "last_indexed_at": last_indexed_at,
            "updated_at": now_iso,
        }

    async def list_news_corpus_for_semantic_index(self) -> list[dict[str, Any]]:
        """Load full active news corpus with analysis attributes for offline vectorization."""
        sql = """
        SELECT ni.news_id, ni.url_hash, ni.title, ni.summary, ni.source_name,
               ni.source_tier, ni.category, ni.published_at, ni.related_symbols_json,
               ni.raw_url, ni.provider_id, ni.language, ni.created_at,
               na.analysis_id, na.authenticity_score, na.importance_level,
               na.sentiment_polarity, na.summary_json
        FROM news_items ni
        LEFT JOIN news_analyses na
          ON na.analysis_id = ni.latest_analysis_id
        ORDER BY ni.published_at DESC, ni.created_at DESC, ni.news_id DESC;
        """
        rows = await self._fetch_all(sql)
        out: list[dict[str, Any]] = []
        for r in rows:
            syms: list[str] = []
            with contextlib.suppress(Exception):
                syms = [str(s) for s in json.loads(str(r[8] or "[]"))]
            event_type = ""
            if r[17]:
                with contextlib.suppress(Exception):
                    ana_sum = json.loads(str(r[17]))
                    if isinstance(ana_sum, dict):
                        event_type = str(ana_sum.get("event_type") or "")
            out.append(
                {
                    "news_id": str(r[0]),
                    "url_hash": str(r[1]),
                    "title": str(r[2]),
                    "summary": str(r[3] or ""),
                    "source_name": str(r[4]),
                    "source_tier": str(r[5]),
                    "category": str(r[6]),
                    "published_at": str(r[7]),
                    "related_symbols": syms,
                    "raw_url": str(r[9]),
                    "provider_id": str(r[10]),
                    "language": str(r[11] or ""),
                    "created_at": str(r[12]),
                    "has_analysis": r[13] is not None,
                    "authenticity_score": float(r[14]) if r[14] is not None else None,
                    "importance_level": str(r[15]) if r[15] is not None else None,
                    "sentiment_polarity": str(r[16]) if r[16] is not None else None,
                    "event_type": event_type,
                }
            )
        return out

    async def query_news_fts_ranked(
        self,
        *,
        q: str,
        symbol: str | None = None,
        category: str | None = None,
        sentiment: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        """Query exact FTS5 (`bm25(news_fts)`) or `LIKE` fallback candidates."""
        stripped_q = str(q or "").strip()
        if not stripped_q:
            return []
        clauses: list[str] = []
        params: list[Any] = []
        if symbol and symbol.strip():
            clean_sym = validate_symbol(symbol.strip().upper())
            clauses.append(
                "EXISTS (SELECT 1 FROM news_item_symbols nis "
                "WHERE nis.news_id = ni.news_id AND nis.symbol = ?)"
            )
            params.append(clean_sym)
        if category and category.strip():
            clauses.append("ni.category = ?")
            params.append(category.strip().lower())
        if sentiment and sentiment.strip():
            clauses.append("LOWER(COALESCE(na.sentiment_polarity, 'neutral')) = ?")
            params.append(sentiment.strip().lower())
        if since and since.strip():
            clauses.append("ni.published_at >= ?")
            params.append(self._format_utc_iso(since.strip()))
        if until and until.strip():
            clauses.append("ni.published_at <= ?")
            params.append(self._format_utc_iso(until.strip()))

        fts_expr = self.build_fts5_match_expr(stripped_q)
        safe_lim = max(1, min(500, int(limit)))
        if fts_expr is not None:
            clauses.append("news_fts MATCH ?")
            where_sql = f"WHERE {' AND '.join(clauses)}"
            sql = f"""
            SELECT ni.news_id, ni.url_hash, ni.title, ni.summary,
                   ni.source_name, ni.source_tier, ni.category,
                   ni.published_at, ni.related_symbols_json, ni.raw_url,
                   ni.provider_id, ni.language, ni.created_at,
                   na.analysis_id, na.authenticity_score,
                   na.importance_level, na.sentiment_polarity,
                   na.summary_json, bm25(news_fts) AS rank_score
            FROM news_fts
            JOIN news_items ni ON ni.rowid = news_fts.rowid
            LEFT JOIN news_analyses na ON na.analysis_id = ni.latest_analysis_id
            {where_sql}
            ORDER BY rank_score ASC, ni.published_at DESC
            LIMIT ?;
            """
            exec_params: tuple[Any, ...] = (*params, fts_expr, safe_lim)
        else:
            escaped_q = f"%{escape_sql_like(stripped_q)}%"
            clauses.append("(ni.title LIKE ? ESCAPE '\\' OR ni.summary LIKE ? ESCAPE '\\')")
            where_sql = f"WHERE {' AND '.join(clauses)}"
            sql = f"""
            SELECT ni.news_id, ni.url_hash, ni.title, ni.summary,
                   ni.source_name, ni.source_tier, ni.category,
                   ni.published_at, ni.related_symbols_json, ni.raw_url,
                   ni.provider_id, ni.language, ni.created_at,
                   na.analysis_id, na.authenticity_score,
                   na.importance_level, na.sentiment_polarity,
                   na.summary_json, 0.0 AS rank_score
            FROM news_items ni
            LEFT JOIN news_analyses na ON na.analysis_id = ni.latest_analysis_id
            {where_sql}
            ORDER BY ni.published_at DESC, ni.news_id DESC
            LIMIT ?;
            """
            exec_params = (*params, escaped_q, escaped_q, safe_lim)

        rows = await self._fetch_all(sql, exec_params)
        out: list[dict[str, Any]] = []
        for r in rows:
            syms: list[str] = []
            with contextlib.suppress(Exception):
                syms = [str(s) for s in json.loads(str(r[8] or "[]"))]
            ev_type = ""
            if r[17]:
                with contextlib.suppress(Exception):
                    parsed = json.loads(str(r[17]))
                    if isinstance(parsed, dict):
                        ev_type = str(parsed.get("event_type") or "")
            out.append(
                {
                    "news_id": str(r[0]),
                    "url_hash": str(r[1]),
                    "title": str(r[2]),
                    "summary": str(r[3] or ""),
                    "source_name": str(r[4]),
                    "source_tier": str(r[5]),
                    "category": str(r[6]),
                    "published_at": str(r[7]),
                    "related_symbols": syms,
                    "raw_url": str(r[9]),
                    "provider_id": str(r[10]),
                    "language": str(r[11] or ""),
                    "created_at": str(r[12]),
                    "has_analysis": r[13] is not None,
                    "authenticity_score": float(r[14]) if r[14] is not None else None,
                    "importance_level": str(r[15]) if r[15] is not None else None,
                    "sentiment_polarity": str(r[16]) if r[16] is not None else None,
                    "event_type": ev_type,
                }
            )
        return out

    async def list_news_for_event_study(
        self,
        *,
        symbol: str | None = None,
        sentiment: str | None = None,
        since: str | None = None,
        until: str | None = None,
        limit: int = 2000,
    ) -> list[dict[str, Any]]:
        """Query news joined with `news_item_symbols`, `news_analyses`, and `securities`."""
        clauses: list[str] = []
        params: list[Any] = []
        if symbol and symbol.strip():
            clauses.append("nis.symbol = ?")
            params.append(validate_symbol(symbol.strip().upper()))
        if sentiment and sentiment.strip():
            clauses.append("LOWER(COALESCE(na.sentiment_polarity, 'neutral')) = ?")
            params.append(sentiment.strip().lower())
        if since and since.strip():
            clauses.append("ni.published_at >= ?")
            params.append(self._format_utc_iso(since.strip()))
        if until and until.strip():
            clauses.append("ni.published_at <= ?")
            params.append(self._format_utc_iso(until.strip()))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
        SELECT ni.news_id, ni.title, ni.summary, ni.category, ni.published_at,
               ni.source_name, ni.source_tier, nis.symbol,
               na.importance_level, na.sentiment_polarity, na.summary_json,
               sec.industry, sec.asset_type, sec.name
        FROM news_items ni
        JOIN news_item_symbols nis ON nis.news_id = ni.news_id
        LEFT JOIN news_analyses na ON na.analysis_id = ni.latest_analysis_id
        LEFT JOIN securities sec ON sec.symbol = nis.symbol
        {where_sql}
        ORDER BY ni.published_at DESC, ni.news_id DESC
        LIMIT ?;
        """
        safe_lim = max(1, min(5000, int(limit)))
        rows = await self._fetch_all(sql, (*params, safe_lim))

        out: list[dict[str, Any]] = []
        for r in rows:
            ev_type = ""
            if r[10]:
                with contextlib.suppress(Exception):
                    parsed = json.loads(str(r[10]))
                    if isinstance(parsed, dict):
                        ev_type = str(parsed.get("event_type") or "")
            out.append(
                {
                    "news_id": str(r[0]),
                    "title": str(r[1]),
                    "summary": str(r[2] or ""),
                    "category": str(r[3] or "finance"),
                    "published_at": str(r[4]),
                    "source_name": str(r[5]),
                    "source_tier": str(r[6]),
                    "symbol": str(r[7]),
                    "importance_level": str(r[8]) if r[8] is not None else "P2",
                    "sentiment_polarity": str(r[9]) if r[9] is not None else "neutral",
                    "analysis_event_type": ev_type,
                    "industry": str(r[11] or ""),
                    "asset_type": str(r[12] or ""),
                    "security_name": str(r[13] or str(r[7])),
                }
            )
        return out

    async def list_major_news_events(
        self,
        *,
        symbol: str,
        start_date: str | None = None,
        end_date: str | None = None,
        min_importance: str = "P1",
    ) -> list[dict[str, Any]]:
        """
        Return analyzed news records linked to `symbol` via `related_symbols` or LLM
        `affected_symbols`, filtered by `min_importance`, mapped to exchange trade date.
        """
        from core.market_profile import to_exchange_trade_date

        clean_sym = validate_symbol(symbol.strip().upper())
        rank_map = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
        max_rank = rank_map.get(str(min_importance or "P1").strip().upper(), 1)
        like_pat = f'%"{escape_sql_like(clean_sym)}"%'
        sql = """
        SELECT news_items.news_id, news_items.title, news_items.source_name,
               news_items.published_at, news_items.related_symbols_json,
               latest_ana.analysis_id, latest_ana.authenticity_score,
               latest_ana.importance_level, latest_ana.sentiment_polarity,
               latest_ana.price_reaction_json, latest_ana.summary_json, latest_ana.created_at
        FROM news_items
        INNER JOIN (
            SELECT news_id, analysis_id, authenticity_score, importance_level,
                   sentiment_polarity, price_reaction_json, summary_json, created_at,
                   ROW_NUMBER() OVER (
                       PARTITION BY news_id
                       ORDER BY created_at DESC, analysis_id DESC
                   ) AS rn
            FROM news_analyses
        ) latest_ana
          ON latest_ana.news_id = news_items.news_id AND latest_ana.rn = 1
        WHERE (
            news_items.related_symbols_json LIKE ? ESCAPE '\\'
            OR latest_ana.summary_json LIKE ? ESCAPE '\\'
        )
        ORDER BY news_items.published_at DESC, news_items.news_id DESC;
        """
        rows = await self._fetch_all(sql, (like_pat, like_pat))

        region = infer_listing_region(clean_sym)
        matched: list[dict[str, Any]] = []
        for r in rows:
            imp = str(r[7] or "").strip().upper()
            if rank_map.get(imp, 99) > max_rank:
                continue
            rel_syms: list[str] = []
            with contextlib.suppress(Exception):
                rel_syms = [str(s).strip().upper() for s in json.loads(str(r[4] or "[]"))]
            summary_obj: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                summary_obj = json.loads(str(r[10] or "{}"))
            aff_syms = [
                str(s).strip().upper()
                for s in (summary_obj.get("affected_symbols") or [])
                if isinstance(s, str)
            ]
            if clean_sym not in rel_syms and clean_sym not in aff_syms:
                continue

            published_at = str(r[3])
            try:
                trade_date = to_exchange_trade_date(published_at, region)
            except Exception:
                trade_date = published_at[:10]

            if start_date and trade_date < start_date.strip()[:10]:
                continue
            if end_date and trade_date > end_date.strip()[:10]:
                continue

            reaction: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                reaction = json.loads(str(r[9] or "{}"))

            matched.append(
                {
                    "news_id": str(r[0]),
                    "title": str(r[1]),
                    "source_name": str(r[2]),
                    "published_at": published_at,
                    "trade_date": trade_date,
                    "importance_level": imp,
                    "credibility_score": float(r[6]) if r[6] is not None else 0.0,
                    "sentiment": str(r[8] or "neutral"),
                    "reaction_regime": str(reaction.get("reaction_regime") or "pending_market"),
                }
            )
        return matched

    async def load_symbol_alias_map(self, limit: int = 8000) -> dict[str, str]:
        """Build extra `name -> symbol` dictionary from SQLite `securities` table."""
        safe_limit = max(100, min(15000, int(limit)))
        aliases: dict[str, str] = {}
        rows = await self._fetch_all(
            "SELECT symbol, name, en_name FROM securities LIMIT ?;",
            (safe_limit,),
        )
        for sym_raw, name_raw, en_raw in rows:
            sym = str(sym_raw or "").strip().upper()
            if not sym:
                continue
            name = str(name_raw or "").strip()
            if name and not name.isascii() and len(name) >= 2:
                aliases.setdefault(name, sym)
            en_name = str(en_raw or "").strip()
            if en_name and len(en_name) >= 5:
                first_tok = en_name.split()[0]
                if len(first_tok) >= 5 and first_tok.isalpha():
                    aliases.setdefault(first_tok.upper(), sym)
        return aliases
