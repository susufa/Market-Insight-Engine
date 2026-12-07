# Market Insight Engine 自定义量化模型插件 SDK 开发指南（`v0.7.7`）

> 适用版本：`Market Insight Engine >= 0.6.8`（已针对 **`v0.7.7`** 完成校对）  
> 插件扫描根目录：`data/models/custom/`  
> 示例模板：`src/models/templates/example_momentum_plugin.py.template`（启动或扫描时自动同步至 `data/models/custom/example_momentum_plugin.py.template`）

---

## 一、架构概览与安全防线

为了在不引入 PyTorch/TensorFlow 等重型训练框架的前提下支持高度定制的因子模型与外部深度学习模型，MIE `0.6.7` 提供两条零耦合扩展通道，且**共享统一防泄露管线、Conformal 80%/95% 区间校准与 Walk-Forward 公平竞技场**：

1. **Python SDK 插件（`python_sdk`）**：在本地编写单个 `.py` 文件继承 `CustomPredictorPlugin`，放入 `data/models/custom/<plugin_name>.py` 即可被自动发现。
2. **ONNX 序列推理包（`onnx_runtime`）**：在外部 GPU 环境训练 `PatchTST` / `NLinear` / `GRU` 等深度时序网络后导出 `model.onnx + manifest.json`，放入 `data/models/custom/<model_dir>/` 即可通过 CPU `onnxruntime` 低开销推理接入。

### 安全机制三道防线
- **AST 静态安全审计（`PluginASTAuditor`）**：导入前使用 `ast.parse()` 静态检查语法树，严禁破坏/逃逸操作，任何违规插件将标记 `rejected` 并给出精确行号与拦截原因，绝不执行。
- **零 Pickle 安全序列化（`custom_python_v1` / `onnx_runtime_v1`）**：插件训练状态仅以纯 JSON 落盘并附带 `SHA-256` 校验；加载前强制二次 AST 复核与文件指纹比对。
- **超时与异常隔离（`MIE_ML_PLUGIN_TIMEOUT_SECONDS=30`）**：每次 `metadata()` / `fit()` / `predict()` 调用均在受控超时隔离边界内运行，防止死循环或异常拖垮主进程。

---

## 二、Python SDK 开发规范（`CustomPredictorPlugin`）

### 1. 协议与数据契约

从 `models.plugin_sdk` 导入抽象基类与数据结构：

```python
from models.plugin_sdk import (
    CustomPredictorPlugin,
    PluginMetadata,
    PluginPrediction,
)
```

必须实现的三个方法：

| 方法签名 | 职责 | 因果 / 防泄露约定 |
| :--- | :--- | :--- |
| `metadata(self) -> PluginMetadata` | 返回唯一 `plugin_id`、名称、版本、`supported_horizons` 与描述 | `plugin_id` 仅允许字母/数字/`_`/`-`，2–48 位 |
| `fit(self, panel_df, horizon: int) -> dict \| None` | 严格使用当前折训练切片（`<= T`）拟合参数 | 输入含 `29` 维因果特征及 `forward_return` 目标列；**返回值需可 JSON 序列化**并建议调用 `self.load_state(state)` |
| `predict(self, panel_df, horizon: int) -> PluginPrediction \| dict` | 对 `panel_df` 执行推理并返回预测分布 | 输入仅包含 `<= T` 特征列（**不含** `forward_return`）；推荐同时返回 `point_estimate` 与 `predictions`（长度等于 `len(panel_df)` 的浮点列表） |

> 系统自带 29 维严格因果特征包含：`ret_1d`、`ret_3d`、`ret_5d`、`ret_10d`、`ret_20d`、`ret_60d`、`realized_vol_5`、`realized_vol_20`、`realized_vol_60`、`atr_14_norm`、`rsi_14`、`macd_hist_norm`、`kdj_k`、`kdj_d`、`boll_pct_b`、`ma_5_20_spread`、`ma_20_60_spread`、`volume_ratio_5_20`、`amount_z_20`、`rel_ret_5d_vs_bench`、`rel_ret_20d_vs_bench`、`rolling_beta_60`、`market_breadth_adv_ratio` 等。

### 2. AST 安全审计规则（黑名单与白名单）

| 类别 | 明确拦截 / 放行规则 |
| :--- | :--- |
| **高危系统/破坏调用** | 严禁 `os`、`sys`、`subprocess`、`shutil`、`ctypes`、`winreg`、`socket`、`importlib`、`pty`、`fcntl`、`resource`、`builtins` 模块导入；严禁 `eval`、`exec`、`compile`、`__import__`、`open`、`breakpoint` 内建调用；严禁 `system`/`popen`/`remove`/`unlink`/`rmdir`/`removedirs`/`rmtree`/`execv`/`execl`/`execve`/`spawnl`/`spawnv`/`load_library`/`cdll`/`windll` 属性调用 |
| **反射与反序列化逃逸** | 严禁 `pickle`、`marshal`、`shelve`、`dill`、`cloudpickle` 及 `__subclasses__`、`__globals__`、`__builtins__`、`__code__`、`__closure__`、`__import__`、`__loader__` 属性访问 |
| **网络/进程库** | 严禁 `urllib`、`http`、`requests`、`httpx`、`multiprocessing`、`sys` |
| **推荐允许的纯计算依赖** | `numpy`、`polars`、`pandas`、`scipy`、`sklearn`、`lightgbm`、`xgboost`、`math`、`statistics`、`json`、`typing`、`dataclasses`、`models.plugin_sdk` |

### 3. 快速上手：启用内置示例插件

1. 在本地环境（运行一次 `POST /api/v1/ml/plugins/scan` 或打开「模型训练管理」弹窗），系统会自动将权威模板落盘至：  
   `data/models/custom/example_momentum_plugin.py.template`
2. 复制并去掉 `.template` 后缀为 `data/models/custom/example_momentum_plugin.py`。
3. 点击弹窗右上角 **「一键扫描校验」**，状态变为 `校验通过 (Verified)`。
4. 点击 **「选入单训」** 或 **「+ 加入竞技」**，即可使用 `custom:example_momentum_plugin` 与内置模型及动态集成 `ensemble_quant_model` 同口径参加 Walk-Forward 公平竞技场！

---

## 三、ONNX 深度学习推理包规范（`PatchTST` / `NLinear` / `GRU`）

MIE 本体不打包 PyTorch/CUDA（严控绿色便携包体积）。您可以在外部 GPU 服务器使用 PyTorch 训练任意序列网络并导出标准 ONNX 权重，通过轻量 CPU `onnxruntime` 在本地低功耗运行。

### 1. 目录结构

```text
data/models/custom/
└── patchtst_alpha_h5/
    ├── manifest.json
    └── model.onnx
```

### 2. PyTorch 导出示例（外部 GPU 环境执行）

以输入形状 `(batch, seq_len=20, n_features=6)`、预测 5 日未来收益标量输出 `(batch, 1)` 的 `GRU` / `PatchTST` 为例：

```python
import hashlib
import json
import torch
import torch.nn as nn

FEATURE_NAMES = [
    "ret_1d", "ret_5d", "ret_20d",
    "realized_vol_20", "rsi_14", "macd_hist_norm",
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

### 3. `manifest.json` 核心字段说明

- `plugin_id`：唯一插件标识（接入名称为 `custom:<plugin_id>`）
- `model_file`：权重文件名，**禁止包含 `..`、斜杠或软链接**
- `sha256`：`model.onnx` 精确 64 位小写 SHA-256 摘要（扫描与加载前强制核验）
- `seq_len`：模型接收的历史时间步长（`1..512`，MIE 自动严格因果切片 `<= T` 对齐）
- `feature_names`：按训练顺序排列的特征名列表，需属于 MIE 29 维因果特征集
- `output_mode`：`regression_return`（直出收益预测）或 `direction_logits`（输出多空分类 Logits 自动折算）

### 4. 可选轻量运行时安装

若本地环境尚未安装 `onnxruntime`，扫描接口会自动标记状态为 `runtime_unavailable` 并安全提示（**不会报错崩溃**）。按需执行单条轻量 CPU 安装即可立即启用：

```powershell
.\.cache\.venv\Scripts\python.exe -m pip install onnxruntime
# 或使用 pyproject 可选分组：
.\.cache\.venv\Scripts\python.exe -m pip install -e ".[onnx]"
```
