# Market Insight Engine (MIE)

> **当前版本：** `0.6.8`（Python `0.6.8` · 前端 `0.6.8`） · **许可证：** [MIT](LICENSE) · **English:** [README.md](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.6.8-brightgreen" alt="Version v0.6.8">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. 项目简介

**Market Insight Engine (MIE)** 是一款本地优先的模块化股票行情采集、向量化技术分析与量化预测评估终端，采用 FastAPI + Polars + DuckDB + SQLite WAL + LightGBM + React 19 技术栈构建。

* **发行版本 (`0.6.8`)**：`0.6.x` 全球多市场与多模型联合压测及绿色便携总发布 — 完成 `0.6.1`–`0.6.7` 全链路健壮性巡检与第三方 `testclient` 废弃告警收敛；新增 6 区域市场 × 日线/分时 × 多模型/集成/插件联合回归压测（`tests/unit/test_release_matrix_068.py`）及 `3 语言 × 2 主题 × 3 分辨率（1600×960 / 2560×1440 / 3840×2160）` 共 18 组合无头 Chrome CDP 零错巡检；完善 [UPGRADE.md](UPGRADE.md) 升级维护指南，加固便携包纯净度校验（零预置 Parquet/权重/数据库且完整包含 `tzdata`/`baostock`/`yfinance`/`xgboost`），重新编译根目录 `MIE_Launcher.exe` 并封版输出 `Market_Insight_Engine_v0.6.8_win64_portable.zip`（含免重编 `.exe` 热改 CSS 与自定义插件实测）。
* **发行版本 (`0.6.7`)**：多模型动态加权集成与自定义模型插件 SDK（Python + ONNX） — 新增 `EnsembleQuantPredictor`（`src/models/predictors/ensemble_predictor.py`、`ensemble_quant_model`），基于 Walk-Forward 样本外 `MAE + Interval Score` 计算稳定非负动态权重并自动剔除退化模型（全退化时安全回退前 2 名 `naive_fallback=True`），融合点估计、归一三态涨跌概率及 Conformal 80%/95% 区间（`ensemble_json_v1`）；落地 `CustomPredictorPlugin` 插件体系（`src/models/plugin_sdk.py`），内置 `PluginASTAuditor` 静态安全审计、超时隔离保护（`MIE_ML_PLUGIN_TIMEOUT_SECONDS=30`）、`GET/POST /api/v1/ml/plugins*` 扫描接口与随仓同步模板 `src/models/templates/example_momentum_plugin.py.template`；新增轻量 `ONNXSequencePredictor`（`src/models/predictors/onnx_predictor.py`，`pyproject.toml` 注册可选 `onnx` 依赖并在未装 `onnxruntime` 时优雅提示 `runtime_unavailable`）及开发者指南 [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)；前端支持预测专窗动态权重占比展示与「自定义插件」扫描校验接入。
* **发行版本 (`0.6.6`)**：内置多家族量化预测模型扩充、分位数区间校准与 Walk-Forward 公平竞技场 — 新增 7 大零 Pickle 内置模型家族（`src/models/predictors/`：`lightgbm`、`xgboost`、`hist_gbm`、`catboost` 缺失优雅降级、`ridge`、`elasticnet_vol` 因果波动率缩放弹性网、`ets_arima` 经典统计基线）；落地随因果波动率自适应缩放的 80%/95% 分位数校准层 `ConformalIntervalCalibrator`（`src/models/calibration/conformal.py`）与 Winkler Interval Score；实现绝对同口径 `WalkForwardArena`（`src/models/arena.py`，强制校验 `oos_dates_hash` 与 `gap >= horizon`、计算 `MAE`/`RMSE`/`IC`/`DirAcc`/`Macro-F1`/`PICP 80%/95%`、SQLite Schema V7 `ml_arena_runs` 与 `/api/v1/ml/arena/{run,leaderboard,export}`）；前端实现预测专窗交互式竞技榜（Rank #1 主题辅色高亮 + 一键切换主图 80%/95% 双层扇形带）与多模型报告导出。
* **发行版本 (`0.6.5`)**：统一防泄露量化特征工程管线与本地训练任务调度 / 模型注册表 — 落地基于 `MarketDatasetReader.read_panel()` 与 Polars 向量化算子的 5 大类 29 维严格因果特征工厂 `QuantFeaturePipeline`（`src/models/feature_pipeline.py`、`FEATURE_SCHEMA_VERSION = "0.6.5.v1"`，自动对齐 `MarketProfile` 基准且缺失时中性 `0.0` 降级）与 `LeakageGuard`（前向截断一致 `< 1e-12`、纯净切分 `gap >= horizon`、折内独立缩放）；升级 SQLite WAL 至 Schema V6（扩充 `model_registry` 与持久化 `ml_training_tasks`）；实现单并发异步调度中心 `TrainingTaskManager`（`src/models/training_manager.py`、5 阶段遥测、可协作取消并清理临时目录、`data/models/` 零 Pickle + SHA-256 校验落盘）；开放 `/api/v1/ml/*` 全生命周期接口并打通推理优先加载默认注册模型；新增 `PredictionPanelCard`「训练管理」入口与双主题 `ModelTrainingModal` 弹窗。
* **发行版本 (`0.6.4`)**：分时级分钟 K 线实盘引擎（`1m`/`5m`/`15m`/`30m`/`60m`）、HDD 滑动热区存储与 8,000 条名录截断 Bug 根治 — 新增独立分时滑动热区 `IntradayHotStore`（`data/parquet/intraday/{timeframe}/{symbol}.parquet`，ZSTD 单文件与交易日滑动窗口 `30` 天 / `1m` `5` 天、LRU 上限 `50` 标的 / `256` MB、经 `SequentialWriteQueue` 序列化写盘与 `POST /api/v1/storage/intraday/prune` 清理）；打通海外 `YahooFinanceProvider` 与 A 股 `BaoStockProvider` -> `AKShareProvider`（新浪 `stock_zh_a_minute` 优先、东财熔断保护）分时实盘采集及按交易所本地交易日重置的 Polars 向量化 VWAP；升级 `ChartWorkspace` 交互式分时下拉选择器、可开关 VWAP 均价曲线、`YYYY-MM-DD HH:MM` 交易所本地时间戳与按需拉取；并通过 SQLite 聚合统计 `GET /api/v1/market/securities/counts` 与按区域分片加载彻底根治 8,000 条名录截断问题。
* **发行版本 (`0.6.3`)**：台/日/韩实盘全面开放、6 币种参考汇率折算、美台全量交易所名录同步与任意代码在线检索 — 在 `MarketProfile` 与 `YahooFinanceProvider`（支持 `.TW`/`.TWO`、`.T`、`.KS`/`.KQ` 及 `TWII.TW`/`N225.JP`/`TOPX.JP`/`KS11.KR`/`KQ11.KR`）全面开放台/日/韩实盘并解锁 `DataUpdateDialog` 6 大区域；将 `global_catalog_seed.json.gz` 扩充至 167 只（含 `ANT.US` Anthropic、`SPY`/`QQQ` 与台/日/韩核心蓝筹）；新增 `POST /api/v1/market/securities/sync-catalog`（US 对接 NASDAQ Trader/SEC EDGAR、TW 对接 TWSE/TPEx）及 `GET /securities/resolve`、`POST /securities/register` 任意全球标的在线检索入库；实现 4 级容灾 6 币种 `FxRateService`（`Yahoo -> open.er-api.com -> 本地缓存 -> 静态离线兜底`，`GET /api/v1/market/fx/rates`）与报价悬停折算卡片，并彻底修复 K 线 Tooltip 假阳线涨跌着色 Bug。
* **发行版本 (`0.6.2`)**：港美股实盘通道、顶栏 6 大全球指数联调与东财限流异源容灾 — 补全 `.cache\.venv` `baostock` 与 `yfinance` 依赖，新增 `YahooFinanceProvider`（`src/acquisition/providers/yahoo_provider.py`，港美股/指数双向无损映射、前复权 `auto_adjust`、指数退避与代理透传），落地东方财富 `push2` 进程级 `300s` 熔断器（`MIE_ACQ_EM_COOLDOWN_SECONDS`）与新浪异源降级（`stock_zh_index_daily` / `stock_hk_daily` / `stock_us_daily`），开放 `HK` / `US` 实盘与内置 94 只港美中概核心种子（`src/acquisition/data/global_catalog_seed.json.gz`），实现顶栏 6 全球指数批量汇总与自定义持久化（`/api/v1/market/indices/summary`、`indices/config`），并根治脏指数跳过、`FAILED` 终态误判与任务「未知错误」显示。
* **发行版本 (`0.6.1`)**：全球市场基础设施底座与指数/个股串线 Bug 根治 — 新增不可变 6 大区域 `MarketProfile` 注册表（`CN`/`HK`/`US`/`TW`/`JP`/`KR`、`ZoneInfo` 夏令时自适应交易日换算及严格按实际上市地归类 `src/core/market_profile.py`），SQLite WAL 元数据无损升级至 Schema V5（新增 `region` / `exchange` 字段与复合索引 `idx_securities_region_symbol`，自动回填 V4 存量币种与交易所），扩展 `/api/v1/market/profiles`、`/securities?region=...` 多区域查询及 `/quote`/`/bars` 时区/币种/交易日元数据，并彻底修复 `000001.SH`（上证指数）误路由至 `000001.SZ`（平安银行 `12.02`）的采集与存储串线 Bug 及 < 500 指数合理性自检防线。
* **发行版本 (`0.5.7`)**：`0.5.x` 收官封版与分时 K 线底层契约预留 — 完善 `Timeframe.is_intraday()` / `INTRADAY_TIMEFRAMES`（`5m` / `15m` / `30m` / `60m`）及 `YYYY-MM-DD HH:MM:SS` 时间戳解析，新增机械硬盘友好的滚动分时目录契约（`data/parquet/intraday/`、`MIE_STORAGE_INTRADAY_RETENTION_DAYS=30`、`MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY=true`、`prune_expired_intraday()` 与 `/api/v1/system/storage/stats` `intraday` 摘要）、主图 `分时 / 分時 / Min` 预留位、`3 语言 × 2 主题 × 3 分辨率` 全矩阵回归及 `v0.5.7` 绿色便携包封版。
* **发行版本 (`0.5.6`)**：扩容版「更新行情」数据中心弹窗（`min(82rem, 92vw)` 宽屏弹窗 + `33% : 67%` 左右栏占比与左栏零纵向滚动条 + 顶部「采集任务监视器 / 外部行情数据源设置」高对比入口）、6 大上市地国家/区域筛选栏（严格按证券实际上市交易所归属 `中国内地 CN` 实盘与 `中国香港 HK / 中国台湾 TW / 日本 JP / 韩国 KR / 美国 US` 及 `0.6.x` 开放提示条，中概美股归属美国），以及基于 `GET /api/v1/acquisition/pools` 与 `PreflightResponse.resolved_symbols` 的单一数据源选股状态机，彻底根治手选个股与预设池切换时勾选及计数不同步问题。
* **发行版本 (`0.5.5`)**：顶栏 6 指数均分架构与轻量简繁英三语国际化 — 顶栏中部重构为 `repeat(6, minmax(0, 1fr))` 等宽 6 指数网格（`000001.SH` / `399001.SZ` / `000300.SH` / `399006.SZ` / `HSI.HK` 及预留 `SPX.US` `—`），红涨绿跌开关移至搜索栏左侧，当前标的 + 自选星标 + K 线周期 + 复权选择器优雅下迁至主图头部；左侧新增 `简` / `繁` / `EN` 分段语言切换器并落地零第三方依赖 `web/src/i18n/` 三语词典体系（持久化 `localStorage['mie.lang']` 并同步 `<html lang>` 与页面标题）。
* **发行版本 (`0.5.4`)**：机械硬盘 I/O 深度优化 — 新增线程安全 `30s` 内存短缓存与严格写入即失效（`src/storage/read_cache.py`），覆盖历史采集任务列表与系统/存储概览实现 `< 5ms` 二次命中；`TaskDrawer` 与 `SystemStatusModal` 严格隔离 `isLoading` 与 `hasLoaded && empty` 状态并补充骨架占位行，彻底根治慢速磁盘下误报「暂无任务 / 暂无数据」；落地 `250ms` 延迟阈值与 `280ms` 最短展示防闪烁自适应智能进度条（`useDelayedLoading` + `SmartProgressBar`，暗色荧光绿 / 亮色爱马仕橙）。
* **发行版本 (`0.5.3`)**：毫秒级启停体验与预测体验收口 — 进程启动 `<200ms` 即弹纯黑 `#000000` Splash 加载窗并后台并发唤醒引擎；关闭按钮 `0ms` 瞬时隐窗、后台静默停服/落盘/释放端口；补齐 `WS_MINIMIZEBOX | WS_SYSMENU` 恢复 Windows 任务栏点击最小化/还原，并增加左上角 `120ms` 轻量收缩动效；历史 K 线不足降级单行 `WARNING`、前端 `<95` 根跳过自动预测、预测限流与防连点冷却统一缩短至 `1 秒`。
* **发行版本 (`0.5.2`)**：核心信息架构重塑 — 顶栏去除 `"Market Insight"` 字样并整体左移预留多指数扩展空间；主图右侧合并为等高单卡 `PredictionPanelCard` 预测专窗（融合环形概率、大号预期涨跌与目标价、置信区间、样本外评估、特征归因、公平对比与导出）；右下角 `InsightDock` 精简为 4 项（`01 广度与轮动` ～ `04 数据治理`）；左侧栏极致精简为 3 大独立页面（`数据分析与预测`、`实时新闻` 规划占位页、`运行日志`），任务监控与数据源设置迁入「更新行情」弹窗；左下角纯收藏空态（「您暂未特别关注」）与零数据冷启动引导。
* **发行版本 (`0.5.1`)**：纯哑光高对比度双主题（纯黑 `#000000` + 纯白字 `#FFFFFF` + 荧光绿 `#C8F135` / 道林纸白 `#F7F5F0` + 纯黑字 `#000000` + 爱马仕橙 `#E86A24`）、大号清晰排版与统一离线简繁英字体栈、饱满版黑绿 K 线图标与同步重编根目录 `MIE_Launcher.exe`、左上角常显彩色红绿灯与图标、移除底栏技术栈与侧栏 `ME` 徽标去噪，以及克制切页微动效（大页 `180ms` 上浮淡入 / 子模块 `140ms` 淡入）。
* **发行版本 (`0.4.7`)**：`0.4.x` 最终体验收口版 — 内置压缩离线全市场 A 股基础名录（`src/acquisition/data/`，5,580+ 只含真实中文原名/拼音/行业）、轻量 `stock_info_a_code_name()` 优先与 BaoStock 降级实时刷新、`DataUpdateDialog` 60fps 虚拟滚动 +「刷新名录」、SQLite `name == symbol` 历史占位自动修复与防覆盖写入；以及 Windows 任务栏独立图标（`AppUserModelID` + `WM_SETICON`）、全项目彻底取消本地 API Token 认证即开即用、全链路 `CREATE_NO_WINDOW` 消除终端黑框闪烁与根目录 `MIE_Launcher.exe` 同步重编。
* **合规声明**：所有技术指标、预测点估计、区间置信度与样本外评估仅用于量化工程与学术回测研究，不构成任何投资或买卖建议。

## 2. 终端界面预览 (`v0.6.8`)

| 深石板暗色终端 (`terminal-dark.png`) | 暖纸亮色终端 (`terminal-light.png`) |
| :---: | :---: |
| ![Dark Terminal](docs/assets/screenshots/terminal-dark.png) | ![Light Terminal](docs/assets/screenshots/terminal-light.png) |

| 数据源与网络代理设置 (`provider-settings.png`) | 采集任务实时进度抽屉 (`task-progress.png`) |
| :---: | :---: |
| ![Provider Settings](docs/assets/screenshots/provider-settings.png) | ![Task Monitor](docs/assets/screenshots/task-progress.png) |

## 3. 核心特性

* **Mossbeam 双主题与双栏更新终端 (`web/`)**：React 19 + TypeScript + Vite 8 架构，外部 CSP 合规 `theme-init.js`、全局 `ErrorBoundary`、中文友好错误映射层、双栏式 `DataUpdateDialog`（左栏无滚动条整合 `ALL 全历史` / `智能增量补齐` / 快捷回溯窗 / 标的池与实时 Preflight；右栏约 `5.5` 行滚动与多维搜索 + `#C8F135` 复选框）、增强 `TaskDrawer`（暂停 / 断点续传 / 仅重试失败标的 / `symbols_per_minute`）、以及高 DPI Canvas K 线 + 80%/95% 预测不确定性扇形区间。
* **多源双轨采集与多维搜索 (`src/acquisition/`)**：治理级多源通道路由（`AKShareProvider` + `BaoStockProvider`）与可调并发/QPS/最小间隔防封策略、`ALL` 近期增量快通道快照 + `all_history`（按 `listed_date`）历史冷启动慢通道、`BarNormalizer` 单次换算防重复、代码/中文名/英文名/拼音首字母/行业五维模糊检索、SQLite V3 断点续传 + SSE 实时速率与失败明细、SSRF 防护连通性测试、多市场调度器与 2021–2027 交易日历。
* **热冷分层复合本地存储 (`src/storage/`)**：64 分桶 ZSTD 热冷分层 Parquet + 有界顺序写盘队列 + 只读沙盒化 DuckDB OLAP 查询 + SQLite WAL 元数据（`schema_migrations` V1/V2/V3、`acquisition_checkpoints`、`watchlist`、`prediction_tasks`、`sector_constituents`、`trading_calendar` 与审计日志）。
* **向量化技术分析 (`src/analysis/`)**：Polars 加速 `MA`/`EMA`/`MACD`/`RSI`/`KDJ`/`BOLL`/`ATR`、市场宽度、动态 SQLite 板块强弱统计、相对表现（Alpha/Beta/相关性）、前/后复权计算与防公式注入 CSV/JSON/Markdown 导出。
* **插件化预测框架与 1 秒防连点保护 (`src/models/`)**：`BasePredictor` 契约与 `mie.predictors` 入口点扩展机制，内置 `NaiveBaselinePredictor`、`MovingAverageLinearPredictor`、`LightGBMPredictor` 与 `TemplateMomentumPredictor`，无 Pickle 纯 JSON + SHA-256 完整性校验、`FeaturePipeline` 防前瞻归一化、SQLite 持久化 `prediction_tasks` 及统一 1 秒预测冷却限流 (`rate_limit_prediction`)。
* **统一 `.cache/` 与一键清理 (`scripts/clean_cache.py`)**：虚拟环境、测试/检查缓存、日志与运行时临时 Token 全部收口到 `.cache/`，清理脚本自动保护 `data/` 与 `web/node_modules/`。

## 4. 快速开始

### 方式 A：Docker Compose 一键部署

```bash
cp .env.example .env
# 可选：在 .env 中设置 MIE_API_TOKEN（若 8000 端口占用可设置 MIE_HOST_PORT=18080）
docker compose up -d --build
```

容器健康检查通过后访问 `http://127.0.0.1:8000/ui/`。

### 方式 B：本地源码部署

1. **创建 `.cache/.venv`（Python 3.11+）并安装依赖**：
   > 纯净 GitHub 源码仓库不包含本地虚拟环境与前端预编译产物；请将虚拟环境与缓存统一建立在 `.cache/` 下（切勿在项目根目录创建 `.venv/`）。
   ```powershell
   # Windows PowerShell
   python -m venv .cache\.venv
   .\.cache\.venv\Scripts\Activate.ps1
   .\.cache\.venv\Scripts\python.exe -m pip install -e ".[dev,desktop]"
   Copy-Item .env.example .env
   ```
   ```bash
   # Linux / macOS
   python3 -m venv .cache/.venv
   source .cache/.venv/bin/activate
   .cache/.venv/bin/python -m pip install -e ".[dev]"
   cp .env.example .env
   ```

2. **安装前端依赖并构建静态产物 (`web/dist/`)**：
   ```bash
   cd web
   npm install
   npm run build
   cd ..
   ```

3. **启动桌面端、本地 Web 服务或按需编译桌面启动器**：
   ```powershell
   # 直接通过 .cache\.venv 运行桌面端窗口：
   .\.cache\.venv\Scripts\python.exe -m desktop.launcher
   # 激活虚拟环境后也可运行：mie-desktop
   # 纯 Web 嵌入模式或桌面端快速自检：
   .\.cache\.venv\Scripts\python.exe -m desktop.launcher --web-only
   .\.cache\.venv\Scripts\python.exe -m desktop.launcher --self-test

   # 按需编译根目录 MIE_Launcher.exe，或一键构建绿色便携发行包：
   .\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --launcher-only
   .\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --skip-frontend-build

   # 或直接启动 FastAPI 服务（需先完成步骤 2 构建 web/dist/）
   .\.cache\.venv\Scripts\python.exe -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   ```
   ```bash
   # Linux / macOS（或已激活 .cache/.venv）
   .cache/.venv/bin/python -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   # 激活虚拟环境后也可运行：mie-api
   ```
   - Web 终端：`http://127.0.0.1:8000/ui/`（浏览器可通过 `?desktop=1` 预览桌面窗体控制栏）
   - 健康检查：`http://127.0.0.1:8000/api/v1/system/health`
   - OpenAPI 文档（仅 `development`）：`http://127.0.0.1:8000/docs`
   - 独立采集 CLI：`.cache/.venv/Scripts/python.exe -m acquisition.cli health`（或 `mie-acquire health`）

## 5. 工程架构与目录结构

```text
Market_Insight_Engine/
├── .github/                  # GitHub Actions CI (`ci.yml`) 与 Tag 自动发版 (`release.yml`)
├── config/                   # Pydantic Settings (`MIE_*` 含 `MIE_ACQ_*`)、脱敏日志与 `custom_theme.css`
├── desktop/                  # Apple 风格无边框桌面壳、AppUserModelID/WM_SETICON 图标、自检与极薄引导器
├── docs/assets/screenshots/  # 终端 UI 实机截图
├── scripts/                  # `build_portable_release.py`、`clean_cache.py` 与 `benchmark_hdd_storage.py`
├── src/                      # Python 后端源码（标准 src-layout）
│   ├── acquisition/          # AKShare/BaoStock/YahooFinance 多源适配器、CN+全球离线名录种子 (`global_catalog_seed.json.gz`) 与任务调度器
│   ├── analysis/             # Polars 技术指标、市场宽度、动态板块、重采样与复权
│   ├── api/                  # FastAPI 工厂 (`api.app:create_app`)、CSRF 来源校验、限流与 `/api/v1/*`（含 `/ml/*`）
│   ├── core/                 # 领域实体、25 错误码、抽象接口、实时日志流、安全工具、市场轮廓、fx_service 与版本号 (`0.6.8`)
│   ├── models/               # 因果特征管线 (`0.6.5.v1`)、多家族预测器、动态集成、插件 SDK/ONNX 适配器、分位数校准层与 Walk-Forward 竞技场
│   ├── quality/              # 质量校验器与 2021-2027 分市场动态交易日历
│   └── storage/              # 热冷分层 ZSTD Parquet + DuckDB + SQLite WAL (V1–V7) 复合存储引擎
├── tests/                    # 精简核心离线单元测试与安全回归测试套件
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest 前端源码
├── .dockerignore             # 容器构建上下文极简过滤规则
├── .env.example              # 环境变量配置模板
├── .gitattributes            # 跨平台换行符规范
├── .gitignore                # Git 忽略规则（自动排除 `.cache/`、`web/node_modules/`、`web/dist/`、`data/`、`logs/`、`*.exe`）
├── Dockerfile                # Node 22 + Python 3.11-slim 多阶段生产镜像
├── docker-compose.yml        # 一键容器化编排 (`market-insight-engine:0.6.8`)
├── LICENSE                   # MIT 开源许可证
├── MANIFEST.in               # 源码分发打包包含规则
├── pyproject.toml            # 包元数据 (`0.6.8`)、Ruff/Mypy/Pytest 配置
├── README.md                 # 英文主文档
├── README_CN.md              # 中文主文档（本文件）
└── UPGRADE.md                # 原地升级（`0.5.7 -> 0.6.8`）与热维护指南
```

## 6. 配置参数清单

`config/settings.py` 按「进程环境变量 > `.env` > 代码默认值」读取配置（统一前缀 `MIE_`），完整模板见 [`.env.example`](.env.example)：

| 环境变量 | 类型 | 默认值 | 敏感性 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `MIE_ENV` | `Literal` | `development` | 否 | 运行环境（`development` / `test` / `production`；未知值按 `unknown` 严格隔离） |
| `MIE_LOG_LEVEL` | `Literal` | `INFO` | 否 | 日志级别（`DEBUG` / `INFO` / `WARNING` / `ERROR`） |
| `MIE_ALLOW_MOCK_DATA` | `bool` | `false` | 否 | 仅在 `development`/`test` 允许模拟数据；`production`/`unknown` 强制为 `false` |
| `MIE_HOST` | `str` | `127.0.0.1` | 否 | API 绑定地址（本地推荐 `127.0.0.1`，容器设为 `0.0.0.0`） |
| `MIE_PORT` | `int` | `8000` | 否 | API 监听端口（`1024`–`65535`） |
| `MIE_ALLOWED_HOSTS` | `list[str]` | `["127.0.0.1","localhost","testserver"]` | 否 | TrustedHost 白名单 |
| `MIE_CORS_ORIGINS` | `list[str]` | `["http://localhost:5173", ...]` | 否 | CORS 允许来源 |
| `MIE_TRUSTED_PROXIES` | `list[str]` | `[]` | 否 | 受信任的反向代理 IP（用于右侧可信 `X-Forwarded-For` 解析） |
| `MIE_API_TOKEN` | `SecretStr` | *（保留）* | **是** | 兼容性预留配置项（`0.4.7` 起本地桌面与 Web 端采用零令牌直接访问） |
| `MIE_AUTH_REQUIRE_FOR_READS` | `bool` | `false` | 否 | 兼容性预留开关（`0.4.7` 本地模式默认开放只读与业务操作） |
| `MIE_RATE_LIMIT_ENABLED` | `bool` | `true` | 否 | 启用滑动窗口 HTTP 限流 |
| `MIE_RATE_LIMIT_WINDOW_SECONDS` | `int` | `60` | 否 | 限流时间窗口秒数（`1`–`3600`） |
| `MIE_RATE_LIMIT_READ_MAX` | `int` | `120` | 否 | 窗口内读操作上限 |
| `MIE_RATE_LIMIT_HEAVY_MAX` | `int` | `20` | 否 | 窗口内重型分析请求上限 |
| `MIE_RATE_LIMIT_WRITE_MAX` | `int` | `10` | 否 | 窗口内写操作请求上限 |
| `MIE_RATE_LIMIT_AUTH_FAIL_MAX` | `int` | `10` | 否 | 鉴权失败锁定阈值 |
| `MIE_RATE_LIMIT_PREDICTION_COOLDOWN_SECONDS` | `int` | `1` | 否 | 所有模型预测、训练与对比计算接口共享的单客户统一冷却时间（`1`–`3600` 秒） |
| `MIE_MAX_TASK_SYMBOLS` | `int` | `100` | 否 | 单次采集任务最大股票数（`1`–`500`） |
| `MIE_MAX_HISTORY_RANGE_DAYS` | `int` | `7300` | 否 | 单次查询/任务最大跨度天数（`1`–`10950`） |
| `MIE_MAX_BARS_LIMIT` | `int` | `5000` | 否 | 单次返回 K 线最大条数（`1`–`10000`） |
| `MIE_MAX_BREADTH_SYMBOLS` | `int` | `5000` | 否 | 市场宽度分析最大标的数（`1`–`10000`） |
| `MIE_DATA_ROOT` | `Path` | `./data` | 否 | 持久化数据根目录 |
| `MIE_CACHE_ROOT` | `Path` | `./.cache` | 否 | 统一可重建缓存、日志与运行时根目录 |
| `MIE_META_DB_PATH` | `Path \| None` | *(留空)* | 否 | 自定义 SQLite 元数据库路径（默认 `${MIE_DATA_ROOT}/meta.db`） |
| `MIE_STORAGE_IO_PROFILE` | `Literal` | `auto` | 否 | 存储 I/O 档位（`hdd` / `ssd` / `auto`，默认自动识别并优先保护机械硬盘） |
| `MIE_STORAGE_DISK_QUOTA_GB` | `float` | `20.0` | 否 | 本地存储空间软上限阈值（GB） |
| `MIE_STORAGE_HOT_RETENTION_DAYS` | `int` | `30` | 否 | 热区增量 Parquet 保留天数（`1`–`3650`） |
| `MIE_STORAGE_INTRADAY_RETENTION_DAYS` | `int` | `30` | 否 | 分时滚动热区 Parquet 保留天数（`1`–`365`） |
| `MIE_STORAGE_INTRADAY_1M_RETENTION_DAYS` | `int` | `5` | 否 | 分时 `1m` 高频 K 线保留交易日数（`1`–`30`） |
| `MIE_STORAGE_INTRADAY_MAX_SYMBOLS` | `int` | `50` | 否 | 分时滑动热区 LRU 最大保留标的数量（`1`–`500`） |
| `MIE_STORAGE_INTRADAY_MAX_TOTAL_MB` | `int` | `256` | 否 | 分时滑动热区磁盘总占用软上限 MB（`16`–`4096`） |
| `MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY` | `bool` | `true` | 否 | 强制分时周期仅单股按需拉取（`0.6.4+` 现网生效） |
| `MIE_STORAGE_COLD_BUCKET_COUNT` | `int` | `64` | 否 | 冷区确定性哈希分桶数量（`16`–`128`） |
| `MIE_STORAGE_SQLITE_CACHE_MB` | `int` | `64` | 否 | SQLite 内存页缓存大小（MB，`4`–`2048`） |
| `MIE_STORAGE_BATCH_COMMIT_SIZE` | `int` | `50` | 否 | 顺序写盘队列单批最大聚合标的数量（`1`–`1000`） |
| `MIE_STORAGE_BATCH_FLUSH_SECONDS` | `float` | `2.0` | 否 | 顺序写盘队列最大刷盘等待秒数（`0.1`–`60.0`） |
| `MIE_STORAGE_WRITE_QUEUE_MAX_SIZE` | `int` | `512` | 否 | 有界顺序写盘队列最大容量（背压保护，`8`–`10000`） |
| `MIE_STORAGE_COMPACTION_COMPRESSION` | `Literal` | `zstd` | 否 | 热冷分层 Parquet 与 Compaction 压缩算法 |
| `MIE_ACQ_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | 否 | 增量极速通道多数据源优先级链路 |
| `MIE_ACQ_HISTORY_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | 否 | 全历史冷启动慢通道数据源优先级链路 |
| `MIE_ACQ_FETCH_CONCURRENCY` | `int` | `4` | 否 | 采集任务最大并发协程数（`1`–`32`） |
| `MIE_ACQ_PROVIDER_QPS` | `float` | `2.0` | 否 | 单数据源全局 QPS 限流上限（`0.1`–`50.0`） |
| `MIE_ACQ_MIN_REQUEST_INTERVAL_SECONDS` | `float` | `0.25` | 否 | 单数据源最小请求间隔秒数（`0.0`–`30.0`） |
| `MIE_ACQ_MAX_RETRIES` | `int` | `3` | 否 | 单次拉取触发故障转移前的最大重试次数（`0`–`10`） |
| `MIE_ACQ_REQUEST_TIMEOUT_SECONDS` | `float` | `15.0` | 否 | 单次数据接口请求超时秒数（`1.0`–`120.0`） |
| `MIE_ACQ_BATCH_WRITE_LIMIT` | `int` | `500` | 否 | 极速快照批写每块最大 K 线条数上限（`1`–`10000`） |
| `MIE_ACQ_MAX_BACKFILL_YEARS` | `int` | `20` | 否 | 全历史冷启动回填最大追溯年数（`1`–`50`） |
| `MIE_ACQ_EM_COOLDOWN_SECONDS` | `float` | `300.0` | 否 | 东方财富 `push2` 进程级限流熔断冷却秒数（`0.0`–`3600.0`） |
| `MIE_PROXY_URL` | `str \| None` | *（留空）* | 否 | 可选外部行情代理地址（如 `http://127.0.0.1:7890`） |
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | 否 | 内存缓存最大条目数 |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | 否 | 缓存过期时间（秒） |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | 否 | 通用线程池大小建议 |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | 否 | 模型训练与评估并发数上限（`1`–`8`） |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | 否 | 预测任务卸载超时秒数（`5.0`–`600.0`） |
| `MIE_ML_MAX_CONCURRENT_TRAINING` | `int` | `1` | 否 | 本地模型训练调度器并发任务上限（`1`–`4`） |
| `MIE_ML_PLUGIN_TIMEOUT_SECONDS` | `int` | `30` | 否 | 自定义 Python 插件执行超时保护秒数（`1`–`300`） |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | 否 | CPU 调度保护阈值（`10.0`–`100.0`） |
| `MIE_ENABLE_GPU` | `bool` | `false` | 否 | GPU 算力加速开关 |

## 7. 质量验证与测试

```powershell
# Windows PowerShell（使用 `.cache\.venv`）
.\.cache\.venv\Scripts\python.exe -m pytest tests/ -m "not live" --no-cov
.\.cache\.venv\Scripts\python.exe -m ruff check src desktop tests config scripts
.\.cache\.venv\Scripts\python.exe -m mypy src desktop
.\.cache\.venv\Scripts\python.exe -m desktop.launcher --self-test

# 前端类型检查、Vitest 单元测试与生产环境构建
Set-Location web; npx tsc --noEmit; npm run test; npm run build; Set-Location ..
```

```bash
# Linux / macOS（在 `.cache/.venv` 下执行）
.cache/.venv/bin/python -m pytest tests/ -m "not live" --no-cov
.cache/.venv/bin/python -m ruff check src desktop tests config scripts
.cache/.venv/bin/python -m mypy src desktop
cd web && npx tsc --noEmit && npm run test && npm run build
```

## 8. 开源许可

本项目采用 **MIT 许可证** — 详见 [LICENSE](LICENSE)。
