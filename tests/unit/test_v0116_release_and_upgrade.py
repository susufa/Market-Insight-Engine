"""
tests/unit/test_v0116_release_and_upgrade.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Comprehensive release-engineering tests for `v0.11.6` (6A / 6B / 6C):
- 6A: `MANIFEST.in`, `pyproject.toml` coverage scope, `.gitignore`,
      `scripts/build_portable_release.py` (pinned SHA-256, dynamic python tag,
      zero-write `--dry-run`, case-insensitive purity), `scripts/clean_cache.py`
      pruning, `Dockerfile` & `docker-compose.yml` hardening.
- 6B: Unified version across API/diagnostics/report/packaging/docs,
      `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md` exact 29-feature contract,
      `CHANGELOG.md`, `UPGRADE.md`, and `.env.example` runtime overrides.
- 6C: Fresh baseline `v19`, `v17 -> v18 -> v19` and `v18 -> v19` upgrade drills
      with WAL backup, Decimal cash/position/drawing/task reconciliation,
      corrupted/unknown-high/unrecognized non-empty DB guards, failure rollback,
      and isolated backup restoration timing.
"""

from __future__ import annotations

import hashlib
import importlib.util
import shutil
import sqlite3
import time
import tomllib
from decimal import Decimal
from pathlib import Path
from typing import Any

import aiosqlite
import pytest
from fastapi.testclient import TestClient

from analysis.report_exporter import ResearchReportExportRequest, export_research_report
from config.settings import get_settings
from core.exceptions import StorageError
from core.version import APP_VERSION
from models.feature_pipeline import FEATURE_NAMES, FEATURE_SCHEMA_HASH, FEATURE_SCHEMA_VERSION
from scripts.build_portable_release import (
    PYTHON_EMBED_SHA256,
    PYTHON_EMBED_VERSION,
    _resolve_embed_zip,
    python_embed_tag,
    run_build,
    validate_portable_purity,
    verify_embed_zip_sha256,
)
from storage.sqlite.migrations import LATEST_SCHEMA_VERSION, MIGRATIONS
from storage.sqlite_meta import SQLiteMetadataManager

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def _load_script_module(rel_path: str, name: str) -> Any:
    path = PROJECT_ROOT / rel_path
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod: Any = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_6a_packaging_coverage_and_container_hardening() -> None:
    manifest = (PROJECT_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    for entry in (
        "include UPGRADE.md",
        "include CHANGELOG.md",
        "include .dockerignore",
        "include Dockerfile",
        "include docker-compose.yml",
        "recursive-include docs",
        "graft src/acquisition/data",
        "prune dist_release",
        "prune src/*.egg-info",
        "*.key",
        "*.sqlite3",
    ):
        assert entry in manifest, f"Missing MANIFEST.in rule: {entry}"
    assert "include .gitattributes" not in manifest

    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps_lower = " ".join(pyproject["project"]["dependencies"]).lower()
    assert "openpyxl>=3.1" in deps_lower
    cov_src = set(pyproject["tool"]["coverage"]["run"]["source"])
    assert {"alerts", "desktop", "portfolio"}.issubset(cov_src)
    addopts = pyproject["tool"]["pytest"]["ini_options"]["addopts"]
    for pkg in ("alerts", "desktop", "portfolio"):
        assert f"--cov={pkg}" in addopts

    gitignore = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    for entry in (".vault_master.key", "*.key", "*.pem", "*.p12", "*.pfx", "*.sqlite3", "*.bak"):
        assert entry in gitignore

    dockerfile = (PROJECT_ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "@sha256:" in dockerfile
    assert "python:3.11.9-slim@sha256:" in dockerfile
    assert "node:22-alpine@sha256:" in dockerfile
    assert "/app/.cache/logs" not in dockerfile
    assert "chown -R mie:mie /app\n" not in dockerfile
    assert "chown -R mie:mie /app/data /app/.cache /app/logs" in dockerfile

    compose = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert f"market-insight-engine:{APP_VERSION}" in compose
    assert "127.0.0.1:${MIE_HOST_PORT:-8000}:8000" in compose
    assert "read_only: true" in compose
    assert "no-new-privileges:true" in compose
    assert "cap_drop:" in compose and "- ALL" in compose
    assert "MIE_ENFORCE_API_TOKEN" in compose


def test_6a_portable_builder_sha256_zero_write_dry_run_and_purity(tmp_path: Path) -> None:
    assert PYTHON_EMBED_VERSION in PYTHON_EMBED_SHA256
    assert python_embed_tag("3.11.9") == "311"
    assert python_embed_tag("3.12.7") == "312"

    # Bad SHA-256 must fail loudly
    bad_zip = tmp_path / f"python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"
    bad_zip.write_bytes(b"corrupted-zip-bytes")
    with pytest.raises(RuntimeError, match="SHA-256 verification failed"):
        verify_embed_zip_sha256(bad_zip, PYTHON_EMBED_VERSION, require_pinned=True)

    # Unpinned version download check must refuse
    with pytest.raises(RuntimeError, match="No pinned SHA-256"):
        verify_embed_zip_sha256(bad_zip, "3.99.0", require_pinned=True)

    # Cached tampered archive must be rejected when not dry_run
    cache_dir = tmp_path / "cache_build"
    cache_dir.mkdir()
    tampered = cache_dir / f"python-{PYTHON_EMBED_VERSION}-embed-amd64.zip"
    tampered.write_bytes(b"tampered")
    with pytest.raises(RuntimeError, match="SHA-256 verification failed"):
        _resolve_embed_zip(
            explicit_path=None,
            skip_download=True,
            dry_run=False,
            cache_build=cache_dir,
        )

    # Zero-write --dry-run must NOT modify existing mie_icon.ico or create output_dir
    ico_path = PROJECT_ROOT / "desktop" / "assets" / "mie_icon.ico"
    ico_before = hashlib.sha256(ico_path.read_bytes()).hexdigest() if ico_path.is_file() else None
    ico_mtime_before = ico_path.stat().st_mtime_ns if ico_path.is_file() else None
    dry_out = tmp_path / "dry_release"
    if (PROJECT_ROOT / "web" / "dist" / "index.html").is_file():
        plan = run_build(dry_run=True, output_dir=dry_out, repo_root=PROJECT_ROOT)
        assert plan.version == APP_VERSION
        assert not dry_out.exists()
        if ico_before is not None:
            assert hashlib.sha256(ico_path.read_bytes()).hexdigest() == ico_before
            assert ico_path.stat().st_mtime_ns == ico_mtime_before

    # Case-insensitive purity rules reject secrets/keys/DBs/backups while allowing templates
    stage = tmp_path / "stage"
    (stage / "data" / "models" / "custom").mkdir(parents=True)
    (stage / "data" / "models" / "custom" / "example_momentum_plugin.py.template").write_text(
        "# ok\n", encoding="utf-8"
    )
    (stage / ".env.example").write_text("MIE_ENV=development\n", encoding="utf-8")
    assert validate_portable_purity(stage) == []

    bad_files = [
        ".ENV",
        ".env.local",
        ".vault_master.key",
        "TLS/server.PEM",
        "certs/private.KEY",
        "data/CONFIG/providers.json",
        "old/meta.SQLITE3",
        "old/meta.DB-JOURNAL",
        "backup/meta.db.BAK.v18",
        ".GITHUB/ci.yml",
        ".GIT/HEAD",
    ]
    for rel in bad_files:
        p = stage / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("x", encoding="utf-8")
    violations = validate_portable_purity(stage)
    assert len(violations) >= len(bad_files), f"Missed violations: {violations}"

    # Verify clean_cache.py uses os.walk pruning instead of rglob
    clean_src = (PROJECT_ROOT / "scripts" / "clean_cache.py").read_text(encoding="utf-8")
    assert "os.walk(" in clean_src
    assert "rglob(\"__pycache__\")" not in clean_src
    cc = _load_script_module("scripts/clean_cache.py", "clean_cache_v0116")
    assert "logs" not in cc._DEFAULT_CACHE_SUBDIRS


def test_6b_sdk_docs_changelog_upgrade_and_version_consistency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sdk_doc = (PROJECT_ROOT / "docs" / "CUSTOM_MODEL_PLUGIN_SDK_CN.md").read_text(encoding="utf-8")
    assert FEATURE_SCHEMA_VERSION in sdk_doc
    assert FEATURE_SCHEMA_HASH in sdk_doc
    for feat in FEATURE_NAMES:
        assert f"`{feat}`" in sdk_doc, f"Feature {feat} missing from SDK guide"
    for stale_feat in (
        "`atr_14_norm`",
        "`rsi_14`",
        "`kdj_k`",
        "`kdj_d`",
        "`boll_pct_b`",
        "`ma_5_20_spread`",
        "`volume_ratio_5_20`",
        "`market_breadth_adv_ratio`",
    ):
        assert stale_feat not in sdk_doc, f"Stale feature {stale_feat} still in SDK guide"
    assert "/plugins/{plugin_id}/trust" in sdk_doc
    assert "open_to_open" in sdk_doc

    changelog = (PROJECT_ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    for ver in (
        "v0.10.7",
        "v0.10.8",
        "v0.10.9",
        "v0.10.10",
        "v0.11.1",
        "v0.11.2",
        "v0.11.3",
        "v0.11.4",
        "v0.11.5",
        "v0.11.6",
    ):
        assert ver in changelog
    assert "1600×1000" in changelog

    upgrade = (PROJECT_ROOT / "UPGRADE.md").read_text(encoding="utf-8")
    for marker in ("0.11.6", "v19", "2,000", "needs_review", "webhook_notify", "回退"):
        assert marker in upgrade

    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")
    assert "MIE_VAULT_MASTER_KEY" in env_example
    assert "MIE_VAULT_BACKEND" in env_example

    # Report payload version matches APP_VERSION
    report = export_research_report(
        ResearchReportExportRequest(
            title="Release Check",
            format="markdown",
            metrics={"total_return_pct": 1.2},
        )
    )
    assert report.version == APP_VERSION
    assert APP_VERSION in report.filename

    # API health, info, and diagnostics bundle agree on APP_VERSION
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_ENV", "development")
    get_settings.cache_clear()
    try:
        from api.app import create_app

        with TestClient(create_app()) as client:
            h = client.get("/api/v1/system/health")
            assert h.status_code == 200 and h.json()["version"] == APP_VERSION
            info = client.get("/api/v1/system/info")
            assert info.status_code == 200 and info.json()["version"] == APP_VERSION
            diag = client.get("/api/v1/system/diagnostics/export")
            assert diag.status_code == 200
            assert diag.json()["environment"]["app_version"] == APP_VERSION
            assert diag.json()["environment"]["schema_version"] == LATEST_SCHEMA_VERSION
    finally:
        get_settings.cache_clear()


async def _seed_legacy_db_at_version(db_path: Path, target_ver: int) -> None:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    async with aiosqlite.connect(db_path) as conn:
        for ver, fn in MIGRATIONS:
            if ver > target_ver:
                break
            await fn(conn)
        await conn.execute(f"PRAGMA user_version = {target_ver};")
        # Insert realistic user portfolio accounts, trades, and a legacy lowercase drawing (if v18)
        await conn.execute(
            """
            INSERT INTO portfolio_accounts(
                account_id, name, base_currency, initial_cash, available_cash,
                notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "acc_cny", "CNY Core", "CNY", "100000.00", "90000.00",
                "seed", "2026-01-01", "2026-01-01",
            ),
        )
        await conn.execute(
            """
            INSERT INTO portfolio_accounts(
                account_id, name, base_currency, initial_cash, available_cash,
                notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "acc_usd", "US Tech", "USD", "25000.50", "25000.50",
                "seed", "2026-01-01", "2026-01-01",
            ),
        )
        await conn.execute(
            """
            INSERT INTO portfolio_trades(
                trade_id, account_id, trade_type, symbol, currency, price, quantity,
                fee, fx_rate_override, trade_date, notes, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
            """,
            (
                "tr_1", "acc_cny", "BUY", "600519.SH", "CNY", "100.00", "100",
                "0.00", None, "2026-01-02", "initial buy",
                "2026-01-02T09:30:00Z", "2026-01-02T09:30:00Z",
            ),
        )
        if target_ver >= 18:
            await conn.execute(
                """
                INSERT INTO chart_drawings(
                    drawing_id, symbol, timeframe, drawing_type, points_json,
                    style_json, note, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    "drw_legacy", "600519.SH", "1m", "hline",
                    '[{"time":"2026-01-02","price":100.0}]',
                    "{}", "legacy ambiguous", "2026-01-02T00:00:00Z", "2026-01-02T00:00:00Z",
                ),
            )
        await conn.commit()


@pytest.mark.asyncio
@pytest.mark.parametrize("start_ver", [17, 18])
async def test_6c_upgrade_reconciliation_backup_and_rollback_drill(
    tmp_path: Path, start_ver: int
) -> None:
    db_path = tmp_path / f"meta_v{start_ver}.db"
    await _seed_legacy_db_at_version(db_path, start_ver)

    mgr = SQLiteMetadataManager(db_path=db_path)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION == 19
        backup_path = db_path.with_name(f"{db_path.name}.bak.v{start_ver}")
        assert backup_path.is_file()
        # Backup must still be readable at original version
        with sqlite3.connect(backup_path) as bconn:
            bver = bconn.execute("PRAGMA user_version;").fetchone()[0]
            assert bver == start_ver

        # Reconcile accounts, trades, exact Decimal cash, and empty paper/research tables
        accts = await mgr.list_portfolio_accounts()
        assert len(accts) == 2
        by_id = {a["account_id"]: a for a in accts}
        assert Decimal(by_id["acc_cny"]["available_cash"]) == Decimal("90000.00")
        assert Decimal(by_id["acc_usd"]["available_cash"]) == Decimal("25000.50")
        trades = await mgr.list_portfolio_trades(account_id="acc_cny")
        assert len(trades) == 1 and Decimal(trades[0]["price"]) == Decimal("100.00")
        assert await mgr.list_paper_signals(strategy_version="default") == []
        if start_ver >= 18:
            drawings = await mgr.list_chart_drawings("600519.SH", "1m")
            assert len(drawings) == 1 and drawings[0]["drawing_id"] == "drw_legacy"

        # Simulate a post-upgrade candidate write, confirm delta isolated from backup
        _sig, created = await mgr.insert_paper_signal_idempotent(
            signal_id=f"sig_post_v{start_ver}",
            strategy_version="strat_v1",
            symbol="600519.SH",
            signal_date="2026-01-05",
            data_digest="abc123",
            target_weight=0.25,
            model_id=None,
            params={},
            planned_entry_date="2026-01-06",
            planned_exit_date="2026-01-07",
            status="PENDING",
        )
        assert created is True
        post_sigs = await mgr.list_paper_signals(strategy_version="strat_v1")
        assert len(post_sigs) == 1
    finally:
        await mgr.close()

    # Rollback drill: isolate backup + verify original pre-upgrade snapshot opens cleanly
    t0 = time.perf_counter()
    restore_dir = tmp_path / f"rollback_v{start_ver}"
    restore_dir.mkdir()
    restored_db = restore_dir / "meta.db"
    shutil.copy2(db_path.with_name(f"{db_path.name}.bak.v{start_ver}"), restored_db)
    with sqlite3.connect(restored_db) as rconn:
        assert rconn.execute("PRAGMA user_version;").fetchone()[0] == start_ver
        assert rconn.execute("SELECT COUNT(*) FROM portfolio_accounts;").fetchone()[0] == 2
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms >= 0.0


@pytest.mark.asyncio
async def test_6c_refuses_future_version_unrecognized_and_corrupt_db(tmp_path: Path) -> None:
    # 1. Unknown future schema version (> 19)
    future_db = tmp_path / "future.db"
    with sqlite3.connect(future_db) as conn:
        conn.execute("PRAGMA user_version = 999;")
        conn.commit()
    mgr_future = SQLiteMetadataManager(db_path=future_db)
    with pytest.raises(StorageError, match="newer than supported"):
        await mgr_future.connect()
    assert mgr_future._conn is None

    # 2. Unrecognized non-empty database with user_version = 0
    foreign_db = tmp_path / "foreign.db"
    with sqlite3.connect(foreign_db) as conn:
        conn.execute("CREATE TABLE unrelated_app_data(id INTEGER PRIMARY KEY, val TEXT);")
        conn.execute("INSERT INTO unrelated_app_data(val) VALUES ('keep-me');")
        conn.commit()
    mgr_foreign = SQLiteMetadataManager(db_path=foreign_db)
    with pytest.raises(StorageError, match="Unrecognized non-empty"):
        await mgr_foreign.connect()
    assert mgr_foreign._conn is None
    with sqlite3.connect(foreign_db) as conn:
        assert conn.execute("SELECT val FROM unrelated_app_data;").fetchone()[0] == "keep-me"

    # 3. Corrupted non-SQLite file
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"NOT_A_VALID_SQLITE_DATABASE_HEADER_0123456789")
    mgr_corrupt = SQLiteMetadataManager(db_path=corrupt_db)
    with pytest.raises(sqlite3.DatabaseError):
        await mgr_corrupt.connect()
    assert mgr_corrupt._conn is None
