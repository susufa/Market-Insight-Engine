# Market Insight Engine (`beta0.3.0`) — Custom Predictor & Plugin Guide

This guide explains how to implement, register, verify, and ship a custom quantitative forecasting model in Market Insight Engine without modifying core registry or API code.

## 1. Predictor Contract (`BasePredictor`)

Every predictor must subclass `src/core/interfaces/predictor.py::BasePredictor` (`core.interfaces.predictor.BasePredictor`):

- **Required abstract properties**:
  - `model_name -> str`: unique identifier (lowercase ASCII + underscores, e.g. `"my_custom_alpha"`).
  - `model_version -> str`: semantic version string (e.g. `"0.1.0"`).
  - `task_description -> str`: concise explanation displayed in `GET /api/v1/prediction/models`.
- **Safe defaults you should implement/confirm**:
  - `serialization_format -> str`: defaults to `"json_params_v1"`. Only registered safe formats are allowed (no `pickle`, `joblib`, `marshal`, `dill`, `yaml`, `eval`, or `exec`).
  - `preferred_device -> Literal["auto", "cpu", "gpu"]`: defaults to `"cpu"`.
  - `get_default_params() -> dict[str, Any]`: returns JSON-serializable hyperparameter defaults.
  - `set_feature_names(feature_names: list[str]) -> None`: stores ordered input feature names.
- **Core lifecycle methods**:
  - `fit(features, labels, *, train_end=None, ...) -> None`: may optionally accept `horizon` and `progress_callback: Callable[[float], None] | None = None`. Must fit scaling strictly on training data and calibrate uncertainty with purged out-of-sample residuals (`models.validation.oof.compute_purged_oof_scale`).
  - `predict(features, *, as_of, horizon, timeframe) -> dict[str, Any]`: must return `point_estimate`, `lower_bound`, `upper_bound`, `lower_bound_95`, `upper_bound_95`, `confidence`, `probabilities` (`{"up", "flat", "down"}`), `threshold_policy`, `uncertainty_source`, `feature_importance`, `model_name`, `model_version`, `as_of`.
  - `evaluate(features, labels, *, eval_start=None, **kwargs) -> dict[str, float]`: must return finite `mae`, `rmse`, `win_rate`, and `sharpe`.
  - `save(directory) -> Path` & `load(directory) -> None`: must write/read inside `directory` via `resolve_safe_path`, `atomic_write_text`, and `safe_read_bytes`.

See the complete runnable example in `src/models/baselines/template_predictor.py` (`TemplateMomentumPredictor`).

## 2. Packaging & Plugin Discovery (`entry_points`)

External Python packages can expose predictors automatically using Python entry points under group `"mie.predictors"` in `pyproject.toml`:

```toml
[project.entry-points."mie.predictors"]
template_momentum_example = "my_mie_plugin.predictor:TemplateMomentumPredictor"
```

When `ModelRegistry` initializes (with `auto_discover_plugins=True`), it calls `importlib.metadata.entry_points(group="mie.predictors")`. Broken or non-`BasePredictor` entry points are logged and skipped without interrupting service startup.

For in-process dynamic registration in scripts or tests:

```python
from models.baselines.template_predictor import TemplateMomentumPredictor
from models.registry import ModelRegistry

registry = ModelRegistry(artifacts_dir=Path("data/models"))
registry.register_model("template_momentum_example", TemplateMomentumPredictor)
```

## 3. Custom Safe Serialization Formats

Never use arbitrary object deserialization (`pickle`, `joblib`, `torch.load(..., weights_only=False)`, `yaml.load`). To register a vetted safe format (for example `"onnx_v1"` or `"safetensors_v1"`):

```python
from models.artifact_security import register_safe_serialization_format

register_safe_serialization_format(
    "onnx_v1",
    param_validator=lambda params: {"opset": int(params.get("opset", 17))},
)
```

Names containing unsafe substrings (`pickle`, `joblib`, `marshal`, `dill`, `yaml`, `eval`, `exec`, `cloudpickle`, `torch_pickle`) are rejected with `ValueError`.

## 4. Point-in-Time Standardization (`FeaturePipeline`)

`FeaturePipeline(horizon=5, standardize=True)` computes `fitted_feature_means` and `fitted_feature_stds` exclusively inside `fit(train_bars)` (protecting zero-variance columns with denominator `1.0`) and refuses to transform unseen bars until fitted, ensuring zero future-window leakage.

## 5. Verification

Run the predictor contract and artifact hardening tests before submitting a model:

```powershell
.\.cache\venv\Scripts\pytest.exe tests/unit/test_predictor_contract.py tests/security/test_sec_step2_model_hardening.py -v --no-cov
```
