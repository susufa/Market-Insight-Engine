from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from acquisition.catalog_seed import load_global_catalog_seed
from acquisition.global_catalog import (
    parse_nasdaq_trader_listed,
    parse_sec_edgar_tickers,
    parse_twse_tpex_stocks,
)
from api.app import create_app
from core.entities import Market


def test_expanded_global_catalog_seed_includes_ant_tw_jp_kr() -> None:
    seed = load_global_catalog_seed()
    by_sym = {s.symbol: s for s in seed}
    assert len(seed) >= 160

    required = [
        "ANT.US",
        "SPY.US",
        "QQQ.US",
        "PLTR.US",
        "2330.TW",
        "6488.TWO",
        "TWII.TW",
        "7203.T",
        "N225.JP",
        "TOPX.JP",
        "005930.KS",
        "247540.KQ",
        "KS11.KR",
        "KQ11.KR",
    ]
    for sym in required:
        assert sym in by_sym, f"Missing seed entry {sym}"

    assert by_sym["ANT.US"].region == "US"
    assert by_sym["ANT.US"].currency == "USD"
    assert by_sym["2330.TW"].region == "TW"
    assert by_sym["2330.TW"].currency == "TWD"
    assert by_sym["6488.TWO"].exchange == "TPEX"
    assert by_sym["7203.T"].region == "JP"
    assert by_sym["7203.T"].currency == "JPY"
    assert by_sym["005930.KS"].region == "KR"
    assert by_sym["005930.KS"].currency == "KRW"


def test_nasdaq_sec_and_twse_parsers() -> None:
    nasdaq_hdr = (
        "Symbol|Security Name|Market Category|Test Issue|"
        "Financial Status|Round Lot Size|ETF|NextShares"
    )
    nasdaq_txt = "\n".join(
        [
            nasdaq_hdr,
            "ANT|Anthropic PBC - Common Stock|Q|N|N|100|N|N",
            "QQQ|Invesco QQQ Trust|Q|N|N|100|Y|N",
            "ZWZZT|NASDAQ Test Issue|Q|Y|N|100|N|N",
            "File Creation Time: 1204202618:00|||||||",
        ]
    )
    other_hdr = (
        "ACT Symbol|Security Name|Exchange|CQS Symbol|"
        "ETF|Round Lot Size|Test Issue|NASDAQ Symbol"
    )
    other_txt = "\n".join(
        [
            other_hdr,
            "SPY|SPDR S&P 500 ETF Trust|P|SPY|Y|100|N|SPY",
            "BAC$A|Bank of America Pref|N|BACpA|N|100|N|BAC$A",
        ]
    )
    parsed_us = parse_nasdaq_trader_listed(nasdaq_txt, other_txt)
    us_map = {s.symbol: s for s in parsed_us}
    assert "ANT.US" in us_map
    assert "QQQ.US" in us_map
    assert "SPY.US" in us_map
    assert us_map["QQQ.US"].asset_type.value == "etf"
    assert "ZWZZT.US" not in us_map
    assert "BAC$A.US" not in us_map

    sec_payload = {
        "0": {"cik_str": 1067983, "ticker": "BRK-B", "title": "BERKSHIRE HATHAWAY INC"},
        "1": {"cik_str": 1999999, "ticker": "ANT", "title": "Anthropic PBC"},
    }
    parsed_sec = parse_sec_edgar_tickers(sec_payload)
    assert {s.symbol for s in parsed_sec} == {"BRK.B.US", "ANT.US"}

    parsed_tw = parse_twse_tpex_stocks(
        twse_rows=[{"公司代號": "2330", "公司名稱": "台灣積體電路製造", "產業別": "半導體業"}],
        tpex_rows=[{"公司代號": "6488", "公司名稱": "環球晶圓", "產業別": "半導體業"}],
    )
    tw_map = {s.symbol: s for s in parsed_tw}
    assert tw_map["2330.TW"].market == Market.TW
    assert tw_map["2330.TW"].exchange == "TWSE"
    assert tw_map["6488.TWO"].exchange == "TPEX"
    assert tw_map["6488.TWO"].currency == "TWD"


def test_sync_catalog_resolve_and_register_api_flow(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))

    import acquisition.global_catalog as global_catalog
    import acquisition.providers.yahoo_provider as yp

    async def _fake_sync(
        region: str, storage: Any, *, proxy_url: str | None = None, timeout_seconds: float = 20.0
    ) -> dict[str, Any]:
        _ = (proxy_url, timeout_seconds)
        secs = parse_sec_edgar_tickers(
            {"0": {"cik_str": 1, "ticker": "SYNCTEST", "title": "Sync Test Inc"}}
        )
        written = await storage.sqlite.upsert_securities(secs)
        return {
            "region": region,
            "synced_count": written,
            "total_in_region": written,
            "source": "mock_nasdaq",
            "synced_at": "2026-12-04T10:00:00+00:00",
        }

    async def _fake_yahoo_search(self, query: str, max_results: int = 12) -> list[dict[str, Any]]:
        _ = (self, query, max_results)
        return [
            {
                "symbol": "RKLB.US",
                "name": "Rocket Lab USA",
                "en_name": "Rocket Lab USA Inc.",
                "region": "US",
                "exchange": "NASDAQ",
                "currency": "USD",
                "market": "US",
                "asset_type": "stock",
                "quote_type": "EQUITY",
            }
        ]

    monkeypatch.setattr(global_catalog, "sync_region_exchange_catalog", _fake_sync)
    monkeypatch.setattr(yp.YahooFinanceProvider, "search_securities", _fake_yahoo_search)

    app = create_app()
    with TestClient(app) as client:
        # 1. Sync full US catalog
        sync_resp = client.post("/api/v1/market/securities/sync-catalog", json={"region": "US"})
        assert sync_resp.status_code == 200
        assert sync_resp.json()["source"] == "mock_nasdaq"
        assert sync_resp.json()["synced_count"] == 1

        # 2. Online resolve finds SYNCTEST (in_local_catalog=True) and RKLB (in_local_catalog=False)
        res_resp = client.get("/api/v1/market/securities/resolve?q=SYNCTEST")
        assert res_resp.status_code == 200
        items = {it["symbol"]: it for it in res_resp.json()["items"]}
        assert items["RKLB.US"]["in_local_catalog"] is False
        assert items["SYNCTEST.US"]["in_local_catalog"] is True

        # 3. Register RKLB.US cleanly and confirm idempotency on second POST
        reg1 = client.post(
            "/api/v1/market/securities/register",
            json={"symbol": "RKLB.US", "name": "Rocket Lab USA", "currency": "USD"},
        )
        assert reg1.status_code == 200
        assert reg1.json()["created"] is True
        assert reg1.json()["already_existed"] is False
        assert reg1.json()["security"]["region"] == "US"

        reg2 = client.post(
            "/api/v1/market/securities/register",
            json={"symbol": "RKLB.US", "name": "Rocket Lab USA"},
        )
        assert reg2.status_code == 200
        assert reg2.json()["created"] is False
        assert reg2.json()["already_existed"] is True
