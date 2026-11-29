"""
src/models/evaluation_service.py
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
Fair multi-model walk-forward comparison engine and reproducible evaluation run archive.

Guarantees (Step 3 Phases 5, 8, 9):
- Evaluates all candidate models + benchmark on the EXACT same outer WalkForwardEvaluator
  folds, target definition, horizon, and sample range (never silently dropping failed models).
- Records reproducibility metadata: evaluation_id, model identities, config fingerprints,
  feature_schema_hash, deterministic input_data_fingerprint, random_seed, dependency
  versions, and STEP_VERSION (`beta0.3.0step3`) with zero secrets or host paths.
- Persists pure JSON under `evaluations_dir` with path containment, size caps, atomic
  writes, and owner-only ACL tightening.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.entities import DataOrigin, MarketBar, Timeframe
from core.exceptions import InvalidRequestError, ModelIntegrityError
from core.security import (
    resolve_safe_path,
    restrict_local_owner_acl,
    sanitize_path_component,
    sanitize_public_error,
    validate_model_name,
    validate_symbol,
)
from core.version import STEP_VERSION
from models.artifact_security import atomic_write_text, safe_read_bytes
from models.entities import ModelScope
from models.evaluation_entities import (
    EvaluationRunRecord,
    FairnessAuditSummary,
    LeaderboardRow,
    ModelEvaluationDetail,
)
from models.execution import PredictionCancelledError
from models.features import FEATURE_SCHEMA_HASH
from models.metrics import MetricRegistry
from models.registry import ModelRegistry
from models.thresholds import ThresholdMode
from models.validation.evaluator import WalkForwardEvaluator

MAX_EVALUATION_FILE_BYTES = 16 * 1024 * 1024  # 16 MB JSON upper bound
MAX_COMPARE_MODELS = 8


def _dependency_versions() -> dict[str, str]:
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    versions = {"python": py_ver}
    for pkg in ("lightgbm", "polars", "scikit-learn", "numpy", "scipy", "pydantic"):
        try:
            versions[pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            versions[pkg] = "unavailable"
    return versions


def compute_bars_fingerprint(bars: Sequence[MarketBar]) -> str:
    """Deterministic SHA-256 fingerprint of sorted OHLCV input sample."""
    sorted_bars = sorted(bars, key=lambda b: b.ts)
    hasher = hashlib.sha256()
    for b in sorted_bars:
        line = f"{b.symbol}|{b.ts.isoformat()}|{b.open}|{b.high}|{b.low}|{b.close}|{b.volume}\n"
        hasher.update(line.encode("utf-8"))
    return hasher.hexdigest()


class ModelEvaluationService:
    """Orchestrates fair multi-model comparison runs and safe JSON report persistence."""

    def __init__(self, registry: ModelRegistry, evaluations_dir: Path) -> None:
        self.registry = registry
        self.evaluations_dir = evaluations_dir.resolve()
        self.evaluations_dir.mkdir(parents=True, exist_ok=True)
        restrict_local_owner_acl(self.evaluations_dir, recursive=False)
        self._lock = threading.RLock()

    def _run_file_path(self, evaluation_id: str) -> Path:
        clean_id = sanitize_path_component(evaluation_id, field_name="evaluation_id")
        if not clean_id.startswith("eval_"):
            raise InvalidRequestError("Invalid evaluation_id prefix.")
        return Path(
            resolve_safe_path(self.evaluations_dir, f"{clean_id}.json", allow_symlinks=False)
        )

    def compare_models(
        self,
        bars: Sequence[MarketBar],
        *,
        symbol: str,
        horizon: int = 5,
        timeframe: Timeframe = Timeframe.D1,
        model_names: Sequence[str] | None = None,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
        scope: ModelScope = ModelScope.PER_SYMBOL,
        random_seed: int = 42,
        min_train_size: int = 200,
        test_size: int = 50,
        persist: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> EvaluationRunRecord:
        """Evaluate baseline and candidate models fairly on identical outer walk-forward splits."""
        clean_symbol = validate_symbol(symbol)
        sorted_bars = sorted(bars, key=lambda b: b.ts)
        if not sorted_bars:
            raise ValueError("Cannot evaluate models on empty bar sequence.")

        requested = list(
            model_names
            or ("naive_drift_baseline", "ridge_linear_baseline", "lightgbm_quant_model")
        )
        deduped: list[str] = []
        for raw_name in requested:
            clean_name = str(validate_model_name(raw_name))
            if clean_name not in deduped:
                deduped.append(clean_name)
        # Ensure naive benchmark is included for fair baseline anchoring
        if "naive_drift_baseline" not in deduped:
            deduped.insert(0, "naive_drift_baseline")
        if len(deduped) > MAX_COMPARE_MODELS:
            raise InvalidRequestError(f"Too many models requested (max {MAX_COMPARE_MODELS}).")

        # Pre-validate all model names exist before starting compute
        for m_name in deduped:
            self.registry.get_model(m_name)

        safe_horizon = max(1, min(60, int(horizon)))
        tf_str = timeframe.value if hasattr(timeframe, "value") else str(timeframe)
        target_spec = MetricRegistry.build_target_spec(horizon=safe_horizon)

        details: list[ModelEvaluationDetail] = []
        for m_name in deduped:
            if cancel_event is not None and cancel_event.is_set():
                raise PredictionCancelledError("Model comparison cancelled cooperatively.")

            probe = self.registry._create_instance(
                m_name, horizon=safe_horizon, threshold_mode=threshold_mode
            )
            if hasattr(probe, "_params") and isinstance(probe._params, dict):
                probe._params["random_state"] = int(random_seed)
            ident = self.registry.resolve_identity(
                model_name=m_name,
                symbol=clean_symbol,
                timeframe=timeframe,
                horizon=safe_horizon,
                scope=scope,
                threshold_mode=threshold_mode,
                predictor=probe,
            )
            evaluator = WalkForwardEvaluator(
                min_train_size=min_train_size,
                test_size=test_size,
                gap_size=safe_horizon,
                horizon=safe_horizon,
            )
            try:
                _, detail = evaluator.evaluate_model_detailed(
                    probe,
                    sorted_bars,
                    symbol=clean_symbol,
                    timeframe=tf_str,
                    model_id=ident.model_id,
                    random_seed=random_seed,
                    cancel_event=cancel_event,
                )
                details.append(detail)
            except PredictionCancelledError:
                raise
            except Exception as exc:
                # Never silently exclude failing candidate model
                details.append(
                    ModelEvaluationDetail(
                        model_name=probe.model_name,
                        model_version=probe.model_version,
                        model_id=ident.model_id,
                        symbol=clean_symbol,
                        horizon=safe_horizon,
                        timeframe=tf_str,
                        target_spec=target_spec,
                        feature_schema_hash=FEATURE_SCHEMA_HASH,
                        config_fingerprint=ident.config_fingerprint,
                        status="failed",
                        error=sanitize_public_error(str(exc)),
                    )
                )

        # Fairness verification across models
        completed = [d for d in details if d.status != "failed"]
        fold_counts = {d.total_folds for d in completed}
        valid_counts = {d.valid_test_samples for d in completed}
        common_valid = min(valid_counts) if valid_counts else 0
        notes: list[str] = []
        if any(d.status == "failed" for d in details):
            failed_names = [d.model_name for d in details if d.status == "failed"]
            notes.append(f"Failed models recorded explicitly without omission: {failed_names}")
        if len(valid_counts) > 1:
            notes.append(f"Valid test sample counts differed across models: {sorted(valid_counts)}")

        fairness = FairnessAuditSummary(
            identical_target_spec=len({d.target_spec.target_name for d in details}) <= 1,
            identical_horizon=len({d.horizon for d in details}) <= 1,
            identical_fold_count=len(fold_counts) <= 1,
            identical_valid_samples=len(valid_counts) <= 1 and len(completed) == len(details),
            common_valid_sample_count=common_valid,
            notes=notes,
        )

        # Rank valid models by lowest pooled RMSE (failures placed at bottom clearly marked)
        def _sort_key(d: ModelEvaluationDetail) -> tuple[int, float]:
            bad = d.status == "failed" or d.pooled_regression is None or d.valid_test_samples == 0
            rmse_val = (
                d.pooled_regression.rmse
                if d.pooled_regression is not None and d.valid_test_samples > 0
                else float("inf")
            )
            return (1 if bad else 0, rmse_val)

        sortable = sorted(details, key=_sort_key)
        leaderboard: list[LeaderboardRow] = []
        for idx, d in enumerate(sortable, start=1):
            reg = d.pooled_regression
            dr = d.pooled_direction
            iv80 = d.pooled_interval_80
            iv95 = d.pooled_interval_95
            st = d.pooled_strategy_ref
            has_valid = d.valid_test_samples > 0 and d.status != "failed"
            leaderboard.append(
                LeaderboardRow(
                    rank=idx,
                    model_name=d.model_name,
                    model_id=d.model_id,
                    status=d.status,
                    valid_test_samples=d.valid_test_samples,
                    failed_folds=d.failed_folds,
                    mae=reg.mae if has_valid and reg else None,
                    rmse=reg.rmse if has_valid and reg else None,
                    median_ae=reg.median_ae if has_valid and reg else None,
                    normalized_mae=reg.normalized_mae if has_valid and reg else None,
                    directional_accuracy=dr.directional_accuracy if has_valid and dr else None,
                    macro_f1=dr.macro_f1 if has_valid and dr else None,
                    picp_80=iv80.picp if has_valid and iv80 else None,
                    mean_width_80=iv80.mean_width if has_valid and iv80 else None,
                    interval_score_80=iv80.interval_score if has_valid and iv80 else None,
                    picp_95=iv95.picp if has_valid and iv95 else None,
                    mean_width_95=iv95.mean_width if has_valid and iv95 else None,
                    interval_score_95=iv95.interval_score if has_valid and iv95 else None,
                    sharpe_approx=st.sharpe_approx if has_valid and st else None,
                    error=d.error,
                )
            )

        sample_bar = sorted_bars[0]
        data_origin = getattr(sample_bar, "data_origin", DataOrigin.UNKNOWN)
        src_id = getattr(sample_bar, "source_id", "")
        is_synthetic = bool(data_origin == DataOrigin.SYNTHETIC_TEST or src_id == "mock_synth")
        data_source = getattr(sample_bar, "source_interface", "") or src_id or "storage"
        warn = (
            "⚠️ 当前对比评估基于离线合成数据，仅用于验证与演示，不代表真实市场表现。"
            if is_synthetic
            else None
        )

        # Unique collision-free evaluation_id
        with self._lock:
            eval_id = f"eval_{uuid4().hex[:12]}"
            while self._run_file_path(eval_id).exists():
                eval_id = f"eval_{uuid4().hex[:12]}"

            record = EvaluationRunRecord(
                evaluation_id=eval_id,
                symbol=clean_symbol,
                horizon=safe_horizon,
                timeframe=tf_str,
                threshold_mode=threshold_mode.value,
                target_spec=target_spec,
                random_seed=int(random_seed),
                code_version=STEP_VERSION,
                dependency_versions=_dependency_versions(),
                feature_schema_hash=FEATURE_SCHEMA_HASH,
                input_data_fingerprint=compute_bars_fingerprint(sorted_bars),
                sample_count=len(sorted_bars),
                sample_start=sorted_bars[0].ts.isoformat(),
                sample_end=sorted_bars[-1].ts.isoformat(),
                baseline_model="naive_drift_baseline",
                models=details,
                leaderboard=leaderboard,
                fairness_audit=fairness,
                data_origin=data_origin,
                is_synthetic=is_synthetic,
                data_source=data_source,
                warning_message=warn,
            )

            if persist:
                self.save_run(record)

        return record

    def save_run(self, record: EvaluationRunRecord) -> Path:
        """Persist `EvaluationRunRecord` safely as pure JSON under `evaluations_dir`."""
        with self._lock:
            target = self._run_file_path(record.evaluation_id)
            written = Path(
                atomic_write_text(
                    target,
                    record.model_dump_json(indent=2),
                    allowed_root=self.evaluations_dir,
                )
            )
            restrict_local_owner_acl(written, recursive=False)
            return written

    def get_run(self, evaluation_id: str) -> EvaluationRunRecord:
        """Load and validate pure JSON evaluation report safely (zero pickle/eval)."""
        target = self._run_file_path(evaluation_id)
        if not target.exists():
            raise FileNotFoundError(f"Evaluation run '{evaluation_id}' not found.")
        raw = safe_read_bytes(
            target,
            allowed_root=self.evaluations_dir,
            max_bytes=MAX_EVALUATION_FILE_BYTES,
        )
        try:
            return EvaluationRunRecord.model_validate_json(raw.decode("utf-8"))
        except Exception as exc:
            raise ModelIntegrityError(f"Invalid or corrupted evaluation file: {exc}") from exc

    def list_runs(self, *, limit: int = 20, symbol: str | None = None) -> list[dict[str, Any]]:
        """List saved evaluation run summaries newest first without exposing host paths."""
        clean_sym = validate_symbol(symbol) if symbol else None
        if not self.evaluations_dir.exists():
            return []

        summaries: list[dict[str, Any]] = []
        with self._lock:
            for fp in sorted(self.evaluations_dir.glob("eval_*.json")):
                if fp.is_symlink() or not fp.is_file():
                    continue
                try:
                    raw = safe_read_bytes(
                        fp,
                        allowed_root=self.evaluations_dir,
                        max_bytes=MAX_EVALUATION_FILE_BYTES,
                    )
                    rec = EvaluationRunRecord.model_validate_json(raw.decode("utf-8"))
                    if clean_sym and rec.symbol != clean_sym:
                        continue
                    summaries.append(
                        {
                            "evaluation_id": rec.evaluation_id,
                            "symbol": rec.symbol,
                            "horizon": rec.horizon,
                            "timeframe": rec.timeframe,
                            "threshold_mode": rec.threshold_mode,
                            "code_version": rec.code_version,
                            "is_synthetic": rec.is_synthetic,
                            "models_count": len(rec.models),
                            "fair": rec.fairness_audit.identical_valid_samples,
                            "created_at": rec.created_at.isoformat(),
                            "leaderboard": [row.model_dump() for row in rec.leaderboard],
                        }
                    )
                except (InvalidRequestError, ModelIntegrityError, json.JSONDecodeError):
                    continue

        summaries.sort(key=lambda item: str(item["created_at"]), reverse=True)
        return summaries[: max(1, min(100, int(limit)))]

    def delete_run(self, evaluation_id: str) -> bool:
        """Safely delete a stored evaluation run inside `evaluations_dir`."""
        with self._lock:
            target = self._run_file_path(evaluation_id)
            if not target.exists():
                return False
            target.unlink()
            return True
