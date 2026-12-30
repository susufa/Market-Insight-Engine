"""DQ report persistence, quarantine routing, and quality-gate helpers for AcquisitionService."""

from __future__ import annotations

import hashlib
import logging
import time
import uuid
from datetime import datetime
from typing import Any

from acquisition.base import RawProviderResponse
from acquisition.raw_archive_queue import get_raw_archive_queue
from core.entities import (
    DataQualityReport,
    DataQualityStatus,
    Market,
    MarketBar,
    QualityViolation,
    RawResponseArchive,
    Timeframe,
)
from core.exceptions import DataQualityError
from core.market_profile import check_index_price_plausibility, is_index_symbol
from core.metrics import get_metrics_registry
from core.security import resolve_safe_path, sanitize_path_component, validate_symbol

logger = logging.getLogger("AcquisitionService")


class AcquisitionDQMixin:
    """Data-quality persistence and gating mixin for `AcquisitionService`."""

    storage: Any
    quality_validator: Any
    raw_storage_dir: Any

    async def _persist_dq_outcome(
        self,
        *,
        symbol: str,
        market: Market,
        timeframe: Timeframe,
        raw_resp: RawProviderResponse,
        report: DataQualityReport,
        bars: list[MarketBar] | None = None,
    ) -> str | None:
        """Persist DQ report in SQLite and route rejected payloads into quarantine."""
        quarantine_id: str | None = None
        parquet_path_str: str | None = None
        report_path_str: str | None = None
        pq_mgr = getattr(self.storage, "parquet", None)
        sqlite_mgr = getattr(self.storage, "sqlite", None)

        if report.status == DataQualityStatus.REJECT:
            quarantine_id = f"quar_{uuid.uuid4().hex[:12]}"
            if pq_mgr is not None:
                try:
                    if bars:
                        pq_path = pq_mgr.route_to_quarantine(bars, report)
                        parquet_path_str = str(pq_path)
                        report_path_str = str(pq_path.with_suffix(".json"))
                    elif hasattr(pq_mgr, "route_raw_to_quarantine"):
                        pq_path_opt, rep_path = pq_mgr.route_raw_to_quarantine(
                            symbol=symbol,
                            raw_df=raw_resp.raw_df,
                            report=report,
                            quarantine_id=quarantine_id,
                        )
                        parquet_path_str = str(pq_path_opt) if pq_path_opt is not None else None
                        report_path_str = str(rep_path)
                except Exception as q_err:
                    logger.warning("Failed writing quarantine file for %s: %s", symbol, q_err)

        serialized_violations = [
            v.model_dump(mode="json") if hasattr(v, "model_dump") else dict(v)
            for v in report.violations
        ]
        if sqlite_mgr is not None and hasattr(sqlite_mgr, "insert_quality_report"):
            try:
                await sqlite_mgr.insert_quality_report(
                    report_id=report.id.hex,
                    symbol=symbol,
                    timeframe=timeframe.value,
                    status=report.status.value,
                    total_bars_checked=int(report.total_rows),
                    violations=serialized_violations,
                    source_id=raw_resp.source_id,
                    quarantine_id=quarantine_id,
                )
            except Exception as sql_err:
                get_metrics_registry().inc_counter("dq.quality_report_write_failures", 1)
                logger.warning(
                    "SQLite quality_report write failed for %s: %s",
                    symbol,
                    sql_err,
                    exc_info=True,
                )

        if (
            quarantine_id is not None
            and sqlite_mgr is not None
            and hasattr(sqlite_mgr, "insert_quarantine_record")
        ):
            reason_summary = "; ".join(
                f"{v.rule}: {v.description}" for v in report.violations[:3]
            ) or report.notes or "Data quality gate rejected batch."
            row_count = len(bars) if bars else (
                len(raw_resp.raw_df) if raw_resp.raw_df is not None else 0
            )
            try:
                await sqlite_mgr.insert_quarantine_record(
                    quarantine_id=quarantine_id,
                    report_id=report.id.hex,
                    symbol=symbol,
                    market=market.value,
                    timeframe=timeframe.value,
                    provider_id=raw_resp.source_id,
                    status="QUARANTINED",
                    row_count=row_count,
                    reason_summary=reason_summary,
                    violations=serialized_violations,
                    parquet_path=parquet_path_str,
                    report_path=report_path_str,
                )
            except Exception as sql_err:
                get_metrics_registry().inc_counter("dq.quarantine_write_failures", 1)
                logger.warning(
                    "SQLite quarantine write failed for %s: %s",
                    symbol,
                    sql_err,
                    exc_info=True,
                )

        return quarantine_id

    async def _run_quality_gate(
        self,
        *,
        symbol: str,
        market: Market,
        timeframe: Timeframe,
        raw_resp: RawProviderResponse,
        bars: list[MarketBar],
    ) -> DataQualityReport:
        """Run QualityValidator against normalized bars and quarantine REJECT outcomes."""
        report: DataQualityReport = self.quality_validator.validate(bars, timeframe)
        if report.status == DataQualityStatus.PASS and is_index_symbol(symbol) and bars:
            sample_closes = [float(b.close) for b in bars[-5:]]
            if not check_index_price_plausibility(symbol, sample_closes):
                report = DataQualityReport(
                    symbol=symbol,
                    timeframe=timeframe,
                    source_id=raw_resp.source_id,
                    total_rows=len(bars),
                    status=DataQualityStatus.REJECT,
                    violations=[
                        QualityViolation(
                            rule="RULE_INDEX_PLAUSIBILITY",
                            severity=DataQualityStatus.REJECT,
                            description=(
                                f"Index close price implausible "
                                f"({[round(v, 2) for v in sample_closes[-3:]]}); "
                                "possible equity/index routing collision."
                            ),
                            affected_rows=len(bars),
                        )
                    ],
                )

        await self._persist_dq_outcome(
            symbol=symbol,
            market=market,
            timeframe=timeframe,
            raw_resp=raw_resp,
            report=report,
            bars=bars,
        )
        if report.status == DataQualityStatus.REJECT:
            reasons = (
                "; ".join(v.description for v in report.violations[:2])
                or "Quality gate REJECT"
            )
            raise DataQualityError(symbol, reasons)
        return report


    async def _archive_raw_response(
        self,
        raw_resp: RawProviderResponse,
        bars: list[MarketBar],
        market: Market,
        start: datetime,
        end: datetime,
    ) -> RawResponseArchive:
        """Compress raw response, compute dual SHA-256 hashes, and persist audit record."""
        payload_text = raw_resp.raw_payload_text or ""
        raw_hash = hashlib.sha256(payload_text.encode("utf-8")).hexdigest()
        norm_hash = (
            hashlib.sha256("|".join(b.checksum for b in bars).encode("utf-8")).hexdigest()
            if bars
            else "empty"
        )

        raw_payload_path_str = ""
        safe_symbol = validate_symbol(raw_resp.symbol)
        if payload_text and self.raw_storage_dir:
            safe_source = sanitize_path_component(raw_resp.source_id, field_name="source_id")
            safe_iface = sanitize_path_component(
                raw_resp.source_interface.replace(":", "_")
                .replace("/", "_")
                .replace("(", "_")
                .replace(")", ""),
                field_name="source_interface",
            )
            day_str = sanitize_path_component(
                raw_resp.request_ts.strftime("%Y%m%d"), field_name="day_str"
            )
            target_dir = resolve_safe_path(self.raw_storage_dir, safe_source, day_str)
            ts_ms = int(time.time() * 1000)
            gz_file = resolve_safe_path(target_dir, f"{safe_symbol}_{safe_iface}_{ts_ms}.json.gz")
            try:
                enqueued = get_raw_archive_queue().enqueue(gz_file, payload_text)
                if enqueued:
                    raw_payload_path_str = str(gz_file)
                else:
                    logger.warning(
                        "Raw archive queue rejected payload for %s (queue full or stopped).",
                        raw_resp.symbol,
                    )
            except Exception as gz_err:
                logger.warning("Could not enqueue compressed raw payload: %s", gz_err)

        archive = RawResponseArchive(
            provider_name=raw_resp.source_id,
            source_interface=raw_resp.source_interface,
            request_ts=raw_resp.request_ts,
            request_params={
                "symbol": raw_resp.symbol,
                "timeframe": raw_resp.timeframe.value,
                "start": start.strftime("%Y%m%d"),
                "end": end.strftime("%Y%m%d"),
            },
            response_status="OK" if raw_resp.success else "EMPTY",
            response_ts=raw_resp.response_ts,
            raw_response_hash=raw_hash,
            normalized_data_hash=norm_hash,
            symbol=raw_resp.symbol,
            market=market,
            row_count=len(bars),
            raw_payload_path=raw_payload_path_str,
            transformation_version="v2.0-normalized",
        )

        # Persist audit record in SQLite
        try:
            await self.storage.sqlite.insert_raw_response_archive(archive)
        except Exception as audit_err:
            logger.warning("Failed to record raw_response_audit in SQLite: %s", audit_err)

        return archive


__all__ = ["AcquisitionDQMixin"]
