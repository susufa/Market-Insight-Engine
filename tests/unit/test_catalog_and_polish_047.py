"""
v0.4.7 Regression & Integration Tests:
- Full-market compressed offline seed catalog (5,500+ securities)
- AKShare stock_info_a_code_name -> BaoStock query_stock_basic failover (no spot_em fallback)
- Placeholder protection on upsert & repair_placeholder_securities()
- MIE_AUTO_SEED_CATALOG=1 cold-start seeding + /api/v1/market/securities?limit=10000
- Open zero-token local API access across formerly Bearer-gated endpoints
- Desktop taskbar icon (AppUserModelID + Win32 WM_SETICON) & subprocess CREATE_NO_WINDOW patch
"""

from __future__ import annotations

import asyncio
import ctypes
import subprocess
import sys
import types
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from acquisition.catalog_seed import (
    clean_security_display_name,
    get_builtin_seed_map,
    is_placeholder_security_name,
    load_builtin_catalog_seed,
)
from acquisition.providers.akshare_provider import AKShareProvider
from acquisition.providers.baostock_provider import BaoStockProvider
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from api.v1 import acquisition as acq_module
from api.v1 import market as market_module
from config.settings import get_settings
from core.entities import AssetType, ListingStatus, Market, Security
from core.exceptions import DataSourceUnavailableError
from desktop.display import (
    APP_USER_MODEL_ID,
    apply_window_icon,
    resolve_desktop_icon_path,
    set_process_app_user_model_id,
)
from desktop.launcher import install_no_console_subprocess_patch
from storage.composite_engine import CompositeStorageEngine


@pytest.fixture()
def isolated_047_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[Path, None, None]:
    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))
    monkeypatch.setenv("MIE_RATE_LIMIT_ENABLED", "false")
    monkeypatch.delenv("MIE_API_TOKEN", raising=False)
    monkeypatch.delenv("MIE_AUTO_SEED_CATALOG", raising=False)

    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()
    market_module._storage_engine = None
    acq_module._task_manager = None

    yield tmp_path

    if market_module._storage_engine is not None:
        asyncio.run(market_module._storage_engine.close())
    market_module._storage_engine = None
    acq_module._task_manager = None
    reset_ephemeral_tokens_cache()
    get_settings.cache_clear()


def test_builtin_offline_catalog_seed_completeness_and_clean_names() -> None:
    items = load_builtin_catalog_seed()
    cn_a_items = [sec for sec in items if sec.market == Market.CN_A]
    assert len(cn_a_items) >= 5500

    seed_map = get_builtin_seed_map()
    assert seed_map["600519.SH"].name == "贵州茅台"
    assert seed_map["000001.SZ"].name == "平安银行"
    assert seed_map["600519.SH"].pinyin_initials
    assert seed_map["600519.SH"].industry

    for sec in items:
        assert not is_placeholder_security_name(sec.symbol, sec.name)

    assert clean_security_display_name("600519.SH  贵州茅台", "600519.SH") == "贵州茅台"
    assert clean_security_display_name("600519 贵州茅台", "600519.SH") == "贵州茅台"
    assert clean_security_display_name("000001.SZ 平安　银行", "000001.SZ") == "平安银行"
    assert is_placeholder_security_name("600519.SH", "600519.SH") is True
    assert is_placeholder_security_name("600519.SH", "600519") is True
    assert is_placeholder_security_name("600519.SH", "贵州茅台") is False


@pytest.mark.asyncio
async def test_catalog_sync_failover_and_placeholder_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "catalog.db",
    )
    await engine.initialise()
    sqlite_mgr = engine.sqlite

    try:
        # 1. Seed a real name, then attempt placeholder overwrite -> must keep real Chinese name
        await sqlite_mgr.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    name="贵州茅台",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
                Security(
                    symbol="000001.SZ",
                    name="000001.SZ",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                ),
            ]
        )
        # Verify SQL ON CONFLICT guard refuses overwriting real name with placeholder
        await sqlite_mgr.upsert_securities(
            [
                Security(
                    symbol="600519.SH",
                    name="600519.SH",
                    market=Market.CN_A,
                    asset_type=AssetType.STOCK,
                    listing_status=ListingStatus.LISTED,
                    currency="CNY",
                )
            ]
        )
        sec_moutai = await sqlite_mgr.get_security("600519.SH")
        assert sec_moutai is not None
        assert sec_moutai.name == "贵州茅台"

        # 000001.SZ placeholder is enriched to 平安银行 automatically from offline seed
        sec_pingan = await sqlite_mgr.get_security("000001.SZ")
        assert sec_pingan is not None
        assert sec_pingan.name == "平安银行"

        # Force damaged placeholder in SQLite and verify repair_placeholder_securities() fixes it
        assert sqlite_mgr._conn is not None
        await sqlite_mgr._conn.execute(
            "UPDATE securities SET name = '600519.SH' WHERE symbol = '600519.SH'"
        )
        await sqlite_mgr._conn.commit()
        repaired = await sqlite_mgr.repair_placeholder_securities()
        assert repaired >= 1
        repaired_row = await sqlite_mgr.get_security("600519.SH")
        assert repaired_row is not None
        assert repaired_row.name == "贵州茅台"

        # 2. Failover: AKShare info fails -> no spot_em call -> BaoStock wins
        spot_em_invoked = False

        def _fail_info_code_name() -> pd.DataFrame:
            raise RuntimeError("em timeout")

        def _heavy_spot_em() -> pd.DataFrame:
            nonlocal spot_em_invoked
            spot_em_invoked = True
            return pd.DataFrame({"代码": ["600036"], "名称": ["招商银行"]})

        monkeypatch.setitem(
            sys.modules,
            "akshare",
            types.SimpleNamespace(
                stock_info_a_code_name=_fail_info_code_name,
                stock_zh_a_spot_em=_heavy_spot_em,
            ),
        )

        registry = ProviderRegistry()
        ak = AKShareProvider()
        bs = BaoStockProvider()
        monkeypatch.setattr(
            bs,
            "fetch_security_list",
            lambda _m: asyncio.sleep(
                0,
                result=[
                    Security(
                        symbol="601318.SH",
                        name="601318.SH  中国平安",
                        market=Market.CN_A,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        currency="CNY",
                    )
                ],
            ),
        )
        registry.register(ak, priority=1)
        registry.register(bs, priority=2)

        with pytest.raises(DataSourceUnavailableError):
            await ak.fetch_security_list(Market.CN_A)
        assert spot_em_invoked is False

        svc = AcquisitionService(storage=engine, registry=registry)
        sync_res = await svc.sync_securities(Market.CN_A)
        assert sync_res["source"] == bs.provider_id
        assert sync_res["synced_count"] == 1
        pingan_ins = await sqlite_mgr.get_security("601318.SH")
        assert pingan_ins is not None
        assert pingan_ins.name == "中国平安"
    finally:
        await engine.close()


def test_auto_seed_catalog_and_open_local_api_endpoints(
    isolated_047_env: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MIE_AUTO_SEED_CATALOG", "1")
    app = create_app()
    with TestClient(app) as client:
        # 1. Warmup seeded all 5,500+ CN_A stocks into sparse cold-start DB
        r_sec = client.get("/api/v1/market/securities", params={"limit": 10000})
        assert r_sec.status_code == 200
        body = r_sec.json()
        assert body["total"] >= 5500
        assert len(body["items"]) >= 5500
        names = {item["symbol"]: item["name"] for item in body["items"]}
        assert names["600519.SH"] == "贵州茅台"
        assert names["000001.SZ"] == "平安银行"

        # 2. Zero-token open local API checks across previously gated endpoints
        r_auth = client.get("/api/v1/system/auth-status")
        assert r_auth.status_code == 200
        assert r_auth.json() == {
            "auth_required": False,
            "read_auth_required": False,
            "authenticated": True,
        }

        r_preflight = client.post(
            "/api/v1/acquisition/preflight", json={"symbols": ["600519.SH"]}
        )
        assert r_preflight.status_code == 200
        assert client.get("/api/v1/system/logs").status_code == 200
        assert client.post("/api/v1/system/storage/compact").status_code == 200
        assert client.get("/api/v1/system/provider-config").status_code == 200
        assert (
            client.put("/api/v1/system/provider-config", json={"akshare": {"enabled": True}})
            .status_code
            == 200
        )
        r_wl_add = client.post("/api/v1/market/watchlist", json={"symbol": "600519.SH"})
        assert r_wl_add.status_code == 200
        r_wl = client.get("/api/v1/market/watchlist")
        assert r_wl.status_code == 200
        assert r_wl.json()["items"][0]["name"] == "贵州茅台"

        # 3. Dynamic desktop ephemeral-port same-origin mutations must pass CSRF Origin check,
        # while cross-site / untrusted external origins remain blocked with 403.
        r_dyn_ok = client.post(
            "/api/v1/prediction/run",
            json={"symbol": "600519.SH", "horizon": 20},
            headers={
                "Host": "127.0.0.1:54321",
                "Origin": "http://127.0.0.1:54321",
                "Sec-Fetch-Site": "same-origin",
            },
        )
        assert r_dyn_ok.status_code != 403

        r_evil = client.post(
            "/api/v1/prediction/run",
            json={"symbol": "600519.SH", "horizon": 20},
            headers={
                "Host": "127.0.0.1:54321",
                "Origin": "https://attacker.example",
                "Sec-Fetch-Site": "cross-site",
            },
        )
        assert r_evil.status_code == 403


def test_desktop_taskbar_icon_and_no_console_subprocess_patch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    repo_root = Path(__file__).resolve().parents[2]
    ico_path = resolve_desktop_icon_path(repo_root)
    assert ico_path is not None
    assert ico_path.name == "mie_icon.ico"
    assert ico_path.is_file()

    # Verify Win32 AppUserModelID + WM_SETICON invocation via mocked windll on any OS
    fake_shell32 = MagicMock()
    fake_shell32.SetCurrentProcessExplicitAppUserModelID.return_value = 0
    fake_user32 = MagicMock()
    fake_user32.GetSystemMetrics.side_effect = [16, 16, 32, 32]
    fake_user32.LoadImageW.side_effect = [101, 202]
    fake_windll = types.SimpleNamespace(shell32=fake_shell32, user32=fake_user32)

    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(ctypes, "windll", fake_windll, raising=False)

    assert set_process_app_user_model_id(APP_USER_MODEL_ID) is True
    fake_shell32.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with(APP_USER_MODEL_ID)

    fake_handle = types.SimpleNamespace(ToInt64=lambda: 998877)
    fake_window = types.SimpleNamespace(native=types.SimpleNamespace(Handle=fake_handle))
    assert apply_window_icon(fake_window, ico_path) is True
    assert fake_user32.LoadImageW.call_count == 2
    assert fake_user32.SendMessageW.call_count == 2

    # Verify subprocess CREATE_NO_WINDOW patch logic
    captured_flags: list[int] = []
    orig_init = subprocess.Popen.__init__

    def _stub_orig_init(self: Any, *args: Any, **kwargs: Any) -> None:
        captured_flags.append(int(kwargs.get("creationflags", 0) or 0))

    monkeypatch.setattr("desktop.launcher._SUBPROCESS_PATCH_INSTALLED", False)
    monkeypatch.setattr(subprocess.Popen, "__init__", _stub_orig_init)
    try:
        assert install_no_console_subprocess_patch() is True
        dummy: Any = object.__new__(subprocess.Popen)
        subprocess.Popen.__init__(dummy, ["python", "--version"])
        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        assert captured_flags[-1] & create_no_window

        create_new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)
        subprocess.Popen.__init__(dummy, ["cmd"], creationflags=create_new_console)
        assert (captured_flags[-1] & create_no_window) == 0
    finally:
        subprocess.Popen.__init__ = orig_init  # type: ignore[method-assign]
