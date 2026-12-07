"""
src/models/registry.py
~~~~~~~~~~~~~~~~~~~~~~
Isolated, concurrency-safe ModelRegistry & lifecycle coordinator.

Implements:
- ALG-01: Multi-dimensional model isolation via `ModelIdentity`
  (model_name, model_version, scope, symbol, market, timeframe, horizon,
   feature_schema_hash, config_fingerprint).
- ALG-02 & SEC-S2-01/02: Connected train -> validate -> atomic save + manifest ->
  SHA-256 verified load -> isolated predict lifecycle with zero unsafe deserializers.
"""

from __future__ import annotations

import importlib.metadata
import inspect
import logging
import shutil
import threading
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from core.entities import DataOrigin, MarketBar, Timeframe
from core.exceptions import ModelIntegrityError
from core.interfaces.predictor import BasePredictor
from core.security import (
    resolve_safe_path,
    restrict_local_owner_acl,
    sanitize_path_component,
    validate_model_name,
    validate_symbol,
)
from models.artifact_security import (
    MANIFEST_FILENAME,
    ArtifactFileRecord,
    ModelManifest,
    atomic_write_text,
    compute_sha256_file,
    is_safe_serialization_format,
    verify_manifest_and_files,
)
from models.baselines.linear import MovingAverageLinearPredictor
from models.baselines.naive import NaiveBaselinePredictor
from models.entities import (
    ModelEvaluationSummary,
    ModelIdentity,
    ModelScope,
    PredictionResult,
)
from models.features import FEATURE_NAMES, FEATURE_SCHEMA_HASH, FeaturePipeline
from models.ml.lgbm_predictor import LightGBMPredictor
from models.predictors.base import build_horizon_band_curves
from models.thresholds import ThresholdMode
from models.validation.evaluator import WalkForwardEvaluator


def _tf_str(timeframe: Timeframe | str) -> str:
    return timeframe.value if hasattr(timeframe, "value") else str(timeframe)


_REG_LOGGER = logging.getLogger("models.registry")


def _instantiate_factory(
    factory: Callable[..., BasePredictor],
    *,
    horizon: int = 5,
    threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
) -> BasePredictor:
    """Invoke predictor factory forwarding supported optional hyperparameters cleanly."""
    try:
        sig = inspect.signature(factory)
        params = sig.parameters
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {}
        if accepts_kw or "horizon" in params:
            kwargs["horizon"] = horizon
        if accepts_kw or "threshold_mode" in params:
            kwargs["threshold_mode"] = threshold_mode
        return factory(**kwargs)
    except (ValueError, TypeError):
        return factory()


class ModelRegistry:
    """
    Central registry for predictive models with strict per-key isolation,
    plugin discovery (`entry_points`), safe artifact persistence, and thread safety.
    """

    def __init__(
        self,
        artifacts_dir: Path | None = None,
        *,
        auto_discover_plugins: bool = True,
    ) -> None:
        self.artifacts_dir = (artifacts_dir or Path("data/models")).resolve()
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        restrict_local_owner_acl(self.artifacts_dir, recursive=False)
        # Clean orphaned staged directories left by interrupted atomic swaps
        for stale in self.artifacts_dir.rglob(".tmp_stage_*"):
            if stale.is_dir() and not stale.is_symlink():
                shutil.rmtree(stale, ignore_errors=True)

        self._lock = threading.RLock()
        self._factories: dict[str, Callable[..., BasePredictor]] = {
            "naive_drift_baseline": NaiveBaselinePredictor,
            "ridge_linear_baseline": MovingAverageLinearPredictor,
            "lightgbm_quant_model": LightGBMPredictor,
        }
        self._catalog_templates: dict[str, BasePredictor] = {
            name: factory() for name, factory in self._factories.items()
        }
        self._models: dict[str, BasePredictor] = {}
        self._identities: dict[str, ModelIdentity] = {}
        self._evaluations: dict[str, ModelEvaluationSummary] = {}
        self._commit_generations: dict[str, int] = {}
        self._generation_seq: int = 0
        if auto_discover_plugins:
            self.discover_plugins()

    def register_model(
        self,
        name: str,
        factory: Callable[..., BasePredictor],
        *,
        allow_override: bool = False,
    ) -> None:
        """Validate and dynamically register a `BasePredictor` factory under `name`."""
        clean_name = validate_model_name(name)
        if not callable(factory):
            raise TypeError(f"Model factory for '{clean_name}' must be callable.")

        with self._lock:
            if clean_name in self._factories and not allow_override:
                raise ValueError(f"Predictive model '{clean_name}' is already registered.")
            probe = _instantiate_factory(factory)
            if not isinstance(probe, BasePredictor):
                raise TypeError(
                    f"Plugin '{clean_name}' factory must return a BasePredictor instance."
                )
            validate_model_name(probe.model_name)
            ser_fmt = str(getattr(probe, "serialization_format", "json_params_v1"))
            if not is_safe_serialization_format(ser_fmt):
                raise ModelIntegrityError(
                    f"Plugin '{clean_name}' declares unsafe serialization format '{ser_fmt}'."
                )
            self._factories[clean_name] = factory
            self._catalog_templates[clean_name] = probe

    def discover_plugins(self, group: str = "mie.predictors") -> list[str]:
        """Discover and register external `BasePredictor` plugins via entry_points."""
        registered: list[str] = []
        try:
            eps = importlib.metadata.entry_points(group=group)
        except Exception as exc:
            _REG_LOGGER.warning("Failed inspecting entry_points group '%s': %s", group, exc)
            return registered

        for ep in eps:
            try:
                loaded = ep.load()
                if not callable(loaded):
                    _REG_LOGGER.warning(
                        "Skipping predictor plugin '%s': loaded entry point is not callable.",
                        ep.name,
                    )
                    continue
                self.register_model(ep.name, loaded, allow_override=False)
                registered.append(ep.name)
            except Exception as exc:
                _REG_LOGGER.warning(
                    "Skipping invalid predictor plugin '%s': %s",
                    getattr(ep, "name", "<unknown>"),
                    exc,
                )
        return registered

    def _create_instance(
        self,
        model_name: str,
        *,
        horizon: int = 5,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
    ) -> BasePredictor:
        clean_name = validate_model_name(model_name)
        with self._lock:
            if clean_name not in self._factories:
                available = list(self._factories.keys())
                raise KeyError(f"Predictive model '{clean_name}' not found. Available: {available}")
            factory = self._factories[clean_name]
        return _instantiate_factory(factory, horizon=horizon, threshold_mode=threshold_mode)

    def resolve_identity(
        self,
        *,
        model_name: str,
        symbol: str = "GLOBAL",
        market: str = "CN_A",
        timeframe: Timeframe | str = Timeframe.D1,
        horizon: int = 5,
        scope: ModelScope = ModelScope.PER_SYMBOL,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
        predictor: BasePredictor | None = None,
    ) -> ModelIdentity:
        """Construct canonical isolation key for a model configuration."""
        probe = predictor or self._create_instance(
            model_name, horizon=horizon, threshold_mode=threshold_mode
        )
        cfg_fp = (
            probe.config_fingerprint()
            if hasattr(probe, "config_fingerprint")
            else f"h{horizon}_{threshold_mode.value}"
        )
        return ModelIdentity(
            model_name=probe.model_name,
            model_version=probe.model_version,
            scope=scope,
            symbol=validate_symbol(symbol) if scope == ModelScope.PER_SYMBOL else "GLOBAL",
            market=market,
            timeframe=_tf_str(timeframe),
            horizon=horizon,
            feature_schema_hash=FEATURE_SCHEMA_HASH,
            config_fingerprint=cfg_fp,
        )

    def list_models(self) -> list[dict[str, Any]]:
        """Return catalog of registered predictive model families plus trained instance counts."""
        with self._lock:
            trained_by_name: dict[str, int] = {}
            latest_eval_by_name: dict[str, ModelEvaluationSummary] = {}
            for key, ident in self._identities.items():
                trained_by_name[ident.model_name] = trained_by_name.get(ident.model_name, 0) + 1
                if key in self._evaluations:
                    latest_eval_by_name[ident.model_name] = self._evaluations[key]

            items: list[dict[str, Any]] = []
            for name, template in self._catalog_templates.items():
                eval_info = latest_eval_by_name.get(name)
                items.append(
                    {
                        "model_name": template.model_name,
                        "model_version": template.model_version,
                        "description": template.task_description,
                        "is_baseline": "baseline" in name,
                        "trained_instances": trained_by_name.get(name, 0),
                        "evaluation": eval_info.model_dump() if eval_info else None,
                    }
                )
            return items

    def get_model(self, name: str, *, key: str | None = None) -> BasePredictor:
        """
        Retrieve an isolated trained instance by `key`, or return a fresh unfitted template.
        Raises `KeyError` if `name` is not registered.
        """
        clean_name = validate_model_name(name)
        if clean_name not in self._factories:
            available = list(self._factories.keys())
            raise KeyError(f"Predictive model '{clean_name}' not found. Available: {available}")
        with self._lock:
            if key is not None and key in self._models:
                return self._models[key]
        return self._create_instance(clean_name)

    def _artifact_dir_for_identity(
        self,
        identity: ModelIdentity,
        base_dir: Path | None = None,
    ) -> Path:
        root = (base_dir or self.artifacts_dir).resolve()
        return Path(resolve_safe_path(root, *identity.relative_segments(), allow_symlinks=False))

    def save_model(
        self,
        model_name: str,
        directory: Path | None = None,
        *,
        identity: ModelIdentity | None = None,
        symbol: str | None = None,
        horizon: int = 5,
        timeframe: Timeframe | str = Timeframe.D1,
        scope: ModelScope = ModelScope.PER_SYMBOL,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
        predictor: BasePredictor | None = None,
        train_date_range: tuple[str, str] | None = None,
        evaluation: ModelEvaluationSummary | None = None,
    ) -> Path:
        """
        Persist model weights and integrity-checked JSON manifest atomically inside `artifacts_dir`.
        """
        root = (directory or self.artifacts_dir).resolve()
        root.mkdir(parents=True, exist_ok=True)

        if identity is None:
            eff_scope = scope if symbol else ModelScope.GLOBAL
            eff_symbol = symbol or "GLOBAL"
            identity = self.resolve_identity(
                model_name=model_name,
                symbol=eff_symbol,
                timeframe=timeframe,
                horizon=horizon,
                scope=eff_scope,
                threshold_mode=threshold_mode,
                predictor=predictor,
            )

        key = identity.canonical_string()
        with self._lock:
            model = predictor or self._models.get(key)
            if model is None:
                raise RuntimeError(
                    f"No fitted instance found for identity '{identity.model_id}' to save."
                )
            eval_summary = evaluation or self._evaluations.get(key)

            artifact_dir = self._artifact_dir_for_identity(identity, root)
            artifact_dir.parent.mkdir(parents=True, exist_ok=True)

            # Stage weights + manifest in an isolated temp dir before atomic swap
            stage_dir = artifact_dir.parent / f".tmp_stage_{uuid4().hex[:10]}"
            backup_dir = artifact_dir.parent / f".tmp_bak_{uuid4().hex[:10]}"
            stage_dir.mkdir(parents=True, exist_ok=True)
            try:
                saved_path = model.save(stage_dir)
                if not saved_path.exists():
                    raise ModelIntegrityError("Model failed to produce artifact weight file.")

                files_map: dict[str, ArtifactFileRecord] = {}
                for child in sorted(stage_dir.iterdir()):
                    if child.name == MANIFEST_FILENAME or child.name.startswith(".tmp_"):
                        continue
                    if child.is_symlink() or not child.is_file():
                        raise ModelIntegrityError(
                            f"Unsafe artifact entry detected: '{child.name}'."
                        )
                    files_map[child.name] = ArtifactFileRecord(
                        sha256=compute_sha256_file(child),
                        size_bytes=child.stat().st_size,
                    )

                ser_fmt = str(getattr(model, "serialization_format", "json_params_v1"))
                if not is_safe_serialization_format(ser_fmt):
                    raise ModelIntegrityError(
                        f"Model '{identity.model_name}' declares unsupported "
                        f"or unsafe serialization format '{ser_fmt}'."
                    )
                policy_obj = getattr(model, "_threshold_policy", None)
                policy_dict = (
                    policy_obj.model_dump(mode="json")
                    if policy_obj is not None and hasattr(policy_obj, "model_dump")
                    else {}
                )
                residual_std = float(
                    getattr(model, "_residual_std", getattr(model, "_std", 0.02))
                )
                train_end_dt = getattr(model, "_train_end", None)
                params = dict(getattr(model, "_params", {}))
                if hasattr(model, "_alpha"):
                    params["alpha"] = float(model._alpha)

                feat_names = list(
                    getattr(model, "_feature_names", FEATURE_NAMES) or FEATURE_NAMES
                )
                manifest = ModelManifest(
                    model_id=identity.model_id,
                    model_name=identity.model_name,
                    model_version=identity.model_version,
                    scope=identity.scope.value,
                    symbol=identity.symbol,
                    market=identity.market,
                    timeframe=identity.timeframe,
                    horizon=identity.horizon,
                    feature_names=feat_names,
                    feature_schema_hash=identity.feature_schema_hash,
                    config_fingerprint=identity.config_fingerprint,
                    serialization_format=ser_fmt,
                    params=params,
                    threshold_policy=policy_dict,
                    uncertainty_source=str(getattr(model, "_uncertainty_source", "uncalibrated")),
                    residual_std=max(1e-4, residual_std),
                    train_end=train_end_dt.isoformat() if train_end_dt else None,
                    train_date_range=train_date_range,
                    evaluation_summary=(
                        eval_summary.model_dump(mode="json") if eval_summary else None
                    ),
                    created_at=datetime.now(UTC).isoformat(),
                    files=files_map,
                )

                staged_manifest = resolve_safe_path(
                    stage_dir, MANIFEST_FILENAME, allow_symlinks=False
                )
                atomic_write_text(
                    staged_manifest,
                    manifest.model_dump_json(indent=2),
                    allowed_root=root,
                )
                verify_manifest_and_files(stage_dir, allowed_root=root)

                if artifact_dir.exists():
                    artifact_dir.replace(backup_dir)
                try:
                    stage_dir.replace(artifact_dir)
                except Exception:
                    if backup_dir.exists() and not artifact_dir.exists():
                        backup_dir.replace(artifact_dir)
                    raise
                if backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
                restrict_local_owner_acl(artifact_dir, recursive=True)
                return Path(
                    resolve_safe_path(artifact_dir, MANIFEST_FILENAME, allow_symlinks=False)
                )
            finally:
                if stage_dir.exists():
                    shutil.rmtree(stage_dir, ignore_errors=True)
                if backup_dir.exists() and artifact_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)

    def load_model(
        self,
        model_name: str,
        directory: Path | None = None,
        *,
        identity: ModelIdentity | None = None,
        symbol: str | None = None,
        horizon: int = 5,
        timeframe: Timeframe | str = Timeframe.D1,
        scope: ModelScope = ModelScope.PER_SYMBOL,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
    ) -> BasePredictor:
        """
        Verify manifest schema, compatibility, and SHA-256 digests, then restore
        an isolated predictor instance into memory.
        """
        root = (directory or self.artifacts_dir).resolve()
        if identity is None:
            eff_scope = scope if symbol else ModelScope.GLOBAL
            eff_symbol = symbol or "GLOBAL"
            identity = self.resolve_identity(
                model_name=model_name,
                symbol=eff_symbol,
                timeframe=timeframe,
                horizon=horizon,
                scope=eff_scope,
                threshold_mode=threshold_mode,
            )

        artifact_dir = self._artifact_dir_for_identity(identity, root)
        key = identity.canonical_string()
        with self._lock:
            if not (artifact_dir / MANIFEST_FILENAME).exists():
                raise FileNotFoundError(
                    f"No saved manifest found for {identity.model_name} "
                    f"({identity.symbol}, h={identity.horizon})."
                )

            manifest = verify_manifest_and_files(
                artifact_dir,
                allowed_root=root,
                expected_model_name=identity.model_name,
                expected_symbol=identity.symbol,
                expected_horizon=identity.horizon,
                expected_timeframe=identity.timeframe,
                expected_feature_schema_hash=FEATURE_SCHEMA_HASH,
            )

            instance = self._create_instance(
                identity.model_name,
                horizon=manifest.horizon,
                threshold_mode=threshold_mode,
            )
            instance.load(artifact_dir)

            self._models[key] = instance
            self._identities[key] = identity
            if manifest.evaluation_summary:
                self._evaluations[key] = ModelEvaluationSummary.model_validate(
                    manifest.evaluation_summary
                )
            return instance

    def list_saved_artifacts(self) -> list[dict[str, Any]]:
        """Enumerate persisted artifacts on disk along with manifest integrity status."""
        results: list[dict[str, Any]] = []
        root = self.artifacts_dir.resolve()
        if not root.exists():
            return results

        for manifest_path in sorted(root.rglob(MANIFEST_FILENAME)):
            artifact_dir = manifest_path.parent
            if artifact_dir.is_symlink() or manifest_path.is_symlink():
                continue
            try:
                manifest = verify_manifest_and_files(artifact_dir, allowed_root=root)
                results.append(
                    {
                        "model_id": manifest.model_id,
                        "model_name": manifest.model_name,
                        "model_version": manifest.model_version,
                        "scope": manifest.scope,
                        "symbol": manifest.symbol,
                        "timeframe": manifest.timeframe,
                        "horizon": manifest.horizon,
                        "uncertainty_source": manifest.uncertainty_source,
                        "created_at": manifest.created_at,
                        "integrity_ok": True,
                    }
                )
            except ModelIntegrityError as exc:
                results.append(
                    {
                        "model_id": artifact_dir.name,
                        "integrity_ok": False,
                        "error": str(exc),
                    }
                )
        return results

    def load_artifact_by_id(self, model_id: str) -> ModelIdentity:
        """Find persisted artifact matching `model_id`, verify integrity, and load into RAM."""
        clean_id = sanitize_path_component(model_id, field_name="model_id")
        root = self.artifacts_dir.resolve()
        with self._lock:
            for manifest_path in sorted(root.rglob(MANIFEST_FILENAME)):
                if any(part.startswith(".tmp_") for part in manifest_path.parts):
                    continue
                artifact_dir = manifest_path.parent
                if artifact_dir.is_symlink() or manifest_path.is_symlink():
                    continue
                manifest = verify_manifest_and_files(artifact_dir, allowed_root=root)
                if manifest.model_id == clean_id:
                    mode_raw = manifest.threshold_policy.get(
                        "mode", ThresholdMode.HORIZON_SCALED.value
                    )
                    t_mode = ThresholdMode(mode_raw)
                    ident = ModelIdentity(
                        model_name=manifest.model_name,
                        model_version=manifest.model_version,
                        scope=ModelScope(manifest.scope),
                        symbol=manifest.symbol,
                        market=manifest.market,
                        timeframe=manifest.timeframe,
                        horizon=manifest.horizon,
                        feature_schema_hash=manifest.feature_schema_hash,
                        config_fingerprint=manifest.config_fingerprint,
                    )
                    self.load_model(
                        manifest.model_name,
                        identity=ident,
                        symbol=manifest.symbol,
                        horizon=manifest.horizon,
                        timeframe=manifest.timeframe,
                        scope=ModelScope(manifest.scope),
                        threshold_mode=t_mode,
                    )
                    return ident
        raise FileNotFoundError(f"Saved model artifact '{clean_id}' not found.")

    def delete_artifact_by_id(self, model_id: str) -> bool:
        """Delete a persisted artifact strictly within `artifacts_dir` and evict from RAM."""
        clean_id = sanitize_path_component(model_id, field_name="model_id")
        root = self.artifacts_dir.resolve()
        with self._lock:
            for manifest_path in sorted(root.rglob(MANIFEST_FILENAME)):
                artifact_dir = manifest_path.parent
                if artifact_dir.is_symlink() or manifest_path.is_symlink():
                    continue
                try:
                    raw = manifest_path.read_text(encoding="utf-8")
                    manifest = ModelManifest.model_validate_json(raw)
                except Exception:
                    continue
                if manifest.model_id == clean_id:
                    rel = artifact_dir.resolve().relative_to(root)
                    verified_dir = resolve_safe_path(root, *rel.parts, allow_symlinks=False)
                    shutil.rmtree(verified_dir)
                    # Evict matching keys from RAM
                    to_del = [
                        k for k, ident in self._identities.items() if ident.model_id == clean_id
                    ]
                    for k in to_del:
                        self._identities.pop(k, None)
                        self._models.pop(k, None)
                        self._evaluations.pop(k, None)
                    return True
        return False

    def train_and_evaluate(
        self,
        model_name: str,
        bars: Sequence[MarketBar],
        horizon: int = 5,
        *,
        symbol: str | None = None,
        market: str = "CN_A",
        timeframe: Timeframe = Timeframe.D1,
        scope: ModelScope = ModelScope.PER_SYMBOL,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
        persist: bool = True,
        cancel_event: threading.Event | None = None,
    ) -> ModelEvaluationSummary:
        """
        Train and walk-forward evaluate an isolated model instance for `(symbol, horizon)`,
        apply purged OOF residual calibration, and persist verified artifacts atomically.
        """
        inferred_symbol = symbol or (bars[0].symbol if bars else "GLOBAL")
        identity = self.resolve_identity(
            model_name=model_name,
            symbol=inferred_symbol,
            market=market,
            timeframe=timeframe,
            horizon=horizon,
            scope=scope,
            threshold_mode=threshold_mode,
        )
        key = identity.canonical_string()
        with self._lock:
            self._generation_seq += 1
            my_gen = self._generation_seq

        eval_probe = self._create_instance(
            model_name, horizon=horizon, threshold_mode=threshold_mode
        )
        evaluator = WalkForwardEvaluator(
            min_train_size=200, test_size=50, gap_size=horizon, horizon=horizon
        )
        summary = evaluator.evaluate_model(
            eval_probe,
            bars,
            symbol=identity.symbol,
            timeframe=identity.timeframe,
            cancel_event=cancel_event,
        )

        sample_bar = bars[0] if bars else None
        data_origin = getattr(sample_bar, "data_origin", DataOrigin.UNKNOWN)
        src_id = getattr(sample_bar, "source_id", "")
        is_synthetic = bool(data_origin == DataOrigin.SYNTHETIC_TEST or src_id == "mock_synth")
        data_source = getattr(sample_bar, "source_interface", "") or src_id or "storage"

        summary.model_id = identity.model_id
        summary.data_origin = data_origin
        summary.is_synthetic = is_synthetic
        summary.data_source = data_source
        if is_synthetic:
            summary.warning_message = "⚠️ 当前回测基于离线合成数据，仅用于演示，非真实模型指标。"

        # Fit final isolated deployment model strictly on full training series
        pipeline = FeaturePipeline(horizon=horizon)
        X, y, dates, _ = pipeline.fit_transform_training(bars)
        final_model = self._create_instance(
            model_name, horizon=horizon, threshold_mode=threshold_mode
        )
        if len(y) > 0:
            final_model.fit(X, y, train_end=max(dates))
            if (
                hasattr(final_model, "set_oof_calibration")
                and len(evaluator.last_oof_residuals) >= 10
            ):
                final_model.set_oof_calibration(
                    evaluator.last_oof_residuals, source="purged_walk_forward_oof"
                )
            final_model.set_feature_names(list(FEATURE_NAMES))

        sorted_bars = sorted(bars, key=lambda b: b.ts)
        train_range = (
            (sorted_bars[0].ts.isoformat(), sorted_bars[-1].ts.isoformat()) if sorted_bars else None
        )

        # Hold lock across RAM commit and atomic disk persistence so concurrent trains never split
        with self._lock:
            current_gen = self._commit_generations.get(key, 0)
            if my_gen < current_gen:
                # Superseded by a newer completed train: return summary cleanly without overwriting
                return self._evaluations.get(key, summary)
            self._commit_generations[key] = my_gen
            self._models[key] = final_model
            self._identities[key] = identity
            if persist and len(y) > 0:
                self.save_model(
                    model_name,
                    identity=identity,
                    predictor=final_model,
                    train_date_range=train_range,
                    evaluation=summary,
                )
                summary.artifact_persisted = True
            self._evaluations[key] = summary

        return summary

    def forecast(
        self,
        symbol: str,
        bars: Sequence[MarketBar],
        model_name: str = "lightgbm_quant_model",
        horizon: int = 5,
        timeframe: Timeframe = Timeframe.D1,
        *,
        market: str = "CN_A",
        scope: ModelScope = ModelScope.PER_SYMBOL,
        threshold_mode: ThresholdMode = ThresholdMode.HORIZON_SCALED,
        allow_autofit: bool = True,
        persist_autofit: bool = False,
    ) -> PredictionResult:
        """
        Generate point-in-time prediction for `symbol` using only the model matching
        the exact `(model_name, symbol, timeframe, horizon, scope, schema, config)` key.
        """
        clean_symbol = validate_symbol(symbol)
        identity = self.resolve_identity(
            model_name=model_name,
            symbol=clean_symbol,
            market=market,
            timeframe=timeframe,
            horizon=horizon,
            scope=scope,
            threshold_mode=threshold_mode,
        )
        key = identity.canonical_string()

        pipeline = FeaturePipeline(horizon=horizon)
        X_snapshot, as_of, _ = pipeline.extract_inference_snapshot(bars)

        loaded_from_artifact = False
        model: BasePredictor | None = None
        eval_summary: ModelEvaluationSummary | None = None

        with self._lock:
            model = self._models.get(key)
            eval_summary = self._evaluations.get(key)

        if model is None:
            # Attempt verified artifact restore before auto-fitting
            try:
                model = self.load_model(
                    model_name,
                    identity=identity,
                    symbol=clean_symbol,
                    horizon=horizon,
                    timeframe=timeframe,
                    scope=scope,
                    threshold_mode=threshold_mode,
                )
                loaded_from_artifact = True
                with self._lock:
                    eval_summary = self._evaluations.get(key)
            except FileNotFoundError:
                model = None

        if model is None or not getattr(model, "_fitted", False):
            if not allow_autofit:
                raise RuntimeError(
                    f"Trained artifact for '{identity.model_id}' not found and allow_autofit=False."
                )
            fresh = self._create_instance(
                model_name, horizon=horizon, threshold_mode=threshold_mode
            )
            X_train, y_train, dates, _ = pipeline.fit_transform_training(bars)
            if len(y_train) < 30:
                raise ValueError("Insufficient historical bars to train predictor.")
            fresh.fit(X_train, y_train, train_end=max(dates))
            fresh.set_feature_names(list(FEATURE_NAMES))
            with self._lock:
                self._models[key] = fresh
                self._identities[key] = identity
                eval_summary = self._evaluations.get(key)
            model = fresh
            if persist_autofit:
                sorted_bars = sorted(bars, key=lambda b: b.ts)
                train_range = (
                    (sorted_bars[0].ts.isoformat(), sorted_bars[-1].ts.isoformat())
                    if sorted_bars
                    else None
                )
                self.save_model(
                    model_name,
                    identity=identity,
                    predictor=model,
                    train_date_range=train_range,
                    evaluation=eval_summary,
                )

        pred_dict = model.predict(
            X_snapshot,
            as_of=as_of,
            horizon=horizon,
            timeframe=timeframe,
        )

        test_eval = (
            {
                "win_rate": eval_summary.win_rate,
                "sharpe": eval_summary.sharpe_ratio,
                "max_drawdown": eval_summary.max_drawdown,
                "mae": eval_summary.mae,
            }
            if eval_summary
            else {}
        )

        sample_bar = bars[0] if bars else None
        data_origin = getattr(sample_bar, "data_origin", DataOrigin.UNKNOWN)
        src_id = getattr(sample_bar, "source_id", "")
        is_synthetic = bool(data_origin == DataOrigin.SYNTHETIC_TEST or src_id == "mock_synth")
        data_source = getattr(sample_bar, "source_interface", "") or src_id or "storage"
        warning_msg = (
            "⚠️ 当前预测基于离线合成数据，仅用于演示，非实盘推断。" if is_synthetic else None
        )

        first_ts = bars[0].ts.isoformat() if bars else ""
        last_ts = as_of.isoformat()

        pt_val = float(pred_dict["point_estimate"])
        lo80 = float(pred_dict["lower_bound"])
        hi80 = float(pred_dict["upper_bound"])
        lo95_raw = pred_dict.get("lower_bound_95")
        hi95_raw = pred_dict.get("upper_bound_95")
        lo95 = (
            float(lo95_raw)
            if lo95_raw is not None
            else min(lo80, pt_val - (pt_val - lo80) * 1.45)
        )
        hi95 = (
            float(hi95_raw)
            if hi95_raw is not None
            else max(hi80, pt_val + (hi80 - pt_val) * 1.45)
        )
        curves = build_horizon_band_curves(
            point_estimate=pt_val,
            lo80=lo80,
            up80=hi80,
            lo95=lo95,
            up95=hi95,
            horizon=horizon,
        )

        return PredictionResult(
            symbol=clean_symbol,
            as_of=as_of,
            horizon=horizon,
            timeframe=_tf_str(timeframe),
            model_name=model.model_name,
            model_version=model.model_version,
            model_id=identity.model_id,
            model_scope=identity.scope.value,
            threshold_policy=pred_dict.get("threshold_policy", {}),
            uncertainty_source=str(pred_dict.get("uncertainty_source", "uncalibrated")),
            loaded_from_artifact=loaded_from_artifact,
            point_estimate=pt_val,
            lower_bound=lo80,
            upper_bound=hi80,
            lower_bound_95=lo95,
            upper_bound_95=hi95,
            point_curve=curves["point_curve"],
            band_80_lower=curves["band_80_lower"],
            band_80_upper=curves["band_80_upper"],
            band_95_lower=curves["band_95_lower"],
            band_95_upper=curves["band_95_upper"],
            confidence=pred_dict.get("confidence", 0.80),
            probabilities=pred_dict.get("probabilities", {}),
            feature_importance=pred_dict.get("feature_importance", {}),
            train_date_range=(first_ts, last_ts),
            test_evaluation=test_eval,
            disclaimer="学术研究与量化回测参考，不构成任何投资建议或确定性交易依据",
            data_origin=data_origin,
            is_synthetic=is_synthetic,
            data_source=data_source,
            warning_message=warning_msg,
        )
