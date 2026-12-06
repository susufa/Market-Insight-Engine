from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api.app import create_app
from core.fx_service import (
    STATIC_FALLBACK_RATES_PER_USD,
    SUPPORTED_FX_CURRENCIES,
    FxRateService,
    FxRatesSnapshot,
    compute_rates_to_cny,
    convert_currency,
)


def test_fx_bidirectional_conversion_and_cny_ratios() -> None:
    rates = {
        "USD": 1.0,
        "CNY": 7.20,
        "HKD": 7.80,
        "TWD": 32.0,
        "JPY": 150.0,
        "KRW": 1440.0,
    }
    assert convert_currency(100.0, "USD", "CNY", rates) == pytest.approx(720.0)
    assert convert_currency(3200.0, "TWD", "CNY", rates) == pytest.approx(720.0)
    assert convert_currency(15000.0, "JPY", "USD", rates) == pytest.approx(100.0)
    assert convert_currency(144000.0, "KRW", "CNY", rates) == pytest.approx(720.0)
    assert convert_currency(100.0, "HKD", "HKD", rates) == 100.0

    to_cny = compute_rates_to_cny(rates)
    assert set(to_cny.keys()) == set(SUPPORTED_FX_CURRENCIES)
    assert to_cny["CNY"] == 1.0
    assert to_cny["USD"] == pytest.approx(7.20)
    assert to_cny["TWD"] == pytest.approx(7.20 / 32.0)

    with pytest.raises(ValueError):
        convert_currency(10.0, "EUR", "CNY", rates)


@pytest.mark.asyncio
async def test_fx_four_tier_failover_chain(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cache_file = tmp_path / "fx_cache.json"
    svc = FxRateService(cache_path=cache_file, ttl_seconds=3600.0)

    # 1. Yahoo primary succeeds -> persists to disk
    async def _yahoo_ok(_proxy: str | None) -> dict[str, float]:
        return {
            "USD": 1.0,
            "CNY": 7.24,
            "HKD": 7.79,
            "TWD": 32.4,
            "JPY": 151.2,
            "KRW": 1398.0,
        }

    monkeypatch.setattr(svc, "_fetch_from_yahoo", _yahoo_ok)
    snap1 = await svc.get_rates(force_refresh=True)
    assert snap1.source == "yahoo"
    assert snap1.is_fallback is False
    assert snap1.rates_per_usd["TWD"] == pytest.approx(32.4)
    assert cache_file.is_file()

    # Subsequent non-refresh call uses in-memory cache (no upstream call)
    async def _fail_live(_proxy: str | None) -> None:
        return None

    monkeypatch.setattr(svc, "_fetch_from_yahoo", _fail_live)
    monkeypatch.setattr(svc, "_fetch_from_open_er_api", _fail_live)
    snap_mem = await svc.get_rates(force_refresh=False)
    assert snap_mem.rates_per_usd["CNY"] == pytest.approx(7.24)

    # 2. Force refresh when Yahoo fails -> open_er_api secondary succeeds
    async def _er_ok(_proxy: str | None) -> dict[str, float]:
        return {
            "USD": 1.0,
            "CNY": 7.28,
            "HKD": 7.77,
            "TWD": 32.6,
            "JPY": 149.5,
            "KRW": 1405.0,
        }

    monkeypatch.setattr(svc, "_fetch_from_open_er_api", _er_ok)
    snap2 = await svc.get_rates(force_refresh=True)
    assert snap2.source == "open_er_api"
    assert snap2.is_fallback is False
    assert snap2.rates_per_usd["JPY"] == pytest.approx(149.5)

    # 3. Both upstream sources fail + expired disk cache -> uses stale local_cache
    old_payload = json.loads(cache_file.read_text(encoding="utf-8"))
    old_payload["as_of"] = (datetime.now(UTC) - timedelta(days=3)).isoformat()
    cache_file.write_text(json.dumps(old_payload), encoding="utf-8")

    monkeypatch.setattr(svc, "_fetch_from_open_er_api", _fail_live)
    snap3 = await svc.get_rates(force_refresh=True)
    assert snap3.source == "local_cache"
    assert snap3.is_fallback is True
    assert snap3.rates_per_usd["KRW"] == pytest.approx(1405.0)

    # 4. No disk cache + all network offline -> static_fallback
    cache_file.unlink()
    svc2 = FxRateService(cache_path=cache_file, ttl_seconds=3600.0)
    monkeypatch.setattr(svc2, "_fetch_from_yahoo", _fail_live)
    monkeypatch.setattr(svc2, "_fetch_from_open_er_api", _fail_live)
    snap4 = await svc2.get_rates(force_refresh=True)
    assert snap4.source == "static_fallback"
    assert snap4.is_fallback is True
    assert snap4.rates_per_usd["CNY"] == STATIC_FALLBACK_RATES_PER_USD["CNY"]


def test_fx_rates_api_endpoint(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("MIE_ENV", "test")
    monkeypatch.setenv("MIE_DATA_ROOT", str(tmp_path / "data"))
    monkeypatch.setenv("MIE_CACHE_ROOT", str(tmp_path / "cache"))

    stub_snap = FxRatesSnapshot(
        base="USD",
        rates_per_usd=dict(STATIC_FALLBACK_RATES_PER_USD),
        rates_to_cny=compute_rates_to_cny(STATIC_FALLBACK_RATES_PER_USD),
        as_of="2026-12-04T10:00:00+00:00",
        source="open_er_api",
        is_fallback=False,
    )

    class _StubSvc:
        async def get_rates(
            self, *, force_refresh: bool = False, proxy_url: str | None = None
        ) -> FxRatesSnapshot:
            _ = (force_refresh, proxy_url)
            return stub_snap

    import api.v1.market as market_api

    monkeypatch.setattr(market_api, "get_fx_service", lambda: _StubSvc())
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/api/v1/market/fx/rates?refresh=true")
    assert resp.status_code == 200
    body = resp.json()
    assert body["base"] == "USD"
    assert body["source"] == "open_er_api"
    assert body["is_fallback"] is False
    for cur in SUPPORTED_FX_CURRENCIES:
        assert cur in body["rates_per_usd"]
        assert cur in body["rates_to_cny"]
