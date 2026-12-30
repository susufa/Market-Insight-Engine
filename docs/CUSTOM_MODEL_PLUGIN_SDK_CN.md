# Market Insight Engine 自定义量化模型插件 SDK 开发指南（`v0.12.7`）

> 适用版本：`Market Insight Engine >= 0.11.1`（已针对 **`v0.12.7`** 实际特征管线、零信任审批与子进程沙箱完成校对；特征契约与 `v0.11.6` 保持一致）  
> 插件扫描根目录：`data/models/custom/`  
> 内置示例模板：`src/models/templates/example_momentum_plugin.py.template`（扫描或打开训练弹窗时自动同步至 `data/models/custom/example_momentum_plugin.py.template`）

---

## 一、架构概览与安全防线

为在不引入 PyTorch/TensorFlow 等重型训练框架的前提下支持自定义因子模型与外部深度学习时序模型，MIE 提供两条零耦合扩展通道，**共享统一防泄露管线（`FEATURE_SCHEMA_VERSION = "0.6.5.v1"`，`FEATURE_SCHEMA_HASH = "0c88563f5a95ab5f"`）、`Conformal` 80%/95% 区间校准与 `WalkForwardArena` 公平竞技场**：

1. **Python SDK 插件（`python_sdk`）**：将单个 `.py` 文件放入 `data/models/custom/<plugin_name>.py` 继承 `CustomPredictorPlugin`。
2. **ONNX 序列推理包（`onnx_runtime`）**：在外部环境训练 `PatchTST` / `NLinear` / `GRU` 等序列网络并导出 `model.onnx + manifest.json`，放入 `data/models/custom/<model_dir>/` 经 CPU `onnxruntime` 低开销推理接入。

### 安全机制四道防线（`v0.11.1`+ 零信任加固）

- **纯静态 AST 审计（`PluginASTAuditor`，`src/models/plugin_ast.py`）**：扫描阶段（`POST /api/v1/ml/plugins/scan`）**绝不调用 `exec_module`**，仅执行 `ast.parse()` 静态语法树检查与元数据提取；任何违规插件标记 `rejected` 并返回精确行号与原因。
- **显式零信任审批（SQLite `plugin_trust`）**：扫描通过仅将状态置为 `verified` + `trust_status="untrusted"`。必须通过受信任本机回环或有效管理员令牌调用 `POST /api/v1/ml/plugins/{plugin_id}/trust`（或在「模型训练管理」弹窗点击审批）锁定源码 `SHA-256` 后，方可执行 `fit`/`predict`；源文件任何改动都会立即标为 `tampered` 并阻断执行。
- **零 Pickle 纯 JSON 状态与路径保护**：插件训练状态仅以 JSON 序列化落盘并绑定 `source_sha256`；反序列化禁止绝对路径、目录穿越与软链接，每次加载与执行前均复核 `SHA-256` 与 AST。
- **独立子进程真沙箱（`src/models/plugin_sandbox.py`）**：`metadata()`、`fit()`、`predict()` 与 `self-test` 全部在隔离的子进程中运行，具备最小环境变量白名单、屏蔽出网 Socket（`_DeniedSocket`）、OS 资源限额（Windows Job Object / POSIX `setrlimit`）、流式输出限长与超时进程树强杀（默认 `MIE_ML_PLUGIN_TIMEOUT_SECONDS=30`）。

---

## 二、统一 29 维因果特征契约（核对自 `src/models/feature_pipeline.py`）

以下为当前管线的 **精确特征名、顺序、所属家族与量纲公式**（`FEATURE_SCHEMA_VERSION = "0.6.5.v1"`，`FEATURE_SCHEMA_HASH = "0c88563f5a95ab5f"`）：

| 序号 | 特征家族 | 精确特征名 | 定义 / 量纲 |
| :---: | :--- | :--- | :--- |
| 1 | `momentum` | `ret_1d` | `close[t] / close[t-1] - 1`（比例小数） |
| 2 | `momentum` | `ret_5d` | `close[t] / close[t-5] - 1` |
| 3 | `momentum` | `ret_10d` | `close[t] / close[t-10] - 1` |
| 4 | `momentum` | `ret_20d` | `close[t] / close[t-20] - 1` |
| 5 | `momentum` | `ret_60d` | `close[t] / close[t-60] - 1` |
| 6 | `momentum` | `ma_dev_5` | `close / ma_5 - 1` |
| 7 | `momentum` | `ma_dev_20` | `close / ma_20 - 1` |
| 8 | `momentum` | `ma_dev_60` | `close / ma_60 - 1` |
| 9 | `momentum` | `ma_slope_20` | `ma_20[t] / ma_20[t-5] - 1` |
| 10 | `volatility` | `atr_norm_14` | `atr_14 / close`（无量纲波动率占比） |
| 11 | `volatility` | `realized_vol_20` | `std(ret_1d, 20) × sqrt(252)`（年化实现波动率） |
| 12 | `volatility` | `bb_pct_b` | `(close - boll_lower) / (boll_upper - boll_lower)`（布林带百分位，退化时 `0.5`） |
| 13 | `volatility` | `bb_width` | `(boll_upper - boll_lower) / boll_mid`（相对带宽，退化时 `0.0`） |
| 14 | `volume_liquidity` | `vol_ratio_20` | `volume / mean(volume, 20)`（量比，退化时 `1.0`） |
| 15 | `volume_liquidity` | `vwap_dev_20` | `close / rolling_vwap_20 - 1`（20 日滚动典型价成交额均价偏离） |
| 16 | `volume_liquidity` | `obv_slope_10` | `sum(signed_volume, 10) / sum(volume, 10)`（归一化资金流斜率） |
| 17 | `volume_liquidity` | `vol_pulse_5` | `mean(volume, 5) / mean(volume, 20) - 1` |
| 18 | `oscillators_pattern` | `rsi_14_norm` | `(rsi_14 - 50) / 50`（Wilder RSI 居中归一化至 `[-1, 1]`） |
| 19 | `oscillators_pattern` | `macd_dif_norm` | `macd_dif / close` |
| 20 | `oscillators_pattern` | `macd_dea_norm` | `macd_dea / close` |
| 21 | `oscillators_pattern` | `macd_hist_norm` | `macd_hist / close` |
| 22 | `oscillators_pattern` | `kdj_k_norm` | `(kdj_k - 50) / 50` |
| 23 | `oscillators_pattern` | `kdj_d_norm` | `(kdj_d - 50) / 50` |
| 24 | `oscillators_pattern` | `drawdown_high_20` | `close / rolling_max(high, 20) - 1`（`<= 0`） |
| 25 | `oscillators_pattern` | `rebound_low_20` | `close / rolling_min(low, 20) - 1`（`>= 0`） |
| 26 | `oscillators_pattern` | `drawdown_high_60` | `close / rolling_max(high, 60) - 1`（`<= 0`） |
| 27 | `regime_relative` | `excess_ret_1d` | `ret_1d - bench_ret_1d`（缺失基准时基准收益按 `0.0` 回退并标记） |
| 28 | `regime_relative` | `excess_ret_20d` | `ret_20d - bench_ret_20d`（缺失基准时按 `0.0` 回退并标记） |
| 29 | `regime_relative` | `market_breadth_pct` | 当日面板中 `close > ma_20` 股票占比（缺失面板宽度时退化为自身 `1.0/0.0` 并标记） |

### 回退与覆盖率元数据（`QuantFeaturePipeline.last_metadata`）

训练与特征生成会记录并在模型元数据中披露以下覆盖率及回退标记：
- `benchmark_fallback` / `breadth_fallback`（布尔值）
- `benchmark_covered_rows` / `benchmark_coverage_ratio`
- `breadth_covered_rows` / `breadth_coverage_ratio`
- `total_rows`、`non_finite_dropped`、`target_mode`、`adj_type`、`region`、`benchmark_symbol`

### 目标模式与可交易性兼容性（`v0.11.3`+）

- `close_to_close`（默认）：预测 `(close[t+horizon] / close[t]) - 1`，保持历史模型语义兼容。
- `open_to_open`（仅限 `horizon=1`）：`t` 日收盘形成信号，`t+1` 开盘入场、`t+2` 开盘退出，标签为 `(open[t+2] / open[t+1]) - 1`；`t` 日训练样本须满足 `j+2 <= t`。请求多日 `open_to_open` 会被 `validate_target_mode()` 明确拒绝。
- 特征与预测面板仅传入 `<= T` 的因果数据，**严禁使用 `forward_return` 或未来行**。

---

## 三、Python SDK 开发规范（`CustomPredictorPlugin`）

### 1. 协议与数据契约

```python
from models.plugin_sdk import (
    CustomPredictorPlugin,
    PluginMetadata,
    PluginPrediction,
)
```

必须实现的方法：

| 方法签名 | 职责 | 因果 / 序列化约定 |
| :--- | :--- | :--- |
| `metadata(self) -> PluginMetadata` | 返回唯一 `plugin_id`、名称、版本、`supported_horizons` 与描述 | `plugin_id` 仅允许字母/数字/`_`/`-`，2–48 位 |
| `fit(self, panel_df, horizon: int) -> dict \| None` | 使用当前折训练切片（`<= T`）拟合参数 | 输入含上述 29 维特征及 `forward_return` 目标列；返回值必须可 JSON 序列化并调用 `self.load_state(state)` |
| `predict(self, panel_df, horizon: int) -> PluginPrediction \| dict` | 对 `panel_df` 执行推理 | 输入仅含 `<= T` 的 29 维特征（**不含** `forward_return`）；建议返回 `point_estimate` 与长度等于 `len(panel_df)` 的 `predictions` 浮点列表 |

> 在沙箱运行时，`panel_df` 提供 `columns` 属性与按列名下标访问（`.to_numpy()`）的轻量化只读表接口（参见 `src/models/templates/example_momentum_plugin.py.template`）。

### 2. AST 安全审计规则（对齐 `src/models/plugin_ast.py`）

| 类别 | 拦截 / 放行规则 |
| :--- | :--- |
| **禁用模块导入** | `os`、`sys`、`subprocess`、`shutil`、`ctypes`、`winreg`、`socket`、`importlib`、`pty`、`fcntl`、`resource`、`multiprocessing`、`urllib`、`http`、`requests`、`httpx`、`pickle`、`marshal`、`shelve`、`dill`、`cloudpickle`、`builtins`、`pathlib`、`io`、`asyncio`、`_posixsubprocess`、`posix`、`nt`、`_ctypes`、`cffi`、`sqlite3`、`ssl`、`aiohttp`、`urllib3`、`shlex`、`gc`、`inspect`、`runpy`、`code`、`webbrowser` |
| **禁用内建调用** | `eval`、`exec`、`compile`、`__import__`、`open`、`breakpoint`、`setattr`、`delattr`、`globals`、`locals`、`vars`、`type`、`object`；动态非常量 `getattr(x, non_const)` |
| **禁用反射与危险属性** | `system`、`popen`、`remove`、`unlink`、`rmdir`、`removedirs`、`rmtree`、`execv`、`execl`、`execve`、`spawnl`、`spawnv`、`load_library`、`cdll`、`windll`、`__class__`、`__bases__`、`__mro__`、`__dict__`、`__getattribute__`、`__subclasses__`、`__globals__`、`__builtins__`、`__code__`、`__closure__`、`__import__`、`__loader__`、`gi_frame`、`f_globals`、`f_builtins`、`tb_frame` |
| **推荐允许依赖** | `numpy`、`polars`、`pandas`、`scipy`、`sklearn`、`lightgbm`、`xgboost`（安装 `[ml]`）、`math`、`statistics`、`json`、`typing`、`dataclasses`、`models.plugin_sdk` |

### 3. 启用、审批、自检与参战流程

1. 打开「模型训练管理」弹窗或调用 `POST /api/v1/ml/plugins/scan`，系统将模板同步至 `data/models/custom/example_momentum_plugin.py.template`。
2. 复制并重命名为 `data/models/custom/example_momentum_plugin.py`（使用真实特征 `ret_5d`、`ret_20d`、`realized_vol_20`）。
3. 再次执行 `POST /api/v1/ml/plugins/scan` 完成纯静态 AST 审计（此时 `audit_status="verified"`，`trust_status="untrusted"`）。
4. 显式审批固定 `SHA-256`：`POST /api/v1/ml/plugins/example_momentum_plugin/trust`（停用使用 `POST /api/v1/ml/plugins/example_momentum_plugin/disable`）。
5. 沙箱自检：`POST /api/v1/ml/plugins/example_momentum_plugin/self-test`（单次读盘字节流复用校验 `SHA-256`、AST 与沙箱执行，消除 TOCTOU）。
6. 选中 `custom:example_momentum_plugin` 参加单训或 `WalkForwardArena` 公平竞技场。

> **本地实测验证提示**：在干净环境中，可使用 `tests/unit/test_models_registry_and_training.py` 与 `tests/security/test_sec_v0111_hardening.py` 对上述模板插件的 AST 静态审计、零信任审批及沙箱执行进行端到端验证。

---

## 四、ONNX 深度学习推理包规范（`PatchTST` / `NLinear` / `GRU`）

MIE 本体不打包 PyTorch/CUDA。外部环境训练导出 `model.onnx + manifest.json` 后放入：

```text
data/models/custom/
└── patchtst_alpha_h5/
    ├── manifest.json
    └── model.onnx
```

### PyTorch 导出示例（外部 GPU 环境执行，全部使用真实 29 维特征名）

```python
import hashlib
import json
import torch
import torch.nn as nn

FEATURE_NAMES = [
    "ret_1d", "ret_5d", "ret_20d",
    "realized_vol_20", "rsi_14_norm", "macd_hist_norm",
]

class TinyGRUForecaster(nn.Module):
    def __init__(self, in_dim: int = 6, hidden: int = 32):
        super().__init__()
        self.gru = nn.GRU(in_dim, hidden, batch_first=True)
        self.head = nn.Linear(hidden, 1)

    def forward(self, x):
        out, _ = self.gru(x)
        return self.head(out[:, -1, :])

model = TinyGRUForecaster().eval()
dummy = torch.randn(1, 20, len(FEATURE_NAMES), dtype=torch.float32)

torch.onnx.export(
    model,
    dummy,
    "model.onnx",
    input_names=["input"],
    output_names=["output"],
    dynamic_axes={"input": {0: "batch"}, "output": {0: "batch"}},
    opset_version=17,
)

sha256_hex = hashlib.sha256(open("model.onnx", "rb").read()).hexdigest()
manifest = {
    "plugin_id": "gru_alpha_h5",
    "display_name": "GRU Sequence Alpha (5D)",
    "version": "1.0.0",
    "author": "Quant Lab",
    "model_file": "model.onnx",
    "sha256": sha256_hex,
    "seq_len": 20,
    "feature_names": FEATURE_NAMES,
    "horizon": 5,
    "supported_horizons": [5],
    "input_name": "input",
    "output_name": "output",
    "output_mode": "regression_return",
    "description": "External PyTorch GRU sequence forecaster exported at opset 17.",
}
with open("manifest.json", "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, indent=2, ensure_ascii=False)
```

### `manifest.json` 核心字段与运行时安装

- `plugin_id`：唯一插件标识（接入名 `custom:<plugin_id>`）
- `model_file`：权重文件名，严禁包含 `..`、斜杠或软链接
- `sha256`：`model.onnx` 精确 64 位小写 SHA-256 摘要（扫描与加载前强制核验）
- `seq_len`：历史时间步长（`1..512`，严格因果切片 `<= T` 对齐）
- `feature_names`：必须属于上表精确 29 维因果特征名列表
- `output_mode`：`regression_return`（收益预测）或 `direction_logits`（多空 Logits 自动折算）

未安装 `onnxruntime` 时扫描接口会返回 `audit_status="runtime_unavailable"`，按需安装轻量 CPU 依赖即可启用：

```powershell
.\.cache\.venv\Scripts\python.exe -m pip install -e ".[onnx]"
```
