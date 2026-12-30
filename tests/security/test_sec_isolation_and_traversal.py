"""
tests/security/test_sec_isolation_and_traversal.py
Consolidated domain test suite merged from:
  - test_sec01_path_traversal.py
  - test_dns_rebinding_and_provider_failover_099.py
"""

from __future__ import annotations

import ipaddress
import socket
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import httpx
import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from acquisition.base import BaseProvider, RawProviderResponse, VolumeUnit
from acquisition.providers.custom_http_provider import CustomHttpProvider
from acquisition.providers.health import ProviderHealthTracker, get_provider_health_tracker
from acquisition.providers.stooq_provider import StooqProvider, to_stooq_ticker
from acquisition.providers.tushare_provider import TushareProvider
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from api.app import create_app
from api.auth import resolve_active_api_token
from config.settings import Settings
from core.entities import (
    DataQualityReport,
    DataQualityStatus,
    Market,
    MarketBar,
    Timeframe,
)
from core.exceptions import InvalidRequestError
from core.network_proxy import resolve_and_validate_pinned_ips, send_with_pinned_ssrf_guard
from core.provider_config import (
    CustomConfigUpdate,
    ProviderConfigUpdateRequest,
    is_disallowed_ip,
    save_provider_config,
    validate_external_api_url,
)
from core.security import resolve_safe_path, sanitize_path_component, validate_symbol
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import ParquetStorageManager

# ==========================================================================
# Merged from test_sec01_path_traversal.py
# ==========================================================================

TRAVERSAL_PAYLOADS = [
    "../600519.SH",
    "../../etc/passwd",
    "..\\..\\Windows\\win.ini",
    "foo/bar",
    "foo\\bar",
    "%2e%2e%2f600519.SH",
    "%252e%252e",
    "600519.SH\x00.txt",
    "600519..SH",
    ".600519.SH",
    "600519.",
    "C:\\Windows\\System32",
    "D:secret.parquet",
    "\\\\server\\share\\file",
    "..",
    ".",
    "CON",
    "NUL.SH",
    "600519 SH",
    "",
]


@pytest.mark.parametrize("payload", TRAVERSAL_PAYLOADS)
def test_validate_symbol_rejects_traversal_payloads(payload: str) -> None:
    with pytest.raises(InvalidRequestError):
        validate_symbol(payload)


def test_validate_symbol_accepts_canonical_tickers() -> None:
    assert validate_symbol("600519.sh") == "600519.SH"
    assert validate_symbol(" 000001.sz ") == "000001.SZ"
    assert validate_symbol("00700.HK") == "00700.HK"
    assert validate_symbol("NON_EXISTENT_999.SH") == "NON_EXISTENT_999.SH"
    assert validate_symbol("X") == "X"


def test_entity_models_reject_traversal_symbol() -> None:
    with pytest.raises(ValidationError):
        Security_invalid = {  # type: ignore[var-annotated]
            "symbol": "../../evil",
            "name": "Evil",
            "market": Market.CN_A,
            "asset_type": "stock",
        }
        from core.entities import Security

        Security(**Security_invalid)  # type: ignore[arg-type]

    with pytest.raises(ValidationError):
        MarketBar(
            symbol="..\\evil",
            timeframe=Timeframe.D1,
            ts=datetime(2024, 1, 2, tzinfo=UTC),
            open=10.0,
            high=11.0,
            low=9.5,
            close=10.5,
            volume=100.0,
            amount=1050.0,
            source_id="test",
        )


def test_resolve_safe_path_blocks_escapes_and_symlinks(tmp_path: Path) -> None:
    base = tmp_path / "production"
    outside = tmp_path / "outside"
    base.mkdir()
    outside.mkdir()

    safe = resolve_safe_path(base, "CN_A", "1d", "600519.SH.parquet")
    assert safe.is_relative_to(base.resolve())

    for bad in ("../outside/secret.parquet", "..\\outside\\secret", "/etc/passwd", "C:\\temp\\a"):
        with pytest.raises(InvalidRequestError):
            resolve_safe_path(base, bad)

    # Reject symlinks inside storage tree escaping root
    linked_dir = base / "CN_A"
    linked_dir.mkdir()
    with (
        patch.object(Path, "is_symlink", autospec=True, side_effect=lambda p: p == linked_dir),
        pytest.raises(InvalidRequestError, match="Symlink"),
    ):
        resolve_safe_path(base, "CN_A", "1d", "600519.SH.parquet")


@pytest.mark.parametrize("payload", ["../evil", "a/b", "C:a", ".dot", "COM1"])
def test_sanitize_path_component_blocks_unsafe_names(payload: str) -> None:
    with pytest.raises(InvalidRequestError):
        sanitize_path_component(payload)


def test_parquet_manager_blocks_traversal_and_quarantine_escape(tmp_path: Path) -> None:
    mgr = ParquetStorageManager(
        production_dir=tmp_path / "production",
        staging_dir=tmp_path / "staging",
        quarantine_dir=tmp_path / "quarantine",
    )
    start = datetime(2024, 1, 1, tzinfo=UTC)
    end = datetime(2024, 2, 1, tzinfo=UTC)
    for bad in ("../escape", "..\\escape", "%2e%2e", "foo/bar", "600519\x00.SH"):
        with pytest.raises(InvalidRequestError):
            mgr.get_production_path(bad, Timeframe.D1)
        with pytest.raises(InvalidRequestError):
            mgr.read_bars(bad, Timeframe.D1, start, end)

    # Quarantine path even when bypassing MarketBar validator via model_construct
    evil_bar = MarketBar.model_construct(
        symbol="../../escape",
        timeframe=Timeframe.D1,
        ts=datetime(2024, 1, 2, tzinfo=UTC),
        open=10.0,
        high=11.0,
        low=9.0,
        close=10.5,
        volume=100.0,
        amount=1050.0,
        source_id="test",
        fetched_at=datetime(2024, 1, 2, tzinfo=UTC),
    )
    report = DataQualityReport(
        symbol="../../escape",
        timeframe=Timeframe.D1,
        source_id="test",
        status=DataQualityStatus.REJECT,
        total_rows=1,
        valid_rows=0,
    )
    with pytest.raises(InvalidRequestError):
        mgr.route_to_quarantine([evil_bar], report)


@pytest.mark.asyncio
async def test_composite_service_and_adapter_block_traversal(tmp_path: Path) -> None:
    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "meta.db",
    )
    await engine.initialise()
    try:
        with pytest.raises(InvalidRequestError):
            await engine.read_bars(
                "../../secret",
                Timeframe.D1,
                datetime(2024, 1, 1, tzinfo=UTC),
                datetime(2024, 1, 5, tzinfo=UTC),
            )
    finally:
        await engine.close()

    registry = ProviderRegistry(environment="test", allow_mock=True)
    service = AcquisitionService(
        registry=registry, storage=engine, raw_storage_dir=tmp_path / "raw"
    )
    with pytest.raises(InvalidRequestError):
        await service.acquire_bars(
            "../evil",
            Timeframe.D1,
            datetime(2024, 1, 1, tzinfo=UTC),
            datetime(2024, 1, 5, tzinfo=UTC),
            save_to_storage=False,
        )
    now = datetime.now(tz=UTC)
    raw_resp = RawProviderResponse(
        symbol="../../evil",
        timeframe=Timeframe.D1,
        raw_df=pd.DataFrame(),
        raw_payload_text="{}",
        source_id="mock",
        source_interface="mock:bars",
        volume_unit=VolumeUnit.SHARE,
        request_ts=now,
        response_ts=now,
        latency_ms=1.0,
        success=True,
    )
    with pytest.raises(InvalidRequestError):
        await service._archive_raw_response(
            raw_resp=raw_resp,
            bars=[],
            market=Market.CN_A,
            start=datetime(2024, 1, 1, tzinfo=UTC),
            end=datetime(2024, 1, 5, tzinfo=UTC),
        )


def test_api_endpoints_reject_symbol_traversal_with_422() -> None:
    app = create_app()
    client = TestClient(app)
    token, _ = resolve_active_api_token()
    auth_headers = {"Authorization": f"Bearer {token}"}

    bad_payloads = ["../600519.SH", "..\\secret", "%2e%2e%2fetc", "C:\\Windows", "600519..SH"]
    for bad in bad_payloads:
        r_bars = client.get("/api/v1/market/bars", params={"symbol": bad})
        assert r_bars.status_code == 422, f"/market/bars failed to reject {bad}: {r_bars.text}"

        r_quote = client.get("/api/v1/market/quote", params={"symbol": bad})
        assert r_quote.status_code == 422, f"/market/quote failed to reject {bad}"

        r_ind = client.get("/api/v1/analysis/indicators", params={"symbol": bad})
        assert r_ind.status_code == 422, f"/analysis/indicators failed to reject {bad}"

        r_rel = client.get(
            "/api/v1/analysis/relative-performance",
            params={"symbol": "600519.SH", "benchmark_symbol": bad},
        )
        assert r_rel.status_code == 422, f"/analysis/relative-performance failed to reject {bad}"

        r_fc = client.get("/api/v1/prediction/forecast", params={"symbol": bad})
        assert r_fc.status_code == 422, f"/prediction/forecast failed to reject {bad}"

        r_wf = client.get(
            "/api/v1/prediction/walk-forward-report",
            params={"symbol": bad},
            headers=auth_headers,
        )
        assert r_wf.status_code == 422, f"/prediction/walk-forward-report failed to reject {bad}"

        r_train = client.post(
            "/api/v1/prediction/train",
            json={"symbol": bad, "model_name": "lightgbm_quant_model"},
            headers=auth_headers,
        )
        assert r_train.status_code == 422, f"/prediction/train failed to reject {bad}"

        r_acq = client.post(
            "/api/v1/acquisition/tasks",
            json={"symbols": [bad]},
            headers=auth_headers,
        )
        assert r_acq.status_code == 422, f"/acquisition/tasks failed to reject {bad}"


# ==========================================================================
# Merged from test_dns_rebinding_and_provider_failover_099.py
# ==========================================================================

@pytest.mark.parametrize(
    "bad_ip",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.5",
        "192.168.1.1",
        "169.254.169.254",
        "100.64.0.10",  # CGNAT
        "::1",
        "fe80::1",
        "::ffff:127.0.0.1",  # IPv4-mapped loopback
        "::ffff:169.254.169.254",  # IPv4-mapped metadata
    ],
)
def test_is_disallowed_ip_blocks_private_cgnat_and_v4_mapped(bad_ip: str) -> None:
    assert is_disallowed_ip(ipaddress.ip_address(bad_ip)) is True


def test_is_disallowed_ip_allows_public() -> None:
    assert is_disallowed_ip(ipaddress.ip_address("93.184.216.34")) is False


def test_dns_rebinding_rejected_before_connect(monkeypatch: pytest.MonkeyPatch) -> None:
    def _evil_getaddrinfo(_host: str, _port: int, type: int = 0) -> list[tuple[object, ...]]:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443)),
        ]

    monkeypatch.setattr("core.network_proxy.socket.getaddrinfo", _evil_getaddrinfo)
    with pytest.raises(InvalidRequestError):
        resolve_and_validate_pinned_ips("https://rebind.example.com/api")


@pytest.mark.asyncio
async def test_pinned_ssrf_guard_pins_ip_preserves_host_sni_and_blocks_redirect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen_requests: list[httpx.Request] = []

    def _dns(host: str, _port: int, type: int = 0) -> list[tuple[object, ...]]:
        if host == "good.example.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        if host == "internal.local":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        raise OSError("unknown host")

    monkeypatch.setattr("core.network_proxy.socket.getaddrinfo", _dns)

    def _handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        if request.url.path == "/redirect":
            return httpx.Response(
                302,
                headers={"Location": "https://internal.local/secret"},
            )
        return httpx.Response(200, json={"ok": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(_handler)) as client:
        resp = await send_with_pinned_ssrf_guard(
            "GET",
            "https://good.example.com/bars",
            client=client,
        )
        assert resp.status_code == 200
        req0 = seen_requests[0]
        assert req0.url.host == "93.184.216.34"
        assert req0.headers["Host"] == "good.example.com"
        assert req0.extensions.get("sni_hostname") == "good.example.com"

        with pytest.raises(InvalidRequestError):
            await send_with_pinned_ssrf_guard(
                "GET",
                "https://good.example.com/redirect",
                client=client,
            )


@pytest.mark.asyncio
async def test_tushare_custom_http_and_stooq_offline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "core.network_proxy.resolve_and_validate_pinned_ips",
        lambda url: (url, 443, ["93.184.216.34"], "api.tushare.pro"),
    )

    def _ts_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "code": 0,
                "msg": "",
                "data": {
                    "fields": ["trade_date", "open", "high", "low", "close", "vol", "amount"],
                    "items": [["20261216", 1500.0, 1520.0, 1490.0, 1510.0, 12000.0, 18000.0]],
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_ts_handler)) as ts_client:
        ts = TushareProvider(token="ts_secret_123456", client=ts_client)
        resp = await ts.fetch_raw_bars(
            "600519.SH",
            Timeframe.D1,
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2026, 12, 17, tzinfo=UTC),
        )
        assert resp.success is True
        assert resp.volume_unit == VolumeUnit.LOT
        assert len(resp.raw_df) == 1

    monkeypatch.setattr(
        "core.network_proxy.resolve_and_validate_pinned_ips",
        lambda url: (url, 443, ["93.184.216.34"], "example.com"),
    )

    def _custom_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "rows": [
                        {
                            "t": "2026-12-16",
                            "o": 100.0,
                            "h": 105.0,
                            "l": 99.0,
                            "c": 103.5,
                            "v": 50000,
                        }
                    ]
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_custom_handler)) as cu_client:
        cu = CustomHttpProvider(
            url_template="https://example.com/bars?s={symbol}&from={start_date}&to={end_date}",
            response_format="json",
            data_path="data.rows",
            field_map={
                "date": "t",
                "open": "o",
                "high": "h",
                "low": "l",
                "close": "c",
                "volume": "v",
            },
            custom_headers={"X-API-Key": "super-secret-header"},
            client=cu_client,
        )
        cu_resp = await cu.fetch_raw_bars(
            "AAPL.US",
            Timeframe.D1,
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2026, 12, 17, tzinfo=UTC),
        )
        assert cu_resp.success is True
        assert float(cu_resp.raw_df["close"].iloc[0]) == 103.5

    assert to_stooq_ticker("TWII.TW") == "^twii"
    assert to_stooq_ticker("N225.JP") == "^nkx"
    assert to_stooq_ticker("KS11.KR") == "^kospi"

    def _stooq_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            text=(
                "Date,Open,High,Low,Close,Volume\n"
                "2026-12-16,23000,23150,22900,23100,123456\n"
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(_stooq_handler)) as sq_client:
        sq = StooqProvider(client=sq_client)
        sq_resp = await sq.fetch_raw_bars(
            "TWII.TW",
            Timeframe.D1,
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2026, 12, 17, tzinfo=UTC),
        )
        assert sq_resp.success is True
        assert len(sq_resp.raw_df) == 1


@pytest.mark.asyncio
async def test_circuit_breaker_and_tw_failover_to_stooq(tmp_path: Path) -> None:
    import pandas as pd  # noqa: PLC0415

    tracker = get_provider_health_tracker()
    tracker.reset_all()
    local_tracker = ProviderHealthTracker(failure_threshold=2, cooldown_seconds=60.0)
    local_tracker.record_failure("yahoo", "429")
    local_tracker.record_failure("yahoo", "429")
    skip, rem = local_tracker.should_skip("yahoo")
    assert skip is True
    assert rem > 0
    local_tracker.reset_circuit("yahoo")
    skip2, _ = local_tracker.should_skip("yahoo")
    assert skip2 is False

    class _FailYahoo(BaseProvider):
        @property
        def provider_id(self) -> str:
            return "yahoo"

        @property
        def supported_markets(self) -> list[Market]:
            return [Market.TW, Market.INDEX]

        @property
        def supported_timeframes(self) -> list[Timeframe]:
            return [Timeframe.D1]

        async def check_health(self) -> bool:
            return False

        async def fetch_raw_bars(
            self,
            symbol: str,
            timeframe: Timeframe,
            start: datetime,
            end: datetime,
        ) -> RawProviderResponse:
            raise RuntimeError("Yahoo 429 rate limited")

        async def fetch_adjustment_events(self, symbol: str) -> list[object]:  # type: ignore[override]
            return []

        async def fetch_security_list(self, market: Market) -> list[object]:  # type: ignore[override]
            return []

    class _OkStooq(BaseProvider):
        @property
        def provider_id(self) -> str:
            return "stooq"

        @property
        def supported_markets(self) -> list[Market]:
            return [Market.TW, Market.INDEX]

        @property
        def supported_timeframes(self) -> list[Timeframe]:
            return [Timeframe.D1]

        async def check_health(self) -> bool:
            return True

        async def fetch_raw_bars(
            self,
            symbol: str,
            timeframe: Timeframe,
            start: datetime,
            end: datetime,
        ) -> RawProviderResponse:
            df = pd.DataFrame(
                [
                    {
                        "date": pd.Timestamp("2026-12-16"),
                        "open": 950.0,
                        "high": 960.0,
                        "low": 945.0,
                        "close": 955.0,
                        "volume": 20000.0,
                        "amount": 0.0,
                    }
                ]
            )
            now = datetime.now(UTC)
            return RawProviderResponse(
                success=True,
                symbol=symbol,
                timeframe=timeframe,
                raw_df=df,
                raw_payload_text="csv",
                source_id="stooq",
                source_interface="stooq.csv",
                volume_unit=VolumeUnit.SHARE,
                request_ts=now,
                response_ts=now,
                latency_ms=1.0,
            )

        async def fetch_adjustment_events(self, symbol: str) -> list[object]:  # type: ignore[override]
            return []

        async def fetch_security_list(self, market: Market) -> list[object]:  # type: ignore[override]
            return []

    storage = CompositeStorageEngine(data_root=tmp_path / "data")
    await storage.initialise()
    try:
        reg = ProviderRegistry(environment="test", allow_mock=False)
        reg.register(_FailYahoo())
        reg.register(_OkStooq())
        svc = AcquisitionService(registry=reg, storage=storage)
        bars, _spec, _arch = await svc.acquire_bars(
            "2330.TW",
            Timeframe.D1,
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2026, 12, 17, tzinfo=UTC),
        )
        assert len(bars) == 1
        assert bars[0].source_id == "stooq"
        snap_y = tracker.get_provider_snapshot("yahoo")
        snap_s = tracker.get_provider_snapshot("stooq")
        assert snap_y["failure_count"] >= 1
        assert snap_s["success_count"] >= 1
    finally:
        tracker.reset_all()
        await storage.close()


def test_custom_headers_masked_and_routing_api(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings = Settings(env="test", data_root=tmp_path / "data", cache_root=tmp_path / "cache")
    monkeypatch.setattr("core.provider_config.get_settings", lambda: settings)
    monkeypatch.setattr("api.v1.system.get_settings", lambda: settings)
    monkeypatch.setattr("api.auth.get_settings", lambda: settings)
    monkeypatch.setattr(
        "core.provider_config.validate_external_api_url",
        lambda url: url,
    )
    saved = save_provider_config(
        ProviderConfigUpdateRequest(
            custom=CustomConfigUpdate(
                enabled=True,
                url_template="https://example.com/bars?s={symbol}",
                response_format="csv",
                custom_headers={"X-Secret-Token": "my-ultra-secret-value"},
            )
        ),
        settings,
    )
    assert "X-Secret-Token" in saved.custom.custom_header_keys
    assert "my-ultra-secret-value" not in saved.model_dump_json()

    app = create_app()
    with TestClient(app) as client:
        h_resp = client.get("/api/v1/system/providers/health")
        assert h_resp.status_code == 200
        assert "market_routing" in h_resp.json()

        r_resp = client.put(
            "/api/v1/system/providers/routing",
            json={"market_routing": {"TW": ["stooq", "yahoo", "baostock"]}},
        )
        assert r_resp.status_code == 200
        # baostock strictly stripped from TW routing
        assert r_resp.json()["market_routing"]["TW"] == ["stooq", "yahoo"]

        rst = client.post("/api/v1/system/providers/yahoo/reset-circuit")
        assert rst.status_code == 200
        assert rst.json()["circuit_state"] == "closed"

    # Keep validate_external_api_url referenced directly
    assert callable(validate_external_api_url)


@pytest.mark.asyncio
async def test_pinned_ssrf_guard_preserves_hostname_over_proxy_while_blocking_rebinding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proxied transports must keep validated hostname (avoiding httpcore IP-mismatch TLS error)
    while still rejecting private/rebinding DNS records."""
    import httpcore  # noqa: PLC0415

    seen_requests: list[httpx.Request] = []

    def _dns(host: str, _port: int, type: int = 0) -> list[tuple[object, ...]]:
        if host == "stooq.com":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("159.69.202.225", 443))]
        if host == "rebind.bad":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]
        raise OSError("unknown host")

    monkeypatch.setattr("core.network_proxy.socket.getaddrinfo", _dns)

    class _FakeProxyTransport(httpx.AsyncBaseTransport):
        def __init__(self) -> None:
            self._pool = object.__new__(httpcore.AsyncHTTPProxy)

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            seen_requests.append(request)
            return httpx.Response(200, text="ok")

    async with httpx.AsyncClient(transport=_FakeProxyTransport()) as client:
        resp = await send_with_pinned_ssrf_guard(
            "GET",
            "https://stooq.com/q/d/l/?s=^spx&i=d",
            client=client,
        )
        assert resp.status_code == 200
        assert len(seen_requests) == 1
        assert seen_requests[0].url.host == "stooq.com"
        assert seen_requests[0].headers["host"] == "stooq.com"
        assert seen_requests[0].extensions.get("sni_hostname") == "stooq.com"

        with pytest.raises(InvalidRequestError):
            await send_with_pinned_ssrf_guard(
                "GET",
                "https://rebind.bad/secret",
                client=client,
            )


@pytest.mark.asyncio
async def test_us_index_skips_akshare_and_empty_window_skips_smart_incremental(
    tmp_path: Path,
) -> None:
    """US benchmark indices skip AKShare, clean 0-bar trailing updates do not trip Yahoo's
    circuit breaker or fail smart_incremental when local coverage already exists."""
    from datetime import timedelta  # noqa: PLC0415

    import pandas as pd  # noqa: PLC0415

    from acquisition.task_manager import AcquisitionTaskManager  # noqa: PLC0415
    from core.entities import DataOrigin, MarketBar  # noqa: PLC0415

    tracker = get_provider_health_tracker()
    tracker.reset_circuit("yahoo")
    tracker.reset_circuit("stooq")

    class _StubProvider(BaseProvider):
        def __init__(
            self,
            pid: str,
            *,
            markets: list[Market],
            empty_window: bool = False,
            hard_fail: bool = False,
            calls: list[str] | None = None,
        ) -> None:
            self._pid = pid
            self._markets = markets
            self._empty_window = empty_window
            self._hard_fail = hard_fail
            self.calls = calls if calls is not None else []

        @property
        def provider_id(self) -> str:
            return self._pid

        @property
        def supported_markets(self) -> list[Market]:
            return self._markets

        @property
        def supported_timeframes(self) -> list[Timeframe]:
            return [Timeframe.D1]

        async def fetch_raw_bars(
            self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime
        ) -> RawProviderResponse:
            self.calls.append(f"{self._pid}:{symbol}")
            if self._hard_fail:
                raise RuntimeError(f"{self._pid} boom")
            now = datetime.now(UTC)
            return RawProviderResponse(
                symbol=symbol,
                timeframe=timeframe,
                raw_df=pd.DataFrame(),
                raw_payload_text="",
                source_id=self._pid,
                source_interface=f"{self._pid}:test",
                volume_unit=VolumeUnit.SHARE,
                request_ts=now,
                response_ts=now,
                latency_ms=5.0,
                success=False,
                error_message="0 bars in trailing window" if self._empty_window else "boom",
                metadata={"empty_window": self._empty_window},
            )

        async def fetch_security_list(self, market: Market) -> list[object]:  # type: ignore[override]
            return []

        async def check_health(self) -> bool:
            return True

    engine = CompositeStorageEngine(
        data_root=tmp_path / "data",
        meta_db_path=tmp_path / "data" / "meta.db",
    )
    await engine.initialise()
    try:
        today = datetime.now(UTC).date()
        cov_day = today - timedelta(days=2)
        await engine.write_bars(
            [
                MarketBar(
                    symbol="SPX.US",
                    timeframe=Timeframe.D1,
                    ts=datetime.combine(cov_day, datetime.min.time(), tzinfo=UTC),
                    open=7300.0,
                    high=7360.0,
                    low=7290.0,
                    close=7349.0,
                    volume=1000000.0,
                    amount=7349000000.0,
                    source_id="seed",
                    data_origin=DataOrigin.SYNTHETIC_TEST,
                )
            ],
            deferred=False,
        )

        calls: list[str] = []
        reg = ProviderRegistry(environment="development", allow_mock=True)
        yahoo = _StubProvider(
            "yahoo", markets=[Market.US, Market.INDEX], empty_window=True, calls=calls
        )
        akshare = _StubProvider(
            "akshare", markets=[Market.US, Market.INDEX], hard_fail=True, calls=calls
        )
        stooq = _StubProvider(
            "stooq", markets=[Market.US, Market.INDEX], hard_fail=True, calls=calls
        )
        reg.register(yahoo)
        reg.register(akshare)
        reg.register(stooq)
        tracker.reset_circuit("yahoo")
        tracker.reset_circuit("stooq")

        svc = AcquisitionService(registry=reg, storage=engine)
        mgr = AcquisitionTaskManager(service=svc, storage=engine, concurrency=1)

        start_30d = datetime.combine(today - timedelta(days=30), datetime.min.time(), tzinfo=UTC)
        end_today = datetime.combine(today, datetime.min.time(), tzinfo=UTC)

        # Case 1: covered SPX.US + smart_incremental + clean empty_window -> SKIPPED / SUCCESS
        t1 = await mgr.create_task(
            symbols=["SPX.US"],
            timeframe=Timeframe.D1,
            start_date=start_30d,
            end_date=end_today,
            params={"date_mode": "smart_incremental", "scope": "symbols"},
        )
        res1 = await mgr.execute_task_synchronous(t1)
        assert res1["status"] == "SUCCESS"
        assert res1["skipped_count"] == 1
        assert res1["failed_count"] == 0
        assert "akshare:SPX.US" not in calls
        assert tracker.get_provider_snapshot("yahoo")["consecutive_failures"] == 0

        # Case 2: uncovered NDX.US + clean empty_window -> MUST still FAIL
        t2 = await mgr.create_task(
            symbols=["NDX.US"],
            timeframe=Timeframe.D1,
            start_date=start_30d,
            end_date=end_today,
            params={"date_mode": "smart_incremental", "scope": "symbols"},
        )
        res2 = await mgr.execute_task_synchronous(t2)
        assert res2["status"] == "FAILED"
        assert res2["failed_count"] == 1

        # Case 3: covered SPX.US + force_refresh=True + clean empty_window -> MUST still FAIL
        t3 = await mgr.create_task(
            symbols=["SPX.US"],
            timeframe=Timeframe.D1,
            start_date=start_30d,
            end_date=end_today,
            params={"date_mode": "smart_incremental", "scope": "symbols", "force_refresh": True},
        )
        res3 = await mgr.execute_task_synchronous(t3)
        assert res3["status"] == "FAILED"
        assert res3["failed_count"] == 1
    finally:
        await engine.close()
