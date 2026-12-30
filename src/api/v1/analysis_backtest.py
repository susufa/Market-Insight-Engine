"""
src/api/v1/analysis_backtest.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Backtest templates, execution, run replay, and report export routes
extracted from `api.v1.analysis`.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from analysis.backtest import (
    BacktestRunRequest,
    BacktestRunResponse,
    BacktestTemplateSpec,
    get_backtest_templates,
    run_vectorized_backtest,
)
from analysis.report_exporter import (
    ResearchReportExportRequest,
    export_research_report,
)
from api.auth import require_auth
from api.rate_limit import rate_limit_heavy, rate_limit_read, rate_limit_write
from api.v1.market import get_storage
from core.executors import run_in_compute_executor

router = APIRouter()


@router.get(
    "/backtest/templates",
    response_model=list[BacktestTemplateSpec],
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
def list_backtest_templates() -> list[BacktestTemplateSpec]:
    """List built-in vectorized backtest strategy templates & parameter schemas."""
    return get_backtest_templates()


@router.post(
    "/backtest/run",
    response_model=BacktestRunResponse,
    dependencies=[Depends(rate_limit_heavy), Depends(require_auth)],
)
async def run_strategy_backtest(body: BacktestRunRequest) -> BacktestRunResponse:
    """Execute multi-symbol/single-symbol vectorized backtest on local QFQ `DataView`."""
    storage = await get_storage()
    return await run_vectorized_backtest(storage, body)


@router.get(
    "/backtest/runs/{run_id}",
    dependencies=[Depends(rate_limit_read), Depends(require_auth)],
)
async def get_saved_backtest_run(run_id: str) -> dict[str, Any]:
    """Retrieve a frozen reproducible research run record for replay or audit."""
    storage = await get_storage()
    run = await storage.sqlite.get_research_run(run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"Research run '{run_id}' not found.")
    return run


@router.post(
    "/reports/export",
    dependencies=[Depends(rate_limit_write), Depends(require_auth)],
)
async def export_research_report_endpoint(body: ResearchReportExportRequest) -> Response:
    """Export self-contained reproducible Markdown / HTML / PDF / CSV research report."""
    eff_body = body
    if body.run_id:
        storage = await get_storage()
        saved = await storage.sqlite.get_research_run(body.run_id)
        if saved is not None:
            basket_syms = [
                str(b.get("symbol") or "") for b in saved.get("basket", []) if b.get("symbol")
            ]
            first_mp = (
                (saved.get("model_provenance") or [{}])[0]
                if saved.get("model_provenance")
                else {}
            )
            eff_body = body.model_copy(
                update={
                    "title": body.title or str(saved.get("title") or body.run_id),
                    "basket": basket_syms or body.basket,
                    "data_snapshot_sha256": str(
                        saved.get("data_snapshot_sha256") or body.data_snapshot_sha256
                    ),
                    "engine_version": str(saved.get("engine_version") or body.engine_version),
                    "model_provenance": saved.get("model_provenance") or body.model_provenance,
                    "model_id": str(first_mp.get("model_id") or body.model_id),
                    "model_sha256": str(first_mp.get("sha256") or body.model_sha256),
                    "metrics": saved.get("metrics") or body.metrics,
                    "series": saved.get("series") or body.series,
                    "trades": saved.get("trades") or body.trades,
                    "params_used": saved.get("params") or body.params_used,
                }
            )
    generated = await run_in_compute_executor(export_research_report, eff_body)
    headers = {
        "Content-Disposition": f'attachment; filename="{generated.filename}"',
        "X-Report-SHA256": generated.sha256,
        "X-App-Version": generated.version,
        "X-Trades-Total": str(generated.total_trades),
        "X-Trades-Displayed": str(generated.displayed_trades),
    }
    if generated.export_warning:
        headers["X-Report-Warning"] = generated.export_warning
    return Response(
        content=generated.content_bytes,
        media_type=generated.media_type,
        headers=headers,
    )


__all__ = ["router"]
