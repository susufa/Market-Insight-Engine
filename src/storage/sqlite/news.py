"""Domain repository mixin `SQLiteNewsMixin` split from `sqlite_meta.py`."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from core.security import escape_sql_like, validate_symbol
from storage.sqlite._mixin_typing import SQLiteMixinBase

logger = logging.getLogger(__name__)


class SQLiteNewsMixin(SQLiteMixinBase):
    """SQLite domain repository mixin (expects `SQLiteConnectionMixin` base)."""

    @staticmethod
    def _format_utc_iso(value: datetime | str) -> str:
        if isinstance(value, datetime):
            dt = value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
            return dt.strftime("%Y-%m-%dT%H:%M:%SZ")
        text = str(value or "").strip()
        if text.endswith("Z"):
            text = f"{text[:-1]}+00:00"
        dt = datetime.fromisoformat(text)
        dt = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
        return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _merge_symbol_lists(*groups: list[str]) -> list[str]:
        seen: set[str] = set()
        merged: list[str] = []
        for group in groups:
            for item in group:
                sym = str(item or "").strip().upper()
                if sym and sym not in seen:
                    seen.add(sym)
                    merged.append(sym)
        return merged

    async def upsert_news_items(self, articles: list[Any]) -> tuple[int, int]:
        """
        Batch upsert standardized news articles into `news_items` within a single
        ACID transaction, deduplicating by `url_hash` and merging `related_symbols`.

        Returns `(inserted_count, deduplicated_count)`.
        """
        if not articles:
            return 0, 0

        deduped_in_batch: dict[str, dict[str, Any]] = {}
        internal_dups = 0
        now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        for art in articles:
            if isinstance(art, dict):
                url_hash = str(art["url_hash"]).strip().lower()
                news_id = str(art["news_id"]).strip()
                title = str(art["title"]).strip()
                summary = str(art.get("summary") or "").strip()
                source_name = str(art["source_name"]).strip()
                source_tier = str(art["source_tier"]).strip()
                category = str(art["category"]).strip()
                pub_iso = self._format_utc_iso(art["published_at"])
                syms = self._merge_symbol_lists(list(art.get("related_symbols") or []))
                raw_url = str(art["raw_url"]).strip()
                provider_id = str(art["provider_id"]).strip().lower()
                language = str(art.get("language") or "").strip().lower()
            else:
                url_hash = str(art.url_hash).strip().lower()
                news_id = str(art.news_id).strip()
                title = str(art.title).strip()
                summary = str(art.summary or "").strip()
                source_name = str(art.source_name).strip()
                source_tier = str(art.source_tier).strip()
                category = str(art.category).strip()
                pub_iso = self._format_utc_iso(art.published_at)
                syms = self._merge_symbol_lists(list(art.related_symbols or []))
                raw_url = str(art.raw_url).strip()
                provider_id = str(art.provider_id).strip().lower()
                language = str(art.language or "").strip().lower()

            if url_hash in deduped_in_batch:
                internal_dups += 1
                existing = deduped_in_batch[url_hash]
                existing["related_symbols"] = self._merge_symbol_lists(
                    existing["related_symbols"], syms
                )
                if not existing["summary"] and summary:
                    existing["summary"] = summary
                continue

            deduped_in_batch[url_hash] = {
                "news_id": news_id,
                "url_hash": url_hash,
                "title": title,
                "summary": summary,
                "source_name": source_name,
                "source_tier": source_tier,
                "category": category,
                "published_at": pub_iso,
                "related_symbols": syms,
                "raw_url": raw_url,
                "provider_id": provider_id,
                "language": language,
                "created_at": now_iso,
            }

        hashes = list(deduped_in_batch.keys())
        sql_upsert = """
        INSERT INTO news_items (
            news_id, url_hash, title, summary, source_name, source_tier,
            category, published_at, related_symbols_json, raw_url,
            provider_id, language, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(url_hash) DO UPDATE SET
            related_symbols_json = excluded.related_symbols_json,
            summary = CASE
                WHEN TRIM(news_items.summary) = '' THEN excluded.summary
                ELSE news_items.summary
            END;
        """

        existing_map: dict[str, tuple[str, list[str]]] = {}
        async with self._write_section():
            for idx in range(0, len(hashes), 200):
                chunk = hashes[idx : idx + 200]
                placeholders = ",".join("?" for _ in chunk)
                async with self.conn.execute(
                    f"SELECT url_hash, news_id, related_symbols_json FROM news_items "
                    f"WHERE url_hash IN ({placeholders});",
                    tuple(chunk),
                ) as cur:
                    for row in await cur.fetchall():
                        prev_syms: list[str] = []
                        with contextlib.suppress(Exception):
                            prev_syms = [str(s) for s in json.loads(str(row[2] or "[]"))]
                        existing_map[str(row[0])] = (str(row[1]), prev_syms)

            params: list[tuple[Any, ...]] = []
            junction_pairs: list[tuple[str, str]] = []
            for h, rec in deduped_in_batch.items():
                prev_entry = existing_map.get(h)
                effective_nid = prev_entry[0] if prev_entry is not None else rec["news_id"]
                prev_syms = prev_entry[1] if prev_entry is not None else []
                merged_syms = self._merge_symbol_lists(prev_syms, rec["related_symbols"])
                params.append(
                    (
                        rec["news_id"],
                        rec["url_hash"],
                        rec["title"],
                        rec["summary"],
                        rec["source_name"],
                        rec["source_tier"],
                        rec["category"],
                        rec["published_at"],
                        json.dumps(merged_syms, ensure_ascii=False),
                        rec["raw_url"],
                        rec["provider_id"],
                        rec["language"],
                        rec["created_at"],
                    )
                )
                for clean_sym in merged_syms:
                    junction_pairs.append((effective_nid, clean_sym))

            await self.conn.executemany(sql_upsert, params)
            if junction_pairs:
                await self.conn.executemany(
                    "INSERT OR IGNORE INTO news_item_symbols (news_id, symbol) VALUES (?, ?);",
                    junction_pairs,
                )
            await self.conn.execute(
                "UPDATE news_semantic_index_meta SET dirty = 1, updated_at = ? "
                "WHERE index_id = 'default';",
                (now_iso,),
            )

        db_dups = len(existing_map)
        inserted = max(0, len(hashes) - db_dups)
        if inserted > 0 or hashes:
            with contextlib.suppress(Exception):
                from news.semantic_search import get_news_semantic_index_manager  # noqa: PLC0415

                get_news_semantic_index_manager(self.db_path).mark_dirty()
        deduplicated = internal_dups + db_dups
        return inserted, deduplicated

    async def query_news_items(
        self,
        *,
        symbol: str | None = None,
        symbols: list[str] | None = None,
        category: str | None = None,
        since: str | None = None,
        until: str | None = None,
        q: str | None = None,
        source_tier: str | None = None,
        provider_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Query locally stored `news_items` with pagination and symbol/topic filters."""
        clauses: list[str] = []
        params: list[Any] = []

        if symbols is not None:
            cleaned_syms = list(
                dict.fromkeys(
                    validate_symbol(s.strip().upper())
                    for s in symbols
                    if isinstance(s, str) and s.strip()
                )
            )
            if not cleaned_syms:
                return [], 0
            placeholders = ",".join("?" for _ in cleaned_syms)
            clauses.append(
                f"EXISTS (SELECT 1 FROM news_item_symbols nis "
                f"WHERE nis.news_id = news_items.news_id AND nis.symbol IN ({placeholders}))"
            )
            params.extend(cleaned_syms)

        if symbol and symbol.strip():
            clean_sym = validate_symbol(symbol.strip().upper())
            clauses.append(
                "EXISTS (SELECT 1 FROM news_item_symbols nis "
                "WHERE nis.news_id = news_items.news_id AND nis.symbol = ?)"
            )
            params.append(clean_sym)
        if category and category.strip():
            clauses.append("news_items.category = ?")
            params.append(category.strip().lower())
        if source_tier and source_tier.strip():
            clauses.append("news_items.source_tier = ?")
            params.append(source_tier.strip().lower())
        if provider_id and provider_id.strip():
            clauses.append("news_items.provider_id = ?")
            params.append(provider_id.strip().lower())
        if since and since.strip():
            clauses.append("news_items.published_at >= ?")
            params.append(self._format_utc_iso(since.strip()))
        if until and until.strip():
            clauses.append("news_items.published_at <= ?")
            params.append(self._format_utc_iso(until.strip()))
        if q and q.strip():
            stripped_q = q.strip()
            fts_expr = self.build_fts5_match_expr(stripped_q)
            if fts_expr is not None:
                clauses.append(
                    "news_items.rowid IN (SELECT rowid FROM news_fts WHERE news_fts MATCH ?)"
                )
                params.append(fts_expr)
            else:
                escaped_q = f"%{escape_sql_like(stripped_q)}%"
                clauses.append(
                    "(news_items.title LIKE ? ESCAPE '\\' OR news_items.summary LIKE ? ESCAPE '\\')"
                )
                params.extend((escaped_q, escaped_q))

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        safe_limit = max(1, min(200, int(limit)))
        safe_offset = max(0, int(offset))

        row = await self._fetch_one(
            f"SELECT COUNT(*) FROM news_items {where_sql};",
            tuple(params),
        )
        total = int(row[0]) if row else 0

        sql_rows = f"""
        SELECT news_items.news_id, news_items.url_hash, news_items.title, news_items.summary,
               news_items.source_name, news_items.source_tier, news_items.category,
               news_items.published_at, news_items.related_symbols_json, news_items.raw_url,
               news_items.provider_id, news_items.language, news_items.created_at,
               latest_ana.analysis_id, latest_ana.authenticity_score,
               latest_ana.importance_level, latest_ana.sentiment_polarity
        FROM news_items
        LEFT JOIN news_analyses latest_ana
          ON latest_ana.analysis_id = news_items.latest_analysis_id
        {where_sql}
        ORDER BY news_items.published_at DESC, news_items.created_at DESC, news_items.news_id DESC
        LIMIT ? OFFSET ?;
        """
        rows = await self._fetch_all(sql_rows, (*params, safe_limit, safe_offset))

        items: list[dict[str, Any]] = []
        for r in rows:
            syms: list[str] = []
            with contextlib.suppress(Exception):
                syms = [str(s) for s in json.loads(str(r[8] or "[]"))]
            has_analysis = r[13] is not None
            items.append(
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
                    "has_analysis": has_analysis,
                    "importance_level": str(r[15]) if r[15] is not None else None,
                    "sentiment_polarity": str(r[16]) if r[16] is not None else None,
                    "authenticity_score": float(r[14]) if r[14] is not None else None,
                }
            )
        return items, total

    async def prune_expired_news(self, retention_days: int = 90) -> int:
        """
        Delete news items older than `retention_days` days cleanly.
        Associated `news_analyses` rows cascade-delete via SQLite foreign keys.
        """
        days = max(1, int(retention_days))
        cutoff_iso = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
        async with self._write_section():
            async with self.conn.execute(
                "DELETE FROM news_items WHERE published_at < ?;",
                (cutoff_iso,),
            ) as cur:
                deleted = int(cur.rowcount or 0)
            if deleted > 0:
                now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
                await self.conn.execute(
                    "UPDATE news_semantic_index_meta SET dirty = 1, updated_at = ? "
                    "WHERE index_id = 'default';",
                    (now_iso,),
                )
        if deleted > 0:
            with contextlib.suppress(Exception):
                from news.semantic_search import get_news_semantic_index_manager  # noqa: PLC0415

                get_news_semantic_index_manager(self.db_path).mark_dirty()
        return deleted

    async def get_news_stats(self) -> dict[str, Any]:
        """Return aggregate counts and freshness boundaries for `news_items`."""
        agg = await self._fetch_one(
            "SELECT COUNT(*), MIN(published_at), MAX(published_at) FROM news_items;"
        )
        total = int(agg[0]) if agg else 0
        oldest = str(agg[1]) if agg and agg[1] else None
        latest = str(agg[2]) if agg and agg[2] else None

        by_category: dict[str, int] = {"finance": 0, "ai": 0, "geopolitics": 0}
        for row in await self._fetch_all(
            "SELECT category, COUNT(*) FROM news_items GROUP BY category;"
        ):
            by_category[str(row[0])] = int(row[1])

        by_provider: dict[str, int] = {}
        for row in await self._fetch_all(
            "SELECT provider_id, COUNT(*) FROM news_items GROUP BY provider_id;"
        ):
            by_provider[str(row[0])] = int(row[1])

        an_row = await self._fetch_one("SELECT COUNT(*) FROM news_analyses;")
        analyses_count = int(an_row[0]) if an_row else 0

        return {
            "total_count": total,
            "by_category": by_category,
            "by_provider": by_provider,
            "analyses_count": analyses_count,
            "oldest_published_at": oldest,
            "latest_published_at": latest,
        }

    async def upsert_news_analysis(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Insert or update a `news_analyses` record (0.7.4 reserved schema)."""
        analysis_id = str(payload["analysis_id"]).strip()
        news_id = str(payload["news_id"]).strip()
        now_iso = str(payload.get("created_at") or datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"))
        sql = """
        INSERT INTO news_analyses (
            analysis_id, news_id, model_provider, model_name,
            authenticity_score, importance_level, sentiment_polarity,
            price_reaction_json, summary_json, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(analysis_id) DO UPDATE SET
            model_provider = excluded.model_provider,
            model_name = excluded.model_name,
            authenticity_score = excluded.authenticity_score,
            importance_level = excluded.importance_level,
            sentiment_polarity = excluded.sentiment_polarity,
            price_reaction_json = excluded.price_reaction_json,
            summary_json = excluded.summary_json,
            created_at = excluded.created_at;
        """
        async with self._write_section():
            await self.conn.execute(
                sql,
                (
                    analysis_id,
                    news_id,
                    str(payload.get("model_provider") or ""),
                    str(payload.get("model_name") or ""),
                    payload.get("authenticity_score"),
                    payload.get("importance_level"),
                    payload.get("sentiment_polarity"),
                    json.dumps(payload.get("price_reaction") or {}, ensure_ascii=False),
                    json.dumps(payload.get("summary") or {}, ensure_ascii=False),
                    now_iso,
                ),
            )
            await self.conn.execute(
                """
                UPDATE news_items
                SET latest_analysis_id = (
                    SELECT a.analysis_id
                    FROM news_analyses a
                    WHERE a.news_id = ?
                    ORDER BY a.created_at DESC, a.analysis_id DESC
                    LIMIT 1
                )
                WHERE news_id = ?;
                """,
                (news_id, news_id),
            )
        return {**payload, "analysis_id": analysis_id, "news_id": news_id, "created_at": now_iso}

    async def get_news_analyses_for_item(self, news_id: str) -> list[dict[str, Any]]:
        """List stored LLM analyses associated with a specific `news_id`."""
        rows = await self._fetch_all(
            """
            SELECT analysis_id, news_id, model_provider, model_name,
                   authenticity_score, importance_level, sentiment_polarity,
                   price_reaction_json, summary_json, created_at
            FROM news_analyses
            WHERE news_id = ?
            ORDER BY created_at DESC, analysis_id DESC;
            """,
            (str(news_id or "").strip(),),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            reaction: dict[str, Any] = {}
            summary_obj: dict[str, Any] = {}
            with contextlib.suppress(Exception):
                reaction = json.loads(str(r[7] or "{}"))
            with contextlib.suppress(Exception):
                summary_obj = json.loads(str(r[8] or "{}"))
            out.append(
                {
                    "analysis_id": str(r[0]),
                    "news_id": str(r[1]),
                    "model_provider": str(r[2] or ""),
                    "model_name": str(r[3] or ""),
                    "authenticity_score": r[4],
                    "importance_level": r[5],
                    "sentiment_polarity": r[6],
                    "price_reaction": reaction,
                    "summary": summary_obj,
                    "created_at": str(r[9]),
                }
            )
        return out

    async def get_news_item_by_id(self, news_id: str) -> dict[str, Any] | None:
        """Fetch a single `news_items` record with optional cached analysis summary."""
        clean_id = str(news_id or "").strip()
        if not clean_id:
            return None
        sql = """
        SELECT news_items.news_id, news_items.url_hash, news_items.title, news_items.summary,
               news_items.source_name, news_items.source_tier, news_items.category,
               news_items.published_at, news_items.related_symbols_json, news_items.raw_url,
               news_items.provider_id, news_items.language, news_items.created_at,
               latest_ana.analysis_id, latest_ana.authenticity_score,
               latest_ana.importance_level, latest_ana.sentiment_polarity
        FROM news_items
        LEFT JOIN news_analyses latest_ana
          ON latest_ana.analysis_id = news_items.latest_analysis_id
        WHERE news_items.news_id = ?
        LIMIT 1;
        """
        r = await self._fetch_one(sql, (clean_id,))
        if r is None:
            return None
        syms: list[str] = []
        with contextlib.suppress(Exception):
            syms = [str(s) for s in json.loads(str(r[8] or "[]"))]
        return {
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
            "importance_level": str(r[15]) if r[15] is not None else None,
            "sentiment_polarity": str(r[16]) if r[16] is not None else None,
            "authenticity_score": float(r[14]) if r[14] is not None else None,
        }

    async def get_news_analysis(self, news_id: str) -> dict[str, Any] | None:
        """Read-only fetch for the latest persisted analysis record matching `news_id`."""
        rows = await self.get_news_analyses_for_item(news_id)
        return rows[0] if rows else None

    async def list_recent_news_with_analysis_for_symbol(
        self,
        symbol: str | None,
        *,
        since_iso: str,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        norm_sym = (symbol or "").strip().upper()
        if norm_sym and norm_sym != "*":
            sql = """
                SELECT n.news_id, n.title, n.source_name, n.source_tier,
                       n.published_at, a.importance_level, a.sentiment_polarity,
                       ns.symbol AS matched_symbol
                FROM news_items n
                INNER JOIN news_item_symbols ns ON ns.news_id = n.news_id
                LEFT JOIN news_analyses a ON a.analysis_id = n.latest_analysis_id
                WHERE ns.symbol = ? AND n.published_at >= ?
                ORDER BY n.published_at DESC
                LIMIT ?;
            """
            args: tuple[Any, ...] = (norm_sym, since_iso, max(1, min(100, int(limit))))
        else:
            sql = """
                SELECT n.news_id, n.title, n.source_name, n.source_tier,
                       n.published_at, a.importance_level, a.sentiment_polarity,
                       n.related_symbols_json AS matched_symbol
                FROM news_items n
                LEFT JOIN news_analyses a ON a.analysis_id = n.latest_analysis_id
                WHERE n.published_at >= ?
                ORDER BY n.published_at DESC
                LIMIT ?;
            """
            args = (since_iso, max(1, min(100, int(limit))))
        rows = await self._fetch_all(sql, args)
        return [
            {
                "news_id": str(r[0]),
                "title": str(r[1]),
                "source_name": str(r[2]),
                "source_tier": str(r[3]),
                "published_at": str(r[4]),
                "importance_level": str(r[5] or ""),
                "sentiment_polarity": str(r[6] or ""),
                "matched_symbol": str(r[7] or norm_sym or "*"),
            }
            for r in rows
        ]
