"""
SEC-01 Security Tests: Path Traversal & Storage Boundary Containment.

Verifies canonical symbol allowlisting, root-directory containment, symlink
escape blocking, and API 422 rejection across storage, ingestion, and API layers.
"""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from acquisition.base import RawProviderResponse, VolumeUnit
from acquisition.registry import ProviderRegistry
from acquisition.service import AcquisitionService
from api.app import create_app
from api.auth import resolve_active_api_token
from core.entities import (
    DataQualityReport,
    DataQualityStatus,
    Market,
    MarketBar,
    Timeframe,
)
from core.exceptions import InvalidRequestError
from core.security import resolve_safe_path, sanitize_path_component, validate_symbol
from storage.composite_engine import CompositeStorageEngine
from storage.parquet_manager import ParquetStorageManager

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
