"""
tests/unit/test_portable_046.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit and integration tests for Market Insight Engine `0.4.6`:
- Dual-layer live hot-reloading (`GET /ui/custom-theme.css` + external `web/dist` resolution)
- First-run preflight checks (`data/`/`logs/` perms, disk limits, WebView2 check, boot log)
- Thin launcher stub (`APP_ROOT` resolution, `runtime/python-embed` priority, `MIE_APP_ROOT`)
- `0.5.x` ML contracts (`data/models/`, SQLite Schema V4 `model_registry`, `/api/v1/ml/status`)
- Portable build `--dry-run`, exact SVG->ICO conversion, and bundle purity validation
"""

from __future__ import annotations

import shutil
import struct
import sys
from collections import namedtuple
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config import get_settings
from core.version import APP_VERSION
from desktop.display import MonitorMetrics
from desktop.launcher_stub import (
    build_launch_env,
    resolve_python_runtime,
    resolve_stub_app_root,
    validate_external_tree,
)
from desktop.preflight import (
    PreflightCheckError,
    check_directory_writable,
    check_disk_space,
    run_preflight,
)
from scripts.build_portable_release import (
    REPO_ROOT,
    convert_svg_to_ico,
    resolve_favicon_svg_text,
    run_build,
    validate_portable_purity,
)
from storage.sqlite_meta import LATEST_SCHEMA_VERSION, SQLiteMetadataManager

_DiskUsage = namedtuple("_DiskUsage", ("total", "used", "free"))


def _isolate_app_env(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    app_root: Path | None = None,
) -> Path:
    root = app_root or (tmp_path / "app_root")
    data_root = root / "data"
    cache_root = root / ".cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_APP_ROOT", str(root))
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.delenv("MIE_WEB_DIST_DIR", raising=False)
    monkeypatch.delenv("MIE_CUSTOM_THEME_PATH", raising=False)
    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()
    market_module._storage_engine = None
    return root


def test_custom_theme_hot_reload_and_missing_fallback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`GET /ui/custom-theme.css` serves live edits with `no-cache` and empty CSS when missing."""
    root = _isolate_app_env(monkeypatch, tmp_path)
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "web" / "dist").mkdir(parents=True, exist_ok=True)
    (root / "web" / "dist" / "index.html").write_text(
        "<!doctype html><html><head></head><body>ok</body></html>",
        encoding="utf-8",
    )

    css_file = root / "config" / "custom_theme.css"
    app = create_app()
    with TestClient(app) as client:
        # Missing file must gracefully return 200 empty CSS without breaking UI
        missing_resp = client.get("/ui/custom-theme.css")
        assert missing_resp.status_code == 200
        assert missing_resp.headers["content-type"].startswith("text/css")
        assert missing_resp.headers["cache-control"] == "no-cache"
        assert missing_resp.text == ""

        # Edit CSS on disk -> reflected immediately without restarting or rebuilding exe
        css_file.write_text(':root { --accent: #FF6B00; }\n', encoding="utf-8")
        live_resp = client.get("/ui/custom-theme.css")
        assert live_resp.status_code == 200
        assert "--accent: #FF6B00" in live_resp.text

        css_file.write_text(':root { --accent: #38BDF8; }\n', encoding="utf-8")
        updated_resp = client.get("/ui/custom-theme.css")
        assert updated_resp.status_code == 200
        assert "--accent: #38BDF8" in updated_resp.text

        # External hot-swapped web/dist/ is also mounted directly from APP_ROOT
        ui_resp = client.get("/ui/")
        assert ui_resp.status_code == 200
        assert "<body>ok</body>" in ui_resp.text


def test_preflight_disk_space_thresholds_and_permissions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify writable check, disk space warning (<500MB), and hard block (<50MB)."""
    target_dir = tmp_path / "writable_check"
    check_directory_writable(target_dir)
    assert target_dir.is_dir()

    # Healthy disk (> 2 GB)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**11, used=10**10, free=3 * 1024**3)
    )
    free_mb, warn = check_disk_space(tmp_path)
    assert free_mb >= 3000.0
    assert warn is None

    # Low disk warning (< 500 MB, >= 50 MB)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**10, used=9**9, free=300 * 1024**2)
    )
    free_mb, warn = check_disk_space(tmp_path)
    assert 299.0 <= free_mb <= 301.0
    assert warn is not None and "500" in warn

    # Critical disk block (< 50 MB)
    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**10, used=10**10, free=20 * 1024**2)
    )
    with pytest.raises(PreflightCheckError, match="50 MB"):
        check_disk_space(tmp_path)


def test_preflight_webview2_detection_and_boot_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Missing WebView2 blocks cleanly with Chinese guidance; present WebView2 logs boot metrics."""
    app_root = tmp_path / "portable_preflight"
    app_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setattr(
        shutil, "disk_usage", lambda _p: _DiskUsage(total=10**11, used=10**10, free=5 * 1024**3)
    )
    monkeypatch.setattr(
        "desktop.preflight.detect_primary_monitor_metrics",
        lambda: MonitorMetrics(1920, 1080, 0, 0, 1920, 1040, 1.0),
    )

    # Missing WebView2 -> raises PreflightCheckError & records logs/launcher_boot.log
    monkeypatch.setattr("desktop.preflight.check_webview2_runtime", lambda: None)
    with pytest.raises(PreflightCheckError, match="WebView2"):
        run_preflight(app_root=app_root, require_webview2=True, notify_gui=False)
    boot_log = app_root / "logs" / "launcher_boot.log"
    assert boot_log.is_file()
    assert "WebView2" in boot_log.read_text(encoding="utf-8")

    # Present WebView2 -> succeeds cleanly
    monkeypatch.setattr("desktop.preflight.check_webview2_runtime", lambda: "130.0.2849.80")
    report = run_preflight(app_root=app_root, require_webview2=True, notify_gui=False)
    assert report.webview2_version == "130.0.2849.80"
    assert report.monitor.screen_width == 1920
    assert "Preflight OK" in boot_log.read_text(encoding="utf-8")


def test_launcher_stub_app_root_and_runtime_priority(tmp_path: Path) -> None:
    """Stub launcher resolves root, prioritizes python-embed, and injects MIE_APP_ROOT."""
    fake_exe = tmp_path / "portable" / "MIE_Launcher.exe"
    fake_exe.parent.mkdir(parents=True, exist_ok=True)
    fake_exe.write_bytes(b"stub")

    resolved_frozen = resolve_stub_app_root(fake_exe, frozen=True)
    assert resolved_frozen == fake_exe.parent.resolve()

    resolved_src = resolve_stub_app_root(frozen=False)
    assert (resolved_src / "desktop" / "launcher_stub.py").is_file()

    # External tree validation
    missing_before = validate_external_tree(tmp_path / "empty_portable")
    assert missing_before == ["src/", "desktop/", "web/dist/"]

    app_root = fake_exe.parent
    for rel in ("src", "desktop", "web/dist"):
        (app_root / rel).mkdir(parents=True, exist_ok=True)
    assert validate_external_tree(app_root) == []

    # Runtime resolution priority: embed > .cache/.venv
    venv_pyw = app_root / ".cache" / ".venv" / "Scripts" / "pythonw.exe"
    venv_pyw.parent.mkdir(parents=True, exist_ok=True)
    venv_pyw.write_bytes(b"venv")
    assert resolve_python_runtime(app_root, prefer_console=False) == venv_pyw

    embed_pyw = app_root / "runtime" / "python-embed" / "pythonw.exe"
    embed_pyw.parent.mkdir(parents=True, exist_ok=True)
    embed_pyw.write_bytes(b"embed")
    assert resolve_python_runtime(app_root, prefer_console=False) == embed_pyw

    embed_py = app_root / "runtime" / "python-embed" / "python.exe"
    embed_py.write_bytes(b"embed-con")
    assert resolve_python_runtime(app_root, prefer_console=True) == embed_py

    env = build_launch_env(app_root, base_env={"PATH": "C:\\Windows"})
    assert env["MIE_APP_ROOT"] == str(app_root)
    assert env["PYTHONPATH"].startswith(f"{app_root}{';' if sys.platform == 'win32' else ':'}")


@pytest.mark.asyncio
async def test_reserved_05x_models_dir_schema_v4_and_ml_status(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `data/models/`, SQLite Schema V4 `model_registry` CRUD, and `/api/v1/ml/status`."""
    root = _isolate_app_env(monkeypatch, tmp_path)
    settings = get_settings()
    settings.ensure_data_dirs()
    assert settings.models_dir == root / "data" / "models"
    assert settings.models_dir.is_dir()

    mgr = SQLiteMetadataManager(db_path=settings.meta_db)
    await mgr.connect()
    try:
        assert await mgr.get_schema_version() == LATEST_SCHEMA_VERSION
        assert LATEST_SCHEMA_VERSION == 10

        rec = await mgr.upsert_model_registry(
            model_id="mdl_600519_lgbm_h5",
            symbol="600519.SH",
            model_name="lightgbm_quant",
            model_version="0.5.0-alpha",
            horizon=5,
            timeframe="1d",
            artifact_path=str(settings.models_dir / "mdl_600519_lgbm_h5.pkl"),
            metrics_json={"rmse": 0.014, "ic": 0.12},
            status="ready",
        )
        assert rec["model_id"] == "mdl_600519_lgbm_h5"
        assert await mgr.count_model_registry() == 1

        listed = await mgr.list_model_registry(symbol="600519.SH", model_name="lightgbm_quant")
        assert len(listed) == 1
        assert listed[0]["metrics_json"] == {"rmse": 0.014, "ic": 0.12}
    finally:
        await mgr.close()

    # Verify HTTP /api/v1/ml/status returns expected contract & count
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/v1/ml/status")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["status"] == "active"
        assert payload["version"] == APP_VERSION
        assert payload["models_dir"] == str(settings.models_dir)
        assert payload["registered_models"] == 1


def test_build_portable_release_dry_run_icon_and_purity(tmp_path: Path) -> None:
    """Validate verbatim SVG->ICO conversion, `--dry-run` plan, and portable purity validator."""
    svg_text, _src = resolve_favicon_svg_text(REPO_ROOT)
    assert "#C8F135" in svg_text and "#000000" in svg_text

    ico_out = tmp_path / "test_icon.ico"
    convert_svg_to_ico(svg_text, ico_out)
    assert ico_out.is_file() and ico_out.stat().st_size > 1000
    # ICONDIR header: reserved=0, type=1 (ICO), image_count >= 5
    _reserved, ico_type, frame_count = struct.unpack("<HHH", ico_out.read_bytes()[:6])
    assert ico_type == 1
    assert frame_count >= 5

    # Run dry_run build check (verifies dist/index.html & source layout cleanly)
    if (REPO_ROOT / "web" / "dist" / "index.html").is_file():
        plan = run_build(dry_run=True, output_dir=tmp_path / "dist_rel", repo_root=REPO_ROOT)
        assert plan.version == APP_VERSION
        assert ".venv" in plan.excluded_patterns
        assert "__pycache__" in plan.excluded_patterns

    # Purity validator rejects forbidden entries (parquet / weights / cache) & passes clean tree
    clean_stage = tmp_path / "stage"
    for rel in ("src/core", "desktop", "config", "web/dist", "data/models/custom", "logs"):
        (clean_stage / rel).mkdir(parents=True, exist_ok=True)
    (clean_stage / "src" / "core" / "version.py").write_text("x = 1", encoding="utf-8")
    (clean_stage / "data" / "models" / "custom" / "example_momentum_plugin.py.template").write_text(
        "# template\n", encoding="utf-8"
    )
    assert validate_portable_purity(clean_stage) == []

    (clean_stage / "data" / "models" / "leak.pkl").write_bytes(b"bad")
    assert any("data/models" in v.replace("\\", "/") for v in validate_portable_purity(clean_stage))
    (clean_stage / "data" / "models" / "leak.pkl").unlink()

    (clean_stage / "src" / "__pycache__").mkdir(parents=True, exist_ok=True)
    (clean_stage / "src" / "__pycache__" / "mod.pyc").write_bytes(b"0")
    violations = validate_portable_purity(clean_stage)
    assert violations and any("__pycache__" in v for v in violations)
