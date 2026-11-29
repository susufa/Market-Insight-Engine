"""
SEC-04 Security Tests: Mock & Synthetic Data Strict Production/Unknown Isolation.

Verifies fail-closed mock isolation across:
- Settings environment canonicalization (`prod`, `PRODUCTION`, `staging`, `` -> fail-closed).
- ProviderRegistry direct initialization, registration, and provider lookup.
- Acquisition API `provider_preference="mock"`.
- Acquisition CLI `--mock` and `--provider mock`.
- Prediction API (`allow_synthetic=True` on `/forecast`, `/walk-forward-report`, `/train`).
- Market & Prediction storage read guards rejecting `DataOrigin.SYNTHETIC_TEST`.
- Analysis endpoints never fabricating fake `close=100.0` sector or dummy breadth data.
"""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
from acquisition.providers.mock_provider import MockProvider
from acquisition.registry import ProviderRegistrationError, ProviderRegistry
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import Settings, canonicalize_env_name, get_settings
from core.entities import AdjustType, DataOrigin, Market, MarketBar, Security, Timeframe
from storage.composite_engine import CompositeStorageEngine


@pytest.fixture(autouse=True)
def _clean_sec04_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[None, None, None]:
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_API_TOKEN", "sec04-isolation-token-123456")
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    monkeypatch.delenv("MIE_ALLOW_MOCK_DATA", raising=False)
    monkeypatch.setenv("MIE_ENV", "development")
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    yield
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


@pytest.mark.parametrize(
    ("raw_env", "expected"),
    [
        ("production", "production"),
        ("PRODUCTION", "production"),
        ("prod", "production"),
        (" PROD ", "production"),
        ("dev", "development"),
        ("development", "development"),
        ("test", "test"),
        ("testing", "test"),
        ("", "unknown"),
        ("staging", "unknown"),
        ("unknown", "unknown"),
        (None, "unknown"),
    ],
)
def test_environment_canonicalization_and_settings_fail_closed(
    raw_env: object, expected: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert canonicalize_env_name(raw_env) == expected
    if isinstance(raw_env, str):
        monkeypatch.setenv("MIE_ENV", raw_env)
        monkeypatch.setenv("MIE_ALLOW_MOCK_DATA", "true")
        s = Settings()
        assert s.env == expected
        if expected in ("production", "unknown"):
            assert s.allow_mock_data is False
            assert s.mock_data_allowed is False
        else:
            assert s.mock_data_allowed is True


@pytest.mark.parametrize(
    "env_variant", ["production", "prod", "PRODUCTION", "staging", "", "unknown"]
)
def test_provider_registry_rejects_mock_in_prod_and_unknown(env_variant: str) -> None:
    reg = ProviderRegistry(environment=env_variant, allow_mock=True)
    assert reg.allow_mock is False
    with pytest.raises(ProviderRegistrationError):
        reg.register(MockProvider())
    with pytest.raises(ProviderRegistrationError):
        reg.get_provider("mock")


@pytest.mark.parametrize("env_variant", ["production", "prod", "staging", "unknown"])
def test_prediction_and_acquisition_block_mock_synthetic_in_prod_unknown(
    env_variant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_ENV", env_variant)
    monkeypatch.setenv("MIE_ALLOW_MOCK_DATA", "true")
    get_settings.cache_clear()

    app = create_app()
    client = TestClient(app)
    headers = {"Authorization": "Bearer sec04-isolation-token-123456"}

    r_fc = client.get(
        "/api/v1/prediction/forecast",
        params={"symbol": "600519.SH", "allow_synthetic": "true"},
        headers=headers,
    )
    assert r_fc.status_code == 403

    r_wf = client.get(
        "/api/v1/prediction/walk-forward-report",
        params={"symbol": "600519.SH", "allow_synthetic": "true"},
        headers=headers,
    )
    assert r_wf.status_code == 403

    r_tr = client.post(
        "/api/v1/prediction/train",
        json={"symbol": "600519.SH", "allow_synthetic": True},
        headers=headers,
    )
    assert r_tr.status_code == 403

    r_acq = client.post(
        "/api/v1/acquisition/tasks",
        json={"symbols": ["600519.SH"], "provider_preference": "mock"},
        headers=headers,
    )
    assert r_acq.status_code == 403


def test_cli_blocks_mock_flag_in_production_and_unknown(tmp_path: Path) -> None:
    proj_root = Path(__file__).resolve().parent.parent.parent
    exe = sys.executable

    for env_val in ("production", "prod", "staging"):
        env = os.environ.copy()
        env["PYTHONPATH"] = f"{proj_root / 'src'}{os.pathsep}{proj_root}"
        env["MIE_ENV"] = env_val
        env["MIE_ALLOW_MOCK_DATA"] = "true"
        env["MIE_DATA_ROOT"] = str(tmp_path / f"cli_{env_val}")
        res = subprocess.run(
            [exe, "-m", "acquisition.cli", "health", "--mock"],
            capture_output=True,
            text=True,
            cwd=str(proj_root),
            env=env,
        )
        assert res.returncode != 0
        assert "prohibited" in (res.stderr + res.stdout).lower()


def test_empty_storage_analysis_never_fabricates_fake_quotes(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "empty_data",
        meta_db_path=tmp_path / "empty_meta.db",
    )
    import asyncio

    asyncio.run(engine.initialise())
    orig = market_module._storage_engine
    market_module._storage_engine = engine
    try:
        app = create_app()
        client = TestClient(app)
        headers = {"Authorization": "Bearer sec04-isolation-token-123456"}

        r_sectors = client.get("/api/v1/analysis/sectors", headers=headers)
        assert r_sectors.status_code == 200
        assert r_sectors.json()["total_sectors"] == 0
        assert r_sectors.json()["sectors"] == []

        r_breadth = client.get("/api/v1/analysis/breadth", headers=headers)
        assert r_breadth.status_code == 200
        assert r_breadth.json()["total_universe_count"] == 0
    finally:
        market_module._storage_engine = orig
        asyncio.run(engine.close())


def test_production_blocks_contaminated_synthetic_bars_on_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "contam_data",
        meta_db_path=tmp_path / "contam_meta.db",
    )
    import asyncio

    asyncio.run(engine.initialise())
    orig = market_module._storage_engine
    market_module._storage_engine = engine
    market_module._bars_cache.clear()
    try:
        asyncio.run(
            engine.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="茅台",
                        market=Market.CN_A,
                        asset_type="stock",
                    )
                ]
            )
        )
        bar = MarketBar(
            symbol="600519.SH",
            timeframe=Timeframe.D1,
            adj_type=AdjustType.NONE,
            ts=datetime(2024, 1, 2, tzinfo=UTC),
            open=100.0,
            high=105.0,
            low=99.0,
            close=102.0,
            volume=1000.0,
            amount=102000.0,
            source_id="mock_synth",
            data_origin=DataOrigin.SYNTHETIC_TEST,
        )
        asyncio.run(engine.write_bars([bar]))

        monkeypatch.setenv("MIE_ENV", "production")
        get_settings.cache_clear()
        app = create_app()
        client = TestClient(app)
        headers = {"Authorization": "Bearer sec04-isolation-token-123456"}

        assert (
            client.get(
                "/api/v1/market/bars?symbol=600519.SH", headers=headers
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/market/quote?symbol=600519.SH", headers=headers
            ).status_code
            == 403
        )
    finally:
        market_module._storage_engine = orig
        market_module._bars_cache.clear()
        asyncio.run(engine.close())
