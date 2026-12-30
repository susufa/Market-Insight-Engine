"""
tests/unit/test_step3_release_readiness.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Step 3 release-readiness verification tests covering Tasks 3.1 - 3.10:
- 3.1: README case consistency on filesystem and pyproject.toml
- 3.2: Unified version strings across Python, API, package metadata, frontend & READMEs
- 3.3 / 3.4: Unified MIT license & presence of root LICENSE
- 3.5: Valid local relative Markdown links
- 3.6: Complete Settings <-> .env.example <-> README documentation alignment
- 3.7: Canonical src-layout import unification (zero `src.*` imports, unique singletons)
- 3.8 / 3.9: Runtime dependency completeness and clean packaging config
- 3.10: FastAPI lifespan shutdown cleanup & logging handle release
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import re
import sys
import tomllib
from pathlib import Path

from fastapi.testclient import TestClient

import api.v1.acquisition as acquisition_api
import api.v1.market as market_api
import api.v1.prediction as prediction_api
import config
from config import get_settings as pkg_get_settings
from config.logging_config import _MANAGED_HANDLERS, configure_logging, shutdown_logging
from config.settings import Settings
from config.settings import get_settings as mod_get_settings
from core.version import APP_VERSION, PEP440_VERSION, SEMVER_VERSION, STEP_VERSION

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent


def test_step3_1_readme_exact_uppercase_case_and_pyproject_ref() -> None:
    root_entries = os.listdir(PROJECT_ROOT)
    assert "README.md" in root_entries
    assert "README_CN.md" in root_entries
    assert "readme.md" not in root_entries
    assert "readme_CN.md" not in root_entries

    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["readme"] == "README.md"


def test_step3_2_unified_version_across_ecosystem() -> None:
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_json = json.loads((PROJECT_ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    lock_json = json.loads((PROJECT_ROOT / "web" / "package-lock.json").read_text(encoding="utf-8"))

    assert APP_VERSION == "0.12.7"
    assert STEP_VERSION == "0.12.7"
    assert PEP440_VERSION == "0.12.7"
    assert SEMVER_VERSION == "0.12.7"

    assert pyproject["project"]["version"] == PEP440_VERSION
    assert pkg_json["version"] == SEMVER_VERSION
    assert lock_json["version"] == SEMVER_VERSION
    assert lock_json["packages"][""]["version"] == SEMVER_VERSION

    compose_text = (PROJECT_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert f"market-insight-engine:{APP_VERSION}" in compose_text

    for md_name in ("README.md", "README_CN.md"):
        text = (PROJECT_ROOT / md_name).read_text(encoding="utf-8")
        assert APP_VERSION in text
        assert STEP_VERSION in text
        assert PEP440_VERSION in text
        assert SEMVER_VERSION in text

    from api.app import create_app

    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/v1/system/health")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["version"] == APP_VERSION
        assert payload["step"] == STEP_VERSION


def test_step3_3_and_3_4_unified_mit_license() -> None:
    license_file = PROJECT_ROOT / "LICENSE"
    assert license_file.is_file()
    license_text = license_file.read_text(encoding="utf-8")
    assert "MIT License" in license_text
    assert "Permission is hereby granted, free of charge" in license_text

    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pkg_json = json.loads((PROJECT_ROOT / "web" / "package.json").read_text(encoding="utf-8"))
    lock_json = json.loads((PROJECT_ROOT / "web" / "package-lock.json").read_text(encoding="utf-8"))

    assert pyproject["project"]["license"] == "MIT"
    assert pkg_json["license"] == "MIT"
    assert lock_json["packages"][""]["license"] == "MIT"

    for md_name in ("README.md", "README_CN.md"):
        text = (PROJECT_ROOT / md_name).read_text(encoding="utf-8")
        assert "MIT" in text
        assert "Proprietary" not in text


def test_step3_5_markdown_relative_links_resolve_cleanly() -> None:
    link_re = re.compile(r"\[[^\]]+\]\(([^)]+)\)")
    for md_name in ("README.md", "README_CN.md"):
        md_path = PROJECT_ROOT / md_name
        text = md_path.read_text(encoding="utf-8")
        for target in link_re.findall(text):
            if target.startswith(("http://", "https://", "#", "mailto:")):
                continue
            target_path = (md_path.parent / target).resolve()
            assert target_path.exists(), f"Broken link '{target}' in {md_name}"
            # Verify exact filename casing on disk
            assert target_path.name in os.listdir(target_path.parent), (
                f"Case mismatch for link '{target}' in {md_name}"
            )


def test_step3_6_env_example_and_readmes_match_settings() -> None:
    expected_env_vars = {f"MIE_{name.upper()}" for name in Settings.model_fields}
    env_example = (PROJECT_ROOT / ".env.example").read_text(encoding="utf-8")

    defined_vars: dict[str, str] = {}
    for line in env_example.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        k, v = stripped.split("=", 1)
        defined_vars[k.strip()] = v.strip()

    assert set(defined_vars.keys()) == expected_env_vars

    defaults = Settings.model_construct()
    assert defined_vars["MIE_ENV"] == defaults.env
    assert defined_vars["MIE_RATE_LIMIT_READ_MAX"] == str(defaults.rate_limit_read_max)
    assert defined_vars["MIE_RATE_LIMIT_HEAVY_MAX"] == str(defaults.rate_limit_heavy_max)
    assert defined_vars["MIE_RATE_LIMIT_WRITE_MAX"] == str(defaults.rate_limit_write_max)

    for forbidden in ("AKSHARE_PROXY", "DATASOURCE_TUSHARE_TOKEN", "C:\\", "E:\\"):
        assert forbidden not in env_example

    for md_name in ("README.md", "README_CN.md"):
        md_text = (PROJECT_ROOT / md_name).read_text(encoding="utf-8")
        for env_key in expected_env_vars:
            assert env_key in md_text, f"{env_key} missing from {md_name}"


def test_step3_7_canonical_imports_and_singleton_identity() -> None:
    # 1. AST verify zero `from src.` / `import src.` imports across repo code
    for base in ("src", "tests", "config", "scripts"):
        for py_file in (PROJECT_ROOT / base).rglob("*.py"):
            tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        assert alias.name != "src" and not alias.name.startswith("src."), (
                            f"Non-canonical import '{alias.name}' in {py_file}"
                        )
                elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                    assert node.module != "src" and not node.module.startswith("src."), (
                        f"Non-canonical from-import '{node.module}' in {py_file}"
                    )

    # 2. sys.modules must never hold duplicate `src.*` module entries
    dup_mods = [m for m in sys.modules if m == "src" or m.startswith("src.")]
    assert not dup_mods, f"Duplicate src.* modules loaded: {dup_mods}"

    # 3. Singletons and enum identity match across modules
    assert pkg_get_settings is mod_get_settings
    assert config.get_settings is pkg_get_settings
    assert pkg_get_settings() is mod_get_settings()
    assert acquisition_api.get_storage is market_api.get_storage
    from acquisition.task_manager import Timeframe as AcqTimeframe
    from core.entities import Timeframe as CoreTimeframe

    assert AcqTimeframe is CoreTimeframe


def test_step3_8_and_3_9_packaging_dependencies_and_clean_tree() -> None:
    pyproject = tomllib.loads((PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = " ".join(pyproject["project"]["dependencies"]).lower()
    for required_pkg in ("fastapi", "uvicorn", "pydantic", "numpy", "pandas", "polars", "duckdb"):
        assert required_pkg in deps
    assert "pytest" not in deps

    manifest_text = (PROJECT_ROOT / "MANIFEST.in").read_text(encoding="utf-8")
    gitignore_text = (PROJECT_ROOT / ".gitignore").read_text(encoding="utf-8")
    assert "prune src/*.egg-info" in manifest_text
    assert "prune build" in manifest_text
    assert "src/*.egg-info/" in gitignore_text
    assert not (PROJECT_ROOT / "build").exists()


def test_step3_10_server_lifespan_shutdown_cleanup(tmp_path: Path, monkeypatch) -> None:
    from api.app import create_app
    from api.auth import resolve_active_api_token

    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_ENV", "development")
    mod_get_settings.cache_clear()

    token, _ = resolve_active_api_token(mod_get_settings())
    headers = {"Authorization": f"Bearer {token}"}

    # Exercise two complete startup -> route execution -> shutdown cycles
    for _ in range(2):
        app = create_app()
        with TestClient(app) as client:
            r1 = client.get("/api/v1/system/health")
            assert r1.status_code == 200
            r2 = client.get("/api/v1/acquisition/tasks", headers=headers)
            assert r2.status_code == 200
            _ = prediction_api.get_execution_manager()
            market_api._bars_cache[("600519.SH", "1d", "none", "", "", 10)] = {"ok": True}

        assert acquisition_api._task_manager is None
        assert prediction_api._execution_manager is None
        assert market_api._storage_engine is None
        assert len(market_api._bars_cache) == 0
        assert len(_MANAGED_HANDLERS) == 0

    # Verify logging handles also close idempotently on explicit configure -> shutdown
    configure_logging(level="INFO", log_dir=tmp_path / "logs")
    assert len(_MANAGED_HANDLERS) == 2
    shutdown_logging()
    shutdown_logging()
    assert len(_MANAGED_HANDLERS) == 0

    # Verify active AcquisitionTaskManager background task is cancelled cleanly on shutdown
    async def _exercise_active_task_shutdown() -> None:
        from acquisition.registry import ProviderRegistry
        from acquisition.service import AcquisitionService
        from acquisition.task_manager import AcquisitionTaskManager
        from storage.composite_engine import CompositeStorageEngine

        storage = CompositeStorageEngine(
            data_root=tmp_path / "bg_data", meta_db_path=tmp_path / "bg_meta.db"
        )
        await storage.initialise()
        reg = ProviderRegistry(environment="development", allow_mock=False)
        mgr = AcquisitionTaskManager(service=AcquisitionService(reg, storage), storage=storage)
        started = asyncio.Event()

        async def _slow_job() -> None:
            started.set()
            await asyncio.sleep(30.0)

        bg_task = asyncio.create_task(_slow_job())
        mgr._running_tasks["acq_dummy_1"] = bg_task
        await started.wait()
        await mgr.shutdown(timeout_seconds=1.0)
        assert bg_task.cancelled() or bg_task.done()
        assert len(mgr._running_tasks) == 0
        await storage.close()
        await storage.close()  # Idempotent close check

    asyncio.run(_exercise_active_task_shutdown())
    mod_get_settings.cache_clear()
