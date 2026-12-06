# Market Insight Engine 升级与便携维护指南 (`v0.6.8`)

> 适用范围：从 `0.4.x` / `0.5.7` 原地升级至 **`0.6.8`**（`0.6.x` 阶段总发布版）  
> 核心原则：**极薄启动器（`MIE_Launcher.exe`）+ 外置明文代码与前端静态产物 + 用户数据/主题隔离保留**

---

## 一、`0.5.7 → 0.6.8` 重大升级亮点

1. **全球 6 大市场实盘与跨币种底座（`0.6.1`–`0.6.3`）**
   - 解锁 **CN（中国内地）/ HK（中国香港）/ US（美国）/ TW（中国台湾）/ JP（日本）/ KR（韩国）** 全实盘采集、多时区夏令时自适应交易日计算与全量名录在线同步/搜索（`GET /securities/resolve`、`POST /securities/register`）。
   - 修复 `000001.SH`（上证指数）与 `000001.SZ`（平安银行）跨市场代码碰撞，并修复 K 线 Tooltip 假阳线涨跌着色边界缺陷。
   - 新增顶栏 6 全球指数自由配置与 4 级容灾 6 币种参考汇率卡片（`GET /api/v1/market/fx/rates`）。
2. **分时级分钟 K 线与 HDD 滑动热区引擎（`0.6.4`）**
   - 支持 `1m` / `5m` / `15m` / `30m` / `60m` 实时采集、`YYYY-MM-DD HH:MM` 交易所本地时间气泡与按交易日重置的向量化 VWAP。
   - 独立分时滑动热区 `data/parquet/intraday/` 严格按顺序写盘队列写入，默认 `30` 天（`1m` 为 `5` 天）滚动裁剪与 `50` 标的 / `256 MB` LRU 上限，绝不污染冷区大文件。
3. **29 维防泄露量化引擎、多家族公平竞技场与动态集成（`0.6.5`–`0.6.7`）**
   - 统一 `QuantFeaturePipeline`（`0.6.5.v1`）与 `LeakageGuard`（前向截断不变性 + 纯净隔离开窗 `gap >= horizon`）。
   - 扩充 7 大内置零 Pickle 模型家族（`lightgbm`、`xgboost`、`hist_gbm`、`catboost` 缺失优雅降级、`ridge`、`elasticnet_vol`、`ets_arima`）及 Conformal `80% / 95%` 置信扇形区间校准。
   - 落地同口径 `WalkForwardArena`（强制 `oos_dates_hash` 一致性断言）、动态加权集成 `ensemble_quant_model`（自动剔除劣于 Naive 基线模型）及支持 `AST 静态安全审计 + 超时隔离` 的 `CustomPredictorPlugin` / `ONNXSequencePredictor` 插件生态。

---

## 二、原地升级操作指南（从 `0.5.7` 升级）

### 1. 直接覆盖升级的系统目录与文件
1. 先退出正在运行的 `MIE_Launcher.exe`。
2. 用新版压缩包内的以下目录覆盖旧版目录：
   - `src/`（后端全栈源码）
   - `desktop/`（桌面窗体壳源码）
   - `web/dist/`（编译后前端静态资产）
   - `docs/`（含 `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md`）
   - `README.md`、`README_CN.md`、`UPGRADE.md`
3. **升级 `runtime/` 与根目录 `MIE_Launcher.exe`**：由于 `0.6.x` 新增了 `tzdata`、`baostock`、`yfinance`、`xgboost` 核心生产依赖，请同步覆盖根目录 `MIE_Launcher.exe` 与 `runtime/python-embed/`。

### 2. 务必保留的用户资产与自动迁移保障
- **切勿删除 `data/` 目录**：
  - `data/meta.db` 将在首次启动时由 SQLite 迁移引擎自动执行 **Schema V4 → V7 无损升级**（自动回填 `securities.region/exchange`、创建 V6 `model_registry` / `ml_training_tasks` 与 V7 `ml_arena_runs` 表），历史行情、自选股与任务记录零丢失。
  - `data/parquet/` 存量日线数据 100% 兼容复用。
- **保留个人配色 `config/custom_theme.css`**：可保留个人自定义 CSS 变量覆写文件不变；若升级 `.env`，请对照 `.env.example` 补充 `MIE_ACQ_EM_COOLDOWN_SECONDS=300.0`、`MIE_STORAGE_INTRADAY_*` 与 `MIE_ML_PLUGIN_TIMEOUT_SECONDS=30`。
- **保留 `logs/`**：日常脱敏运行日志与启动自检记录。

---

## 三、免重编 `.exe` 热修改与插件扩展指南

1. **实时修改外观主题**：直接编辑 `config/custom_theme.css` 并保存，刷新页面即生效（`Cache-Control: no-cache`）。
2. **源码小补丁热生效**：直接修改外置 `src/` 或 `desktop/` 内 `.py` 脚本并重启 `MIE_Launcher.exe`，无需重编译 `.exe`。
3. **免重编扩展自定义模型插件（`data/models/custom/`）**：
   - **Python SDK 插件**：参考 `data/models/custom/example_momentum_plugin.py.template` 编写子类并保存为 `.py` 放入 `data/models/custom/`，打开终端「训练管理」点击 **「一键扫描校验」** 即可通过 AST 安全审计并直接参战 Walk-Forward 竞技场。
   - **PyTorch / ONNX 深度学习模型**：外部训练 `PatchTST` / `GRU` 并导出 `model.onnx + manifest.json` 放入 `data/models/custom/<dir>/`（详参 `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md`）。
