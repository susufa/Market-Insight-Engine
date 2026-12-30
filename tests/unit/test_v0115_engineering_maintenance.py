"""Regression tests for v0.11.5 engineering maintenance (5A/5B/5C)."""

from __future__ import annotations

import asyncio
import importlib
import sqlite3
from pathlib import Path
from typing import Any

import pytest
from starlette.requests import Request

from api.auth import is_effective_https
from api.container import AppContainer
from api.v1 import market as market_api
from api.v1 import ml_plugins, system_core
from config.settings import Settings, get_settings
from core.audit_log import sanitize_audit_detail
from news import governance as news_gov
from news import semantic_search
from storage.parquet_manager import ParquetStorageManager
from storage.sqlite import migrations as sqlite_migrations
from storage.sqlite.migrations import LATEST_SCHEMA_VERSION
from storage.sqlite_meta import SQLiteMetadataManager


def _schema_fingerprint(db_path: Path) -> dict[str, Any]:
    """Extract normalized table columns and indexes for schema equivalence checks."""
    conn = sqlite3.connect(str(db_path))
    try:
        tables = sorted(
            r[0]
            for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
            ).fetchall()
        )
        cols: dict[str, list[tuple[Any, ...]]] = {}
        idxs: dict[str, list[str]] = {}
        for tbl in tables:
            cols[tbl] = [
                (r[1], str(r[2]).upper(), int(r[3]), r[4], int(r[5]))
                for r in conn.execute(f'PRAGMA table_info("{tbl}");').fetchall()
            ]
            # Exclude auto-indexes whose generated names vary by creation order
            idxs[tbl] = sorted(
                r[1]
                for r in conn.execute(f'PRAGMA index_list("{tbl}");').fetchall()
                if not str(r[1]).startswith("sqlite_autoindex_")
            )
        return {"tables": tables, "cols": cols, "idxs": idxs}
    finally:
        conn.close()


def test_fresh_baseline_matches_stepwise_migrations(tmp_path: Path) -> None:
    """Fresh baseline v19 DDL must match incremental v1->v19 schema columns and indexes."""
    fresh_path = tmp_path / "fresh.db"
    step_path = tmp_path / "stepwise.db"

    async def _init_both() -> None:
        fresh = SQLiteMetadataManager(fresh_path)
        await fresh.connect()
        await fresh.close()

        step = SQLiteMetadataManager(step_path)
        step._conn = await importlib.import_module("aiosqlite").connect(str(step_path))
        await step._conn.execute("PRAGMA foreign_keys = ON;")
        for ver in range(1, LATEST_SCHEMA_VERSION + 1):
            mig_fn = getattr(sqlite_migrations, f"_migrate_v{ver}")
            await mig_fn(step._conn)
        await step._conn.commit()
        await step.close()

    asyncio.run(_init_both())
    fresh_fp = _schema_fingerprint(fresh_path)
    step_fp = _schema_fingerprint(step_path)
    assert fresh_fp["tables"] == step_fp["tables"]
    for tbl in fresh_fp["tables"]:
        assert sorted(fresh_fp["cols"][tbl]) == sorted(step_fp["cols"][tbl]), (
            f"Column mismatch on table {tbl}"
        )
        assert fresh_fp["idxs"][tbl] == step_fp["idxs"][tbl], f"Index mismatch on table {tbl}"


def test_app_container_double_start_stop_cleanup(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Starting and shutting down AppContainer twice leaves no lingering resources."""
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    get_settings.cache_clear()
    market_api._storage_engine = None

    async def _run() -> None:
        container = AppContainer(settings=get_settings())
        for _ in range(2):
            eng = await container.get_storage()
            assert eng is not None
            assert container.storage_engine is eng
            await container.shutdown()
            assert container.storage_engine is None
            assert container.task_manager is None
            assert container.scheduler is None
            assert market_api._storage_engine is None

    try:
        asyncio.run(_run())
    finally:
        market_api._storage_engine = None
        get_settings.cache_clear()


def test_parquet_tiered_disabled_raises_explicit_error(tmp_path: Path) -> None:
    """Non-tiered legacy write path is removed; tiered_enabled=False fails fast."""
    with pytest.raises(ValueError, match="tiered"):
        ParquetStorageManager(
            tmp_path / "production",
            tmp_path / "staging",
            tmp_path / "quarantine",
            tiered_enabled=False,
        )


def test_ml_loopback_peers_excludes_testclient() -> None:
    """Production loopback peer allowlist must never include 'testclient'."""
    assert "testclient" not in ml_plugins._LOOPBACK_PEERS
    assert "127.0.0.1" in ml_plugins._LOOPBACK_PEERS


def test_is_effective_https_respects_trusted_proxies() -> None:
    """X-Forwarded-Proto is honored only when peer IP is in trusted_proxies."""
    cfg_untrusted = Settings(env="test", trusted_proxies=[])
    cfg_trusted = Settings(env="test", trusted_proxies=["10.0.0.1"])

    def _req(peer: str, proto: str) -> Request:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/",
            "scheme": "http",
            "client": (peer, 12345),
            "headers": [(b"x-forwarded-proto", proto.encode("ascii"))],
        }
        return Request(scope)

    assert is_effective_https(_req("10.0.0.1", "https"), cfg_untrusted) is False
    assert is_effective_https(_req("10.0.0.1", "https"), cfg_trusted) is True
    assert is_effective_https(_req("10.0.0.2", "https"), cfg_trusted) is False


def test_quick_check_coverage_keys_match_overview() -> None:
    """System core quick-check response keeps legacy keys and overview-aligned keys."""
    src = Path(system_core.__file__).read_text(encoding="utf-8")
    assert '"cached_securities_count"' in src
    assert '"covered_symbols_count"' in src


def test_subpackage_and_facade_reexports() -> None:
    """New __init__.py packages and 5B split facades remain importable."""
    for mod_name in (
        "models.baselines",
        "models.ml",
        "models.validation",
        "models.arena",
        "models.plugin_sdk",
        "models.registry",
        "models.training_task_manager",
        "analysis.backtest",
        "api.v1.analysis",
        "api.v1.ml",
        "api.v1.prediction",
        "api.v1.market_watchlist",
        "api.v1.market_stream",
        "news.analyzer",
        "news.semantic_search",
        "portfolio.nav",
        "acquisition.service",
        "acquisition.task_manager",
        "storage.composite_engine",
    ):
        assert importlib.import_module(mod_name) is not None


def test_stg17_portfolio_delete_does_not_dirty_news_index(tmp_path: Path) -> None:
    """Deleting a portfolio account/trade must not mark news semantic index dirty."""
    src = (
        Path(__file__).resolve().parents[2] / "src" / "storage" / "sqlite" / "portfolio.py"
    ).read_text(encoding="utf-8")
    assert "semantic" not in src.lower()
    assert callable(semantic_search.get_news_semantic_index_manager)


def test_nws05_search_engine_word_boundary_and_mediatek_alias() -> None:
    """Substring false-positives are avoided while search engines stay blocked."""
    assert news_gov.is_blocked_search_engine("texaco") is False
    assert news_gov.is_blocked_search_engine("climbing") is False
    assert news_gov.is_blocked_search_engine("also.com") is False
    assert news_gov.is_blocked_search_engine("google") is True
    assert news_gov.is_blocked_search_engine("bing_news") is True
    assert news_gov.is_blocked_search_engine("https://news.google.com/rss") is True
    assert news_gov.is_blocked_search_engine("so.com") is True
    assert news_gov._EXPLICIT_ENTITY_ALIASES["MEDIATEK"] == "2454.TW"
    assert "MEDIANTEK" not in news_gov._EXPLICIT_ENTITY_ALIASES


def test_stg16_audit_log_like_escaping(tmp_path: Path) -> None:
    """Audit log LIKE filters escape '%' and '_' metacharacters literally."""

    async def _run() -> None:
        db = SQLiteMetadataManager(tmp_path / "audit.db")
        await db.connect()
        try:
            await db.insert_audit_log(
                action="auth_login",
                target="user_a",
                actor_ip="127.0.0.1",
                client_info="pytest",
                status="success",
                detail={"msg": "ok"},
            )
            await db.insert_audit_log(
                action="authXlogin",
                target="user%a",
                actor_ip="127.0.0.1",
                client_info="pytest",
                status="success",
                detail={"msg": "ok"},
            )
            rows_pct, cnt_pct = await db.list_audit_logs(target="%")
            assert cnt_pct == 1
            assert rows_pct[0]["target"] == "user%a"

            rows_und, cnt_und = await db.list_audit_logs(action="auth_")
            assert cnt_und == 1
            assert rows_und[0]["action"] == "auth_login"
        finally:
            await db.close()

    asyncio.run(_run())


def test_audit_log_uses_unified_secret_redaction() -> None:
    """sanitize_audit_detail scrubs sk-proj-, sk-ant-, AIza, and Bearer tokens."""
    sample = {
        "note": "leaked sk-proj-abc123456789 and sk-ant-xyz123456789 and Bearer secret_tok_99",
        "key2": "AIzaSyD1234567890abcdefghi",
    }
    cleaned = sanitize_audit_detail(sample)
    for token in ("sk-proj-abc123456789", "sk-ant-xyz123456789", "secret_tok_99", "AIzaSyD"):
        assert token not in str(cleaned)


def test_ml16_random_seed_zero_preserved_in_source() -> None:
    """Manifest builders must not coerce random_state=0 to 42 via `or 42`."""
    root = Path(__file__).resolve().parents[2] / "src" / "models"
    for rel in ("arena_report.py", "registry_artifacts.py"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "or 42" not in text, f"{rel} still swallows seed 0 with `or 42`"


def test_scr05_benchmark_script_exposes_io_profile_flag() -> None:
    """benchmark_hdd_storage.py supports explicit --io-profile hdd/ssd selection."""
    import sys

    scripts_dir = str(Path(__file__).resolve().parents[2] / "scripts")
    if scripts_dir not in sys.path:
        sys.path.insert(0, scripts_dir)
    bench = importlib.import_module("benchmark_hdd_storage")
    args = bench._parse_args(["--scale", "quick", "--io-profile", "hdd"])
    assert args.io_profile == "hdd"
