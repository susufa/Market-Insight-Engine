"""
tests/unit/test_api_watchlist.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Unit tests for Step 5 endpoints:
- GET/POST/DELETE /api/v1/market/watchlist (CRUD, idempotency, traversal/cap validation)
- GET /api/v1/system/overview (storage metrics & provider capability summary)
- OpenAPI schema verification for all Step 5 endpoints
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

import api.v1.market as market_module
from api.app import create_app
from api.auth import reset_ephemeral_tokens_cache
from config.settings import get_settings
from core.entities import AssetType, ListingStatus, Market, Security, Timeframe
from storage.composite_engine import CompositeStorageEngine

_TEST_TOKEN = "step5_watchlist_bearer_token_1234567890"


@pytest.fixture
def isolated_market(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[tuple[TestClient, dict[str, str], CompositeStorageEngine], None, None]:
    """Provide isolated TestClient & initialized CompositeStorageEngine with seeded metadata."""
    data_root = tmp_path / "data"
    cache_root = tmp_path / "cache"
    data_root.mkdir(parents=True, exist_ok=True)
    cache_root.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("MIE_ENV", "development")
    monkeypatch.setenv("MIE_DATA_ROOT", str(data_root))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(cache_root))
    monkeypatch.setenv("MIE_API_TOKEN", _TEST_TOKEN)

    get_settings.cache_clear()
    reset_ephemeral_tokens_cache()

    engine = CompositeStorageEngine(
        data_root=data_root,
        meta_db_path=data_root / "metadata" / "mie_meta.db",
    )

    async def _seed() -> None:
        await engine.initialise()
        try:
            await engine.sqlite.upsert_securities(
                [
                    Security(
                        symbol="600519.SH",
                        name="贵州茅台",
                        market=Market.CN_A,
                        asset_type=AssetType.STOCK,
                        listing_status=ListingStatus.LISTED,
                        listed_date=datetime(2001, 8, 27, tzinfo=UTC),
                        currency="CNY",
                    )
                ]
            )
            await engine.sqlite.update_coverage(
                symbol="600519.SH",
                timeframe=Timeframe.D1,
                start_date=datetime(2024, 1, 1, tzinfo=UTC),
                end_date=datetime(2024, 12, 31, tzinfo=UTC),
                row_count=242,
                file_path=data_root / "parquet" / "600519.SH.parquet",
                file_hash="seedhash123",
            )
        except Exception:
            await engine.close()
            raise

    asyncio.run(_seed())

    orig_engine = market_module._storage_engine
    market_module._storage_engine = engine
    market_module._bars_cache.clear()

    client = TestClient(create_app())
    headers = {"Authorization": f"Bearer {_TEST_TOKEN}"}

    try:
        yield client, headers, engine
    finally:
        asyncio.run(engine.close())
        market_module._storage_engine = orig_engine
        market_module._bars_cache.clear()
        get_settings.cache_clear()
        reset_ephemeral_tokens_cache()


def test_watchlist_crud_and_idempotency(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
) -> None:
    client, headers, _engine = isolated_market

    # 1. Empty initially
    r_list0 = client.get("/api/v1/market/watchlist", headers=headers)
    assert r_list0.status_code == 200
    assert r_list0.json() == {"total": 0, "items": []}

    # 2. Open local mutation without Bearer token succeeds (returns domain status, not 401)
    r_no_auth = client.post("/api/v1/market/watchlist", json={"symbol": "600519.SH"})
    assert r_no_auth.status_code == 200

    # 3. Insert symbol (normalized uppercase) with security metadata join
    r_add = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.sh", "note": "Core holding", "sort_order": 5},
    )
    assert r_add.status_code == 200
    item = r_add.json()
    assert item["symbol"] == "600519.SH"
    assert item["name"] == "贵州茅台"
    assert item["market"] == "CN_A"
    assert item["note"] == "Core holding"
    assert item["sort_order"] == 5

    # 4. Idempotent upsert updates note & sort_order without duplicating rows
    r_upd = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.SH", "note": "Updated thesis", "sort_order": 1},
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["note"] == "Updated thesis"
    assert r_upd.json()["sort_order"] == 1

    r_list1 = client.get("/api/v1/market/watchlist", headers=headers)
    assert r_list1.status_code == 200
    assert r_list1.json()["total"] == 1
    assert len(r_list1.json()["items"]) == 1

    # 5. Delete succeeds, repeat delete returns 404 NOT_FOUND
    r_del = client.delete("/api/v1/market/watchlist/600519.SH", headers=headers)
    assert r_del.status_code == 200
    assert r_del.json() == {"deleted": True, "symbol": "600519.SH"}

    r_del_again = client.delete("/api/v1/market/watchlist/600519.SH", headers=headers)
    assert r_del_again.status_code == 404
    assert r_del_again.json()["code"] == "NOT_FOUND"


@pytest.mark.parametrize(
    "bad_symbol",
    [
        "../etc/passwd",
        "600519%2eSH",
        "600519;DROP",
        "C:\\Windows\\System32",
        "CON",
    ],
)
def test_watchlist_rejects_traversal_and_invalid_symbols(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
    bad_symbol: str,
) -> None:
    client, headers, _engine = isolated_market

    r_post = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": bad_symbol, "note": "bad"},
    )
    assert r_post.status_code == 422
    assert r_post.json()["code"] == "INVALID_REQUEST"


def test_watchlist_delete_invalid_symbol_and_note_length_and_capacity(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, headers, engine = isolated_market

    # Delete invalid symbol in path -> 422
    r_bad_del = client.delete("/api/v1/market/watchlist/600519;DROP", headers=headers)
    assert r_bad_del.status_code == 422
    assert r_bad_del.json()["code"] == "INVALID_REQUEST"

    # Note > 200 chars -> 422 validation error
    r_long_note = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.SH", "note": "x" * 201},
    )
    assert r_long_note.status_code == 422

    # Capacity limit (500) enforcement on new inserts
    async def _full_count(*_args: Any, **_kwargs: Any) -> int:
        return 500

    monkeypatch.setattr(engine.sqlite, "count_watchlist", _full_count)
    r_cap = client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "000001.SZ", "note": "Over cap"},
    )
    assert r_cap.status_code == 422
    assert r_cap.json()["code"] == "INVALID_REQUEST"


def test_system_overview_and_openapi_routes(
    isolated_market: tuple[TestClient, dict[str, str], CompositeStorageEngine],
) -> None:
    client, headers, _engine = isolated_market

    client.post(
        "/api/v1/market/watchlist",
        headers=headers,
        json={"symbol": "600519.SH", "note": "Tracked"},
    )

    r_ov = client.get("/api/v1/system/overview", headers=headers)
    assert r_ov.status_code == 200
    ov = r_ov.json()
    assert ov["cached_securities_count"] == 1
    assert ov["covered_symbols_count"] == 1
    assert str(ov["latest_bar_date"]).startswith("2024-12-31")
    assert ov["watchlist_count"] == 1
    assert set(ov["providers"].keys()) == {"akshare", "baostock", "yahoo", "tushare", "custom"}
    assert "token" not in r_ov.text

    r_spec = client.get("/openapi.json")
    assert r_spec.status_code == 200
    paths = set(r_spec.json()["paths"].keys())
    expected_paths = {
        "/api/v1/system/provider-config",
        "/api/v1/system/overview",
        "/api/v1/acquisition/providers/test",
        "/api/v1/acquisition/tasks/{task_id}/events",
        "/api/v1/market/watchlist",
        "/api/v1/market/watchlist/{symbol}",
    }
    assert expected_paths.issubset(paths)
