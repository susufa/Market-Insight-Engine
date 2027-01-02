# Market Insight Engine (MIE)

> **当前版本：** `0.13.9`（Python `0.13.9` · 前端 `0.13.9` · SQLite Schema `V19`） · **开源协议：** [MIT](LICENSE) · **English:** [README.md](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.13.9-000000?labelColor=C8F135&style=flat-square" alt="Version v0.13.9">
  <img src="https://img.shields.io/badge/Python-3.11%2B-1F2937?style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Node.js-20.19%2B%20%7C%2022%20LTS-339933?style=flat-square" alt="Node.js 20.19+ or 22 LTS">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-20232A?style=flat-square" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-2EE59D?style=flat-square" alt="License MIT">
</p>

## 1. 项目定位与核心设计 (`v0.13.9`)

**Market Insight Engine (MIE) `v0.13.9`** 是一款面向桌面端与本地 Web 工作台的**本地优先（Local-First）、隐私安全、模块化股票行情分析、量化预测、权威新闻 AI 研判与个人私密仓位管理终端**。

工程架构由轻量 Windows 原生桌面壳（`pywebview` / `MIE_Launcher.exe`）、异步 `FastAPI` 引擎与全栈内存可观测性中心（`src/core/metrics.py` + 脱敏诊断包导出）、机械硬盘友好的冷热分层存储（按桶流式压缩 `ZSTD Parquet` + 只读沙盒 `DuckDB` + `SQLite WAL Schema V1–V19`，涵盖 `FTS5` 语义索引、预警规则、审计日志、基本面分位、宏观日历、追加式前向模拟台账与研究运行重放表）、统一 29 维防泄露预测管线与零信任审批子进程真沙箱插件机制、DNS Rebinding IP 固定多活行情源、DPAPI/Keyring 密钥保险库与只读分享模式、免 Key / 密钥双轨直连财经新闻源与主/副双云端大模型容灾网关、纯 `decimal.Decimal` 本地私密仓位账本（支持 `weighted_avg` / `fifo`、历史 NAV/TWR/XIRR 与目标再平衡）、向量化多标的回测实验室与离线 HTML/Markdown/PDF/CSV 研究报告导出器，以及纯哑光高对比双主题 + CVD 色盲友好蓝橙主题（Dark `#4DA6FF`/`#FF9F43` · Light `#0B5CAD`/`#9F3F00`）的 `React 19` 终端共同构成。

* **100% 本地隐私与零遥测**：历史 K 线、SQLite 数据库、第三方 API 密钥及个人账户持仓账本全部仅保存在本机磁盘，内存与磁盘日志及诊断导出包经过 `SecretRedactingFilter` 全链路动态脱敏。
* **严禁通用网页搜索拼凑**：新闻来源严格锁定在官方 RSS/Atom、国内财经直连电报、免 Key `AIHOT` 与白名单财经资讯接口。
* **纯研究与工程用途声明**：所有技术指标、预测点估计、区间置信度、Walk-Forward 榜单、AI 新闻研判及持仓健康简报仅用于量化工程与学术研究，**绝不构成任何投资或买卖建议**。

---

## 2. 实机终端预览 (`v0.13.9`)

| 深石板暗色终端（`#000000` / `#C8F135`） | 暖纸亮色终端（`#F7F5F0` / `#E86A24`） |
| :---: | :---: |
| ![Dark Slate Terminal](docs/assets/readme/dashboard-dark.png) | ![Warm Paper Light Theme](docs/assets/readme/dashboard-light.png) |

| 沉浸式全屏看盘 + 右上角实时自选浮层 | 独立八标签「设置中心」一级页面 |
| :---: | :---: |
| ![Immersive Collapsed Dock and Watchlist Popover](docs/assets/readme/dashboard-immersive-watchlist.png) | ![Standalone 8-Tab Settings Center](docs/assets/readme/settings-providers.png) |

| 实时权威新闻与五维 AI 研判工作台 | 本地私密多币种仓位与集中度风险看板 |
| :---: | :---: |
| ![Authoritative Live News Workspace](docs/assets/readme/news-workspace.png) | ![Private Portfolio Dashboard](docs/assets/readme/portfolio-dashboard.png) |

| 全球 6 市场行情采集与预置股票池弹窗 |
| :---: |
| ![Global Data Acquisition Dialog](docs/assets/readme/data-acquisition-monitor.png) |

---

## 3. 核心能力与全球 6 市场真实通道说明

### 3.1 全球 6 市场覆盖与实盘源路由（`src/acquisition/`、`src/core/`）

| 区域 | 涵盖市场 / 交易所 | 标准后缀规范 | 币种 | 交易所时区 | 离线名录种子与在线名录同步 | 实际行情数据源路由策略 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **CN** | 中国内地（`SSE`、`SZSE`、`BSE`） | `.SH`、`.SZ`、`.BJ` | `CNY` | `Asia/Shanghai` | 内置 **`5,588`** 只 A 股/指数种子（`cn_a_catalog_seed.json.gz`） | `BaoStockProvider` → `AKShareProvider`（东财熔断自动切换新浪）→ `YahooFinanceProvider` |
| **HK** | 中国香港（`HKEX`） | `.HK` | `HKD` | `Asia/Hong_Kong` | 含于 **`167`** 条全球种子 + 支持 **Sina HK / HKEX 官方证券名录 XLSX** 在线全量同步 | `YahooFinanceProvider` ↔ `AKShareProvider`（不走 BaoStock） |
| **US** | 美国（`NYSE`、`NASDAQ`） | `.US`、`.NYSE`、`.NASDAQ`、`.N`、`.O` | `USD` | `America/New_York` | 含于全球种子 + 支持 **NASDAQ Trader / SEC EDGAR** 全量在线同步 | `YahooFinanceProvider` ↔ `AKShareProvider`（不走 BaoStock） |
| **TW** | 中国台湾（`TWSE`、`TPEX`） | `.TW`、`.TWO` | `TWD` | `Asia/Taipei` | 含于全球种子 + 支持 **TWSE / TPEx OpenAPI**（含 `STOCK_DAY_ALL` ETF，剔除权证）在线名录同步 | `YahooFinanceProvider` *（支持 `StooqProvider` 与 `CustomHttpProvider` 故障转移配置）* |
| **JP** | 日本（`TSE`） | `.T`、`.JP` | `JPY` | `Asia/Tokyo` | 含于全球核心种子 + 支持 **JPX 官方 `data_e.xlsx`** 全市场名录同步 | `YahooFinanceProvider` *（支持 `StooqProvider` 与 `CustomHttpProvider` 故障转移配置）* |
| **KR** | 韩国（`KRX`） | `.KS`、`.KQ`、`.KR` | `KRW` | `Asia/Seoul` | 含于全球核心种子 + 支持 **KRX KIND 官方上市公司目录（`.KS` / `.KQ`）**在线同步 | `YahooFinanceProvider` *（支持 `StooqProvider` 与 `CustomHttpProvider` 故障转移配置）* |

* **按需分时 K 线滑窗热区（`IntradayHotStore`）**：支持 `1m`、`5m`、`15m`、`30m`、`60m`、`1h` 单标的按需拉取，落盘于 `data/parquet/intraday/` 并受 LRU 标的数与容量上限保护，支持按交易日重置 Polars VWAP 计算。
* **4 级容灾 reference FX 汇率服务（`FxRateService`）**：支持 `CNY`、`USD`、`HKD`、`TWD`、`JPY`、`KRW` 互转，依次按 Yahoo 现汇 → `open.er-api.com` → 本地磁盘过期缓存（`fx_rates_cache.json`）→ 静态离线兜底表自动降级。

### 3.2 分层存储、向量化技术分析、量化预测与插件生态

* **机械硬盘友好的存储引擎**：64 哈希分桶 `ZSTD` 热冷分层 Parquet + 有界顺序批量异步写盘队列（`WriteQueue`，逐项确认落盘）+ 只读沙盒 `DuckDB` OLAP + `SQLite WAL`（`Schema V1–V19`）+ `write_epoch` 统一失效的 `EpochMaterializedCache` 与 `30s` 读取短缓存（`ShortTTLCache`）。
* **全栈可观测性、安全防线与无障碍深化（`v0.9.10`–`v0.13.9`）**：零重型外置依赖的 `MetricsRegistry`（环形缓冲 `deque(maxlen=512)`，`GET /api/v1/system/metrics`）、深度递归脱敏诊断包（`GET /api/v1/system/diagnostics/export`，零密钥/Vault/持仓泄露）、DPAPI/Keyring 密钥保险库（支持 `MIE_VAULT_MASTER_KEY`）、全局只读分享模式（`MIE_READ_ONLY_MODE` → `HTTP 403`）、`scrypt` 加盐 PIN 锁、结构化审计日志、零信任审批子进程插件真沙箱（禁用出网 + 硬超时强杀）、盘中行情与统一作业 SSE 流（`/api/v1/market/stream`、`/api/v1/jobs/events`）、四类本地预警规则与默认关闭的可选 Webhook，以及 `CN` / `INTL` / `CVD`（蓝涨橙跌色盲友好）全站三配色主题。完整演进见 [docs/UX_CHANGES_0.9.x.md](docs/UX_CHANGES_0.9.x.md) 与 [CHANGELOG.md](CHANGELOG.md)。
* **向量化指标与安全导出**：基于 Polars 高速计算 `MA`、`EMA`、`MACD`、`RSI`、`KDJ`、`BOLL`、`ATR`、VWAP、全市场涨跌广度、行业轮动、`QFQ`/`HFQ` 复权及防公式注入 CSV/Markdown/JSON 导出。
* **统一防泄露 29 维 Model Plane（`0.6.5.v1` / `0.9.6`）**：训练、Walk-Forward 评估、Arena 与推理全面收口至单一 29 维 `QuantFeaturePipeline` 与 `DataView(adj_type="qfq")`，消除 `/prediction/forecast` 与 `/walk-forward-report` 的 GET 隐式训练副作用；`inference_executor`/`training_executor` 物理隔离，支持多步长特征共享、向量化 `predict_batch`、`(mtime_ns, size)` 暖加载缓存、版本自动/手动裁剪（`POST /api/v1/ml/models/prune`）及 ML SSE 进度推送（`/api/v1/ml/tasks/{task_id}/events`），并受 `LeakageGuard` 强制核验（`gap >= horizon` 与前缀因果不变性 `< 1e-12`）。
* **7 大内置模型家族 + 动态集成 + 自定义插件 SDK**：
  * 内置模型（`src/models/predictors/factory.py`）：`lightgbm`、`xgboost`、`hist_gbm`、`catboost`（未装包时自动降级 `hist_gbm`）、`ridge`、`elasticnet_vol`、`ets_arima`，以及动态加权集成 `ensemble_quant_model`。
  * 预测周期与区间校准：完整支持 `1D` / `5D` / `10D` / `20D` 预测点估计及 Walk-Forward OOS `Conformal` `80%` / `95%` 置信扇形带。
  * `WalkForwardArena` 与沙盒扩展：单并发训练调度队列（`TrainingTaskManager`）、绝对同口径公平竞技场、零 Pickle 纯文本/JSON 工件序列化、AST 静态审计 Python SDK 插件（`data/models/custom/*.py`）以及 SHA-256 核验轻量 CPU `ONNXSequencePredictor` 推理包（详见 [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)）。

### 3.3 权威新闻研判、双模型容灾、私密仓位账本与终端壳

* **五大功能主页面（`web/`、`desktop/`）**：左侧 56px 极简导轨按 **`数据分析与预测 → 实时新闻 → 个人仓位 → 运行日志`** 排列并将 **`设置中心`** 单独沉底；顶栏采用 Chrome 标签页式全球指数条（默认精简 2 项「上证指数 + 标普500」，支持 `0–20` 项置顶增减与滚轮横滑）、支持 `Alt+↑/↓` 与浮层 `↑/↓` 连续切换/涨跌排序/固定窄栏（`mie.watchlistPinned`）/5 秒撤销 Toast 的 **`WatchlistPopover` 快捷收藏浮层**，全宽 5 板块 `InsightDock` 可升降抽屉（**默认收起**，`Ctrl/Cmd+J` 持久化 `mie.dockCollapsed`）；主图 `ChartWorkspace` 支持键盘方向/缩放导航、`role="img"` 动态朗读、悬停 OHLC 底栏同步、主副图持久化与跨页视图状态记忆；统一弹窗焦点陷阱与脏表单保护、全局 `ToastHost`、`.selectable` 精细划词、WCAG ≥4.5:1 / ≥28px 热区，以及可排序千分位/零小数仓位表与极简分组快捷键新闻终端（支持免 Key 一键启动）；纯哑光零毛玻璃双主题、离线 WOFF2 字体、简/繁/英三语、严格 CSP（`script-src 'self'; font-src 'self' data:`）及可缩放 `pywebview` 桌面窗口（`standard` 预设 `1600×1000`，最小 `1024×640`）。
* **100% 本地私密仓位账本（`src/portfolio/`）**：基于 SQLite `V9–V19` 与纯 `decimal.Decimal` 复式记账，按时间序确定性重算 `BUY`、`SELL`、`DIVIDEND`、`CASH_IN`、`CASH_OUT` 流水（卖超精确 `HTTP 422` 拦截，清仓归零零浮点误差），提供多币种统一折算、集中度超仓/止盈止损温和预警、物理隔离的追加式前向模拟台账（`paper_journal.py`）及三维联动（「持仓 × 量化预测 × 近 24h 新闻」）AI 健康简报。

---

## 4. 系统工程架构

```mermaid
flowchart TD
    UI["React 19 + TypeScript 纯哑光交互终端<br/>(Windows WebView2 无边框窗体 / 本地浏览器)"]
    API["FastAPI 引擎 (:8000, 127.0.0.1)<br/>TrustedHost · CSRF 来源校验 · 滑动限流 · SecretRedactingFilter 脱敏"]

    ACQ["多源行情采集与名录同步<br/>BaoStock / AKShare / Yahoo / NASDAQ / SEC / TWSE"]
    ANA["Polars 向量化技术分析<br/>指标 · 广度 · 板块 · QFQ/HFQ 复权 · VWAP"]
    ML["量化预测、校准与公平竞技场<br/>29 维因果特征 · 7 家族 + 集成 · AST/ONNX 插件 SDK"]
    NEWS["权威直连新闻引擎<br/>财联社新浪 · 官方 RSS/Atom · AIHOT · Finnhub/AV/Marketaux"]
    LLM["云端双模型容灾网关与代理分流<br/>主模型硬取消切换副模型 · 国内直连零代理分流"]
    PORT["本地私密仓位账本<br/>Decimal 重放 · 6 币种折算 · 风险预警 · 三维健康简报"]

    STORE["分层本地存储引擎<br/>ZSTD Parquet (热区/64桶冷区/分时滑窗) · 只读 DuckDB · SQLite WAL Schema V1-V19"]
    VAULT["本机 Owner-ACL 私密凭证仓与本地目录<br/>data/config/*.json · data/models/custom/ · logs/"]

    UI <-->|"REST JSON & SSE 实时流 (/api/v1/*)"| API
    API --> ACQ & ANA & ML & NEWS & PORT
    NEWS --> LLM
    PORT --> LLM
    ACQ & ANA & ML & NEWS & PORT <--> STORE
    API & NEWS & LLM & ML --> VAULT
```

---

## 5. 技术栈与完整依赖清单

严格核对自 [`pyproject.toml`](pyproject.toml) 与 [`web/package.json`](web/package.json)：

| 层级 | 分组 | 核心依赖包及最低版本要求 | 用途说明 |
| :--- | :--- | :--- | :--- |
| **Python 核心** | Web 与配置 | `fastapi>=0.115`、`uvicorn[standard]>=0.30`、`pydantic>=2.9`、`pydantic-settings>=2.5` | ASGI 异步服务、REST/SSE 路由、强类型 `MIE_*` 配置 |
| **Python 核心** | 数据与存储 | `numpy>=1.26`、`pandas>=2.0`、`polars>=1.12`、`pyarrow>=17`、`duckdb>=1.1`、`aiosqlite>=0.20`、`openpyxl>=3.1` | Parquet 列式存储、SQLite WAL `V1–V19`、DuckDB 查询与 Excel 批量导入 |
| **Python 核心** | 行情与 HTTP | `akshare>=1.14`、`baostock>=0.8.9`、`yfinance>=0.2.50`、`httpx>=0.27` | 全球 6 市场行情、汇率、直连新闻与异步大模型请求 |
| **Python 核心** | 量化机器学习 | `scikit-learn>=1.5`、`lightgbm>=4.5`、`scipy>=1.12` | 多家族量化预测、分位数区间校准与回测评测 |
| **Python 核心** | 工具库 | `cachetools>=5.5`、`rich>=13.9`、`tzdata>=2024.1` | 内存缓存、全球时区与日志格式化（`python-dotenv` 由 `pydantic-settings` 传递提供） |
| **可选分组** | `[desktop]` | `pywebview>=5.3` | 原生 WebView2 桌面壳窗口（无头服务端免装） |
| **可选分组** | `[build]` | `pyinstaller>=6.0`、`pillow>=10.0` | 在当前根目录自编译极薄 `MIE_Launcher.exe` 与图标转换 |
| **可选分组** | `[ml]` / `[onnx]` / `[gpu]` | `xgboost>=2.1`；`onnxruntime>=1.19`；`torch>=2.5` | 按需启用 XGBoost、外部 `.onnx` 深度学习推理包与 GPU 扩展 |
| **可选分组** | `[dev]` | `pytest>=8.3,<9.0`、`pytest-asyncio>=0.23,<1.0`、`pytest-cov>=5.0`、`ruff>=0.7`、`mypy>=1.12`、`pre-commit>=4.0` | 自动化离线单元测试、代码风格检查与严格类型检查 |
| **前端核心** | 运行时 (`web/`) | `react@^19.3.1`、`react-dom@^19.3.1`、`lucide-react@^1.72.0` | 高 DPI 金融工作台 UI 组件与线性矢量图标 |
| **前端工具链** | 构建/测试 (`web/`) | `vite@^8.3.8`、`typescript@^7.0.2`、`tailwindcss@^4.3.5`、`@tailwindcss/vite@^4.3.5`、`@vitejs/plugin-react@^6.3.0`、`vitest@^5.1.2` | 严格 TypeScript 校验、零内联脚本构建与 Vitest 单测 |

---

## 6. 运行环境与系统要求

| 运行依赖项 | 最低版本 / 平台要求 | 说明 |
| :--- | :--- | :--- |
| **操作系统** | Windows 10/11 (x64)、Linux (x64/arm64)、macOS | 原生桌面 `.exe` 窗口面向 Windows；FastAPI + Web 终端全平台通用 |
| **Python 运行时** | **`>= 3.11`**（已在 Python `3.11.9` 与 CI `3.11`/`3.12` 验证） | 虚拟环境统一放在 `.cache/.venv`（严禁在根目录创建 `.venv/`） |
| **Node.js** | **`^20.19.0 \|\| >= 22.12.0`** *（Vite 8 强制要求）* | **推荐 Node 22 LTS**；不再支持 Node 18 |
| **Linux 系统库** | `libgomp1`（Debian / Ubuntu） | LightGBM 在精简 Linux 容器/系统上运行必需的系统共享库 |
| **Windows 桌面组件** | Microsoft Edge WebView2 Runtime | Win10/11 通常自带；启动时由 `desktop/preflight.py` 自动巡检 |
| **网络代理（可选）** | HTTP/HTTPS 代理（`MIE_PROXY_URL` 或系统代理） | 仅海外 Yahoo 行情/海外 RSS/Gemini/OpenAI 可能需要；国内来源自动直连免代理 |

---

## 7. 安装与多模式启动指南

### 7.1 极简 GitHub 源码部署与根目录自编译 `.exe`（Windows PowerShell）

纯净源码包不包含 `.cache/`、`web/node_modules/` 与 `web/dist/`。请严格在 `.cache\.venv` 内搭建环境：

```powershell
# 1. 创建 .cache\.venv 虚拟环境并安装核心 + .exe 编译依赖
python -m venv .cache\.venv
.\.cache\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.cache\.venv\Scripts\python.exe -m pip install -e ".[desktop,build]"
# 若需运行开发测试/静态检查，可安装开发完整组：
# .\.cache\.venv\Scripts\python.exe -m pip install -e ".[dev,desktop,build]"
# 国内可附加镜像源：-i https://pypi.tuna.tsinghua.edu.cn/simple
Copy-Item .env.example .env

# 2. 安装前端依赖并构建 web/dist/
Set-Location web
npm ci
# 或国内源：npm install --registry=https://registry.npmmirror.com
npm run build
Set-Location ..

# 3. 在当前项目根目录编译极薄 MIE_Launcher.exe（不向系统桌面复制任何文件）
.\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --launcher-only --skip-frontend-build

# 4. 运行自检确认窗口与端口生命周期无误后，双击或命令行启动
.\MIE_Launcher.exe --self-test
.\MIE_Launcher.exe
```

其他免编译 `.exe` 直接启动方式：

```powershell
# 直接通过 Python 模块启动无边框 WebView2 桌面窗体（等价于启动器）：
.\.cache\.venv\Scripts\python.exe -m desktop
.\.cache\.venv\Scripts\python.exe -m desktop --web-only
.\.cache\.venv\Scripts\python.exe -m desktop --self-test

# 仅启动本地 FastAPI 服务（浏览器访问 http://127.0.0.1:8000/ui/）：
.\.cache\.venv\Scripts\python.exe -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000

# 独立采集命令行帮助：
.\.cache\.venv\Scripts\mie-acquire.exe --help
```

### 7.2 Linux / macOS 从源码部署与启动

> **跨平台前端锁文件说明**：`web/package-lock.json` 已包含 `linux-x64` 平台可选原生二进制条目（如 `@rolldown/binding-linux-x64-gnu`、`@tailwindcss/oxide-linux-x64-gnu`、`lightningcss-linux-x64-gnu`）。如在 `arm64` 或 macOS 上基于 **Node 20.19+ / 22 LTS** 从零编译，请先清除锁文件后再执行 `npm install`：

```bash
# 1. 确保 Python >= 3.11、Node >= 20.19 / 22.12+；Debian/Ubuntu 需额外安装 libgomp1：
# sudo apt-get update && sudo apt-get install -y libgomp1

python3 -m venv .cache/.venv
.cache/.venv/bin/python -m pip install --upgrade pip
.cache/.venv/bin/python -m pip install -e ".[dev]"
cp .env.example .env

# 2. 重新按当前系统架构安装前端依赖并编译产物
cd web
rm -rf node_modules package-lock.json
npm install
npm run build
cd ..

# 3. 启动 Web 服务，浏览器打开 http://127.0.0.1:8000/ui/
.cache/.venv/bin/python -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
```

### 7.3 Windows 绿色便携免安装版（`Market_Insight_Engine_v0.13.9_win64_portable.zip`）

1. 解压便携压缩包至任意有写入权限的本地文件夹（内含极薄 `MIE_Launcher.exe`、固定 SHA-256 校验的独立 `runtime/python-embed/` 与外置明文 `src/`、`desktop/`、`config/`、`web/dist/`、`docs/`），启动前可对照同名 `.sha256` 校验文件完整性。
2. 双击 `MIE_Launcher.exe` 即可开箱启动，无需提前安装 Python 或 Node.js。
3. **免重编热维护说明**：
   * 直接编辑 `config/custom_theme.css` 并刷新界面即可即时生效（`Cache-Control: no-cache`）。
   * 直接修改外置 `src/` 或 `desktop/` 内 `.py` 文件后重启 `MIE_Launcher.exe` 即可生效。
   * 从 `0.6.8` 等早期版本原地覆盖升级，请参阅 [`UPGRADE.md`](UPGRADE.md)（支持 `meta.db` SQLite `V7 → V19` 无损自动升级）。
4. **Python 源码包 / Wheel 说明**：`sdist` / `wheel` 不打包编译后的 `web/dist/`（仅提供 API 与 CLI 入口）；需要完整 Web 界面时请本地构建 `web/dist/` 或使用 Docker / Windows 便携包。

### 7.4 Docker Compose 一键容器化运行

```bash
cp .env.example .env
# 启动前请在 .env 中配置强随机 MIE_API_TOKEN
docker compose up -d --build
```

默认仅绑定宿主机 `127.0.0.1:${MIE_HOST_PORT:-8000}:8000`，启用 `read_only: true`、`tmpfs: /tmp`、`cap_drop: ALL`、`no-new-privileges:true`、独立 `mie-cache` 卷及 `MIE_ENFORCE_API_TOKEN=true`。容器健康检查（`/api/v1/system/health`）就绪后访问 `http://127.0.0.1:8000/ui/`。

---

## 8. 6 步快速上手指南

1. **启动工作台**：运行 `MIE_Launcher.exe`，或启动 `uvicorn` 后在浏览器打开 `http://127.0.0.1:8000/ui/`。
2. **采集目标市场行情**：点击右上角 **`+ 更新行情`**，勾选预置板块（如 `沪深300`、`港股核心`、`美股科技`、`台股核心`）或搜索代码（`600519.SH`、`AAPL.US`、`2330.TW`），查看 Preflight 通道评估并下发同步任务。
3. **主图分析与多周期量化预测**：自由切换日/周/月/年或单股按需 `1m`–`60m` 分时 K 线，叠加 `MA`/`EMA`/`BOLL` 与 `MACD`/`RSI`/`KDJ`/`ATR`；点击 **`预测`** 或进入 **`训练管理`**，可体验 `1D`–`20D` 预测、7 模型公平竞技场与主图 `80%/95%` 置信扇形带。
4. **启用实时权威新闻与 AI 研判**：点击左侧「实时新闻」，支持先跳过向导直接拉取免 Key 权威频道（财联社/新浪、官方 RSS/Atom、`AIHOT`）；按需在设置弹窗配置主力云端大模型（`DeepSeek`、通义千问 `DashScope`、智谱 `GLM`、`OpenAI`、`Gemini Compat` 等）与国内直连备选副模型，即可一键生成单条五维研判、今日简报与主图 `P0`/`P1` 事件标点。
5. **建立个人私密仓位账本**：切换至左侧「个人仓位」，新建本地账户并录入 `BUY` / `SELL` / `DIVIDEND` / `CASH_IN` / `CASH_OUT` 流水，实时查看多币种统一估值、仓位水位环、行业/区域分布条、集中度/止盈止损温和预警，并可随时导出 CSV/JSON 备份。
6. **日志审计与自由扩展**：前往「运行日志」查看脱敏实时日志与诊断包导出；通过编辑 `config/custom_theme.css` 换肤，或在 `data/models/custom/` 接入自定义 Python / ONNX 模型插件。

---

## 9. 配置参考与安全边界（`config/settings.py` & `.env.example`）

后端遵循「**进程环境变量 > `.env` 文件 > 代码默认值**」优先级（统一前缀 `MIE_`），完整模板见 [`.env.example`](.env.example)。前端界面保存的第三方数据源、新闻通道与云端大模型 Key 均仅保存在本地权限受控的 `data/config/`（`providers.json`、`news_providers.json`、`llm_gateway.json`）中，绝不写入前端代码包或日志流。

### 9.1 关于分层鉴权边界（`MIE_ENFORCE_API_TOKEN` 与 `MIE_API_TOKEN`）的安全说明

* **默认本机回环零门槛模式（`127.0.0.1` / `localhost` / `::1`）**：当 `MIE_HOST` 绑定于严格回环地址且 `MIE_ENFORCE_API_TOKEN=false` 时，桌面版与本地 Web 版保持免密开箱即用（安全防线由 `TrustedHostMiddleware` 白名单、`require_auth` 的严格 CSRF `Origin` / `Sec-Fetch-Site` 校验以及禁用 URL Query 传参共同保障）。
* **分层强制令牌与会话 Cookie 校验**：一旦开启 `MIE_ENFORCE_API_TOKEN=true` **或** 将 `MIE_HOST` 绑定至非回环地址（如 `docker-compose.yml` 默认 `0.0.0.0`），`require_auth` 统一保护 `/api/v1/ml/*`、`/api/v1/portfolio/*`、`/api/v1/news/*`、`/api/v1/llm/*` 与 `/api/v1/system/{info,provider-config,logs,storage}`，通过 `hmac.compare_digest` 校验 `Authorization: Bearer` 或由 `POST /api/v1/system/auth/session` 签发的 `HttpOnly; SameSite=Strict` 同源 Cookie（未配置有效令牌时强制 fail-closed 返回 `401`）；桌面端通过 `JsApi.get_desktop_context()` 仅在内存态注入令牌，绝不写入本地明文存储。
* **安全红线**：切勿在未配置强随机 `MIE_API_TOKEN`、未前置 TLS 反向代理及未收敛 `MIE_ALLOWED_HOSTS` / `MIE_CORS_ORIGINS` 的情况下将服务暴露到公网或不可信局域网。

### 9.2 全部 64 项核心环境变量清单（与 `Settings` 逐一核对）

| 环境变量名 | 类型 | 默认值 | 敏感 | 作用说明 |
| :--- | :--- | :--- | :--- | :--- |
| `MIE_ENV` | `Literal` | `development` | 否 | 运行环境：`development` / `test` / `production`（未知值映射为 `unknown` 并严格隔离） |
| `MIE_LOG_LEVEL` | `Literal` | `INFO` | 否 | 日志输出级别（`DEBUG` / `INFO` / `WARNING` / `ERROR`） |
| `MIE_ALLOW_MOCK_DATA` | `bool` | `false` | 否 | 模拟测试数据开关（仅 `development`/`test` 可启，`production`/`unknown` 强制 `false`） |
| `MIE_HOST` | `str` | `127.0.0.1` | 否 | HTTP 服务绑定地址（本地保持 `127.0.0.1`，容器设为 `0.0.0.0`） |
| `MIE_PORT` | `int` | `8000` | 否 | HTTP 服务端口（`1024`–`65535`） |
| `MIE_ALLOWED_HOSTS` | `list[str]` | `["127.0.0.1","localhost","testserver"]` | 否 | 允许访问的 Host 白名单 |
| `MIE_CORS_ORIGINS` | `list[str]` | `["http://localhost:5173", ...]` | 否 | 浏览器 CORS 允许来源列表 |
| `MIE_TRUSTED_PROXIES` | `list[str]` | `[]` | 否 | 受信任反向代理 IP 列表（用于可信 `X-Forwarded-For` 解析） |
| `MIE_API_TOKEN` | `SecretStr \| None` | *（留空）* | **是** | 开启 `MIE_ENFORCE_API_TOKEN=true` 或绑定非回环地址时校验的 Bearer 密钥 |
| `MIE_ENFORCE_API_TOKEN` | `bool` | `false` | 否 | 是否即使在回环 `127.0.0.1` 下也强制开启 `Authorization: Bearer` 校验 |
| `MIE_AUTH_REQUIRE_FOR_READS` | `bool` | `false` | 否 | 开启强校验时是否同步对只读 `GET` 接口校验 Bearer 令牌 |
| `MIE_READ_ONLY_MODE` | `bool` | `false` | 否 | 启动即进入全局只读分享模式，拦截写接口、密钥元信息与敏感导出（`HTTP 403`） |
| `MIE_RATE_LIMIT_ENABLED` | `bool` | `true` | 否 | 启用内存滑动窗口接口限流 |
| `MIE_RATE_LIMIT_WINDOW_SECONDS` | `int` | `60` | 否 | 限流时间窗口秒数（`1`–`3600`） |
| `MIE_RATE_LIMIT_READ_MAX` | `int` | `120` | 否 | 窗口内读接口请求上限 |
| `MIE_RATE_LIMIT_HEAVY_MAX` | `int` | `20` | 否 | 窗口内重型计算/分析接口上限 |
| `MIE_RATE_LIMIT_WRITE_MAX` | `int` | `10` | 否 | 窗口内写入/状态变更接口上限 |
| `MIE_RATE_LIMIT_AUTH_FAIL_MAX` | `int` | `10` | 否 | 鉴权异常失败次数保护上限 |
| `MIE_RATE_LIMIT_PREDICTION_COOLDOWN_SECONDS` | `int` | `1` | 否 | 预测与评估请求单客户端冷却秒数（`1`–`3600`） |
| `MIE_MAX_TASK_SYMBOLS` | `int` | `100` | 否 | 单次批量采集任务标的数上限（`1`–`500`） |
| `MIE_MAX_HISTORY_RANGE_DAYS` | `int` | `7300` | 否 | 单次查询/任务时间跨度上限天数（`1`–`10950`） |
| `MIE_MAX_BARS_LIMIT` | `int` | `5000` | 否 | 单次返回 K 线最大条数（`1`–`10000`） |
| `MIE_MAX_BREADTH_SYMBOLS` | `int` | `5000` | 否 | 市场宽度统计扫描标的数上限（`1`–`10000`） |
| `MIE_DATA_ROOT` | `Path` | `./data` | 否 | 持久化数据根目录（Parquet、SQLite、`data/config/`、`data/models/`） |
| `MIE_CACHE_ROOT` | `Path` | `./.cache` | 否 | 统一可重建缓存、简报缓存与运行日志目录 |
| `MIE_META_DB_PATH` | `Path \| None` | *（留空）* | 否 | 自定义 SQLite 路径（留空则使用 `${MIE_DATA_ROOT}/meta.db`） |
| `MIE_STORAGE_IO_PROFILE` | `Literal` | `auto` | 否 | 磁盘 I/O 档位（`hdd` / `ssd` / `auto`，未知或有寻道惩罚盘自动按 HDD 保护） |
| `MIE_STORAGE_DISK_QUOTA_GB` | `float` | `20.0` | 否 | 本地数据空间软上限预警阈值（GB） |
| `MIE_STORAGE_DISK_QUOTA_HARD_PCT` | `float` | `95.0` | 否 | 磁盘硬配额占比阈值，超限先触发紧急清理，仍超限返回 `HTTP 507` 拒绝写入（`50`–`100`） |
| `MIE_STORAGE_RAW_ARCHIVE_QUEUE_MAX_SIZE` | `int` | `256` | 否 | 原始响应异步 gzip 归档有界写入队列长度（`8`–`4096`） |
| `MIE_STORAGE_HOT_RETENTION_DAYS` | `int` | `30` | 否 | 日线热区增量 Parquet 保留天数（`1`–`3650`） |
| `MIE_STORAGE_INTRADAY_RETENTION_DAYS` | `int` | `30` | 否 | 分时热区 Parquet 分区保留天数（`1`–`365`） |
| `MIE_STORAGE_INTRADAY_1M_RETENTION_DAYS` | `int` | `5` | 否 | 高频 `1m` 分时数据保留交易日数（`1`–`30`） |
| `MIE_STORAGE_INTRADAY_MAX_SYMBOLS` | `int` | `50` | 否 | 分时滑窗热区 LRU 最大保留股票数（`1`–`5000`） |
| `MIE_STORAGE_INTRADAY_MAX_TOTAL_MB` | `int` | `256` | 否 | `data/parquet/intraday/` 磁盘占满软上限 MB（`16`–`10240`） |
| `MIE_STORAGE_INTRADAY_ON_DEMAND_ONLY` | `bool` | `true` | 否 | 强制分时周期仅支持单标的按需拉取 |
| `MIE_STORAGE_COLD_BUCKET_COUNT` | `int` | `64` | 否 | 冷区确定性哈希分桶数目（`16`–`128`） |
| `MIE_STORAGE_SQLITE_CACHE_MB` | `int` | `64` | 否 | SQLite 内存页缓存上限（MB，`4`–`2048`） |
| `MIE_STORAGE_BATCH_COMMIT_SIZE` | `int` | `50` | 否 | 顺序写盘队列单批聚合同步标的数（`1`–`1000`） |
| `MIE_STORAGE_BATCH_FLUSH_SECONDS` | `float` | `2.0` | 否 | 顺序写盘队列最大刷盘等待时间（`0.1`–`60.0`s） |
| `MIE_STORAGE_WRITE_QUEUE_MAX_SIZE` | `int` | `512` | 否 | 有界顺序写盘队列背压容量（`8`–`10000`） |
| `MIE_STORAGE_COMPACTION_COMPRESSION` | `Literal` | `zstd` | 否 | 热冷 Parquet 写入与压实算法（`zstd` / `snappy` / `lz4` / `uncompressed`） |
| `MIE_ACQ_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | 否 | 增量快通道多数据源默认优先级链路 |
| `MIE_ACQ_HISTORY_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","yahoo","tushare","custom"]` | 否 | 全历史冷启动慢通道默认优先级链路 |
| `MIE_ACQ_FETCH_CONCURRENCY` | `int` | `4` | 否 | 采集任务最大并发协程数（`1`–`32`） |
| `MIE_ACQ_PROVIDER_QPS` | `float` | `2.0` | 否 | 单数据源全局 QPS 限流上限（`0.1`–`50.0`） |
| `MIE_ACQ_MIN_REQUEST_INTERVAL_SECONDS` | `float` | `0.25` | 否 | 同源请求最小时间间隔秒数（`0.0`–`30.0`） |
| `MIE_ACQ_MAX_RETRIES` | `int` | `3` | 否 | 切换备用数据源前的最大重试次数（`0`–`10`） |
| `MIE_ACQ_REQUEST_TIMEOUT_SECONDS` | `float` | `15.0` | 否 | 单次数据源 HTTP 请求超时秒数（`1.0`–`120.0`） |
| `MIE_ACQ_BATCH_WRITE_LIMIT` | `int` | `500` | 否 | 快照通道批写每块 K 线条数上限（`1`–`10000`） |
| `MIE_ACQ_MAX_BACKFILL_YEARS` | `int` | `20` | 否 | 历史冷启动最大追溯年数（`1`–`50`） |
| `MIE_ACQ_EM_COOLDOWN_SECONDS` | `float` | `300.0` | 否 | 东方财富 `push2` 断线/限流触发进程冷却熔断秒数（`0.0`–`3600.0`） |
| `MIE_PROXY_URL` | `str \| None` | *（留空）* | 否 | 海外行情或境外大模型可选 HTTP/HTTPS 代理（如 `http://127.0.0.1:7890`） |
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | 否 | 内存 LRU 缓存最大条目数（`>= 1`） |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | 否 | 内存缓存过期时间秒数（`>= 0`） |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | 否 | 后台通用线程池大小建议（`>= 0`） |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | 否 | 预测与评估最大并行任务数（`1`–`8`） |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | 否 | 离线推理任务超时保护秒数（`5.0`–`600.0`） |
| `MIE_ML_MAX_CONCURRENT_TRAINING` | `int` | `1` | 否 | 训练队列并行任务上限（`1`–`4`，默认 `1` 保护内存与 CPU） |
| `MIE_ML_PLUGIN_TIMEOUT_SECONDS` | `int` | `30` | 否 | 自定义 Python 模型插件安全隔离超时秒数（`1`–`300`） |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | 否 | CPU 计算调度保护百分比阈值（`10.0`–`100.0`） |
| `MIE_ENABLE_GPU` | `bool` | `false` | 否 | GPU 设备推理/计算偏好开关 |
| `MIE_NEWS_RETENTION_DAYS` | `int` | `90` | 否 | 本地 SQLite 新闻条目保留天数（`1`–`3650`，同步时自动修剪） |
| `MIE_SCHEDULER_ENABLED` | `bool` | `true` | 否 | 启用 FastAPI 生命周期托管的自动化调度维护循环与启动自愈 |

*（`Settings.model_fields` 之外的可选运行时覆盖环境变量：`MIE_FINNHUB_API_KEY`、`MIE_ALPHAVANTAGE_API_KEY`、`MIE_MARKETAUX_API_KEY`、`MIE_LLM_PROVIDER_PRESET`、`MIE_LLM_BASE_URL`、`MIE_LLM_MODEL_NAME`、`MIE_LLM_API_KEY`、`MIE_LLM_FALLBACK_API_KEY`、`MIE_VAULT_BACKEND`、`MIE_VAULT_MASTER_KEY`、`MIE_APP_ROOT`、`MIE_CUSTOM_THEME_PATH`、`MIE_WEB_DIST_DIR`、`MIE_NEWS_ONNX_MODEL_PATH`、`MIE_ENFORCE_LOOPBACK_RATE_LIMIT`。）*

---

## 10. 权威直连新闻、双模型自动容灾与智能代理分流

* **权威白名单新闻源（`src/news/governance.py`）**：
  * **3 条免 Key 官方/直连渠道**：`cn_finance_wire`（财联社 7x24 电报 / 新浪财经）、`authoritative_feeds`（禁外链实体防 XXE 解析的官方 RSS/Atom：OpenAI、NVIDIA Blog、Hugging Face、Federal Reserve、SEC、ECB、HKMA）与 `aihot`（`aihot.news`，支持 gzip/br 压缩协商、`ETag` `304` 增量缓存与 >= 60s 节流保护）。
  * **3 条可选结构化财经密钥渠道**：`finnhub`、`alphavantage`、`marketaux`（凭证仅存本地 `data/config/news_providers.json`）。
  * 任何通用网页搜索引擎尝试均被策略防火墙以 `HTTP 422` 拦截。
* **主/副双模型超时硬取消切换（`src/llm/cloud_client.py`）**：
  * 完全基于 `httpx` 原生实现（零重型大模型 SDK 膨胀），内置 `deepseek`、`dashscope`、`openai`、`gemini_compat`、`zhipu`、`custom` 预设；`local`（`ollama`/`vllm`）在 `0.13.9` 保持 `LocalLLMClientStub` 预留并返回 `HTTP 422`。
  * `FailoverCloudLLMClient` 在主模型超过 `failover_timeout_seconds` 或返回连通错误时通过 `asyncio.wait_for` 立即硬切断连接并无缝切换至副模型，结合 `llm_invalid_api` / `llm_network_proxy_required` 输出中文可操作分诊指引。
* **国内直连 / 海外代理分流（`src/core/network_proxy.py`）**：`cls.cn`、`sina.com.cn`、`eastmoney.com`、`sse.com.cn`、`szse.cn`、`bse.cn`、`aihot.news`、`baostock.com` 及国内大模型域（`api.deepseek.com`、`dashscope.aliyuncs.com`、`open.bigmodel.cn`、`api.moonshot.cn`、`api.baichuan-ai.com`、`ark.cn-beijing.volces.com`）与回环地址强制直连（`proxy=None, trust_env=False`），海外通道自动遵循 `MIE_PROXY_URL` 或系统代理。

---

## 11. 数据源路由策略与质量可靠性保障

* **A 股与内地指数**：以 `BaoStockProvider` 为高稳定主力，`AKShareProvider` 若遇东方财富 `push2` 断连或限流即刻进入冷却熔断（`MIE_ACQ_EM_COOLDOWN_SECONDS=300`）并自动切往新浪财经同构源，`YahooFinanceProvider` 兜底。
* **港股与美股**：严格绕开 BaoStock，仅在 `YahooFinanceProvider` 与 `AKShareProvider` 间调度。
* **台 / 日 / 韩市场**：默认使用 `YahooFinanceProvider`，并支持配置 `StooqProvider`（日线 CSV 备源）与 `CustomHttpProvider`（受 DNS Rebinding IP 固定 SSRF 防护保护的 HTTPS JSON/CSV 自定义源）多活故障转移。
* **入库质量防线（`src/quality/validator.py`）**：每次采集均经过高开低收顺序、涨跌幅度、指数点位量级校验（`check_index_price_plausibility` 防止个股假名混淆）与动态交易日历缺口核查；通过标记 `PASS` 写入分层储仓，致命畸变数据转入 `quarantine/`。

---

## 12. 工程目录结构总览

```text
Market_Insight_Engine/
├── config/                   # `settings.py` (MIE_*)、`logging_config.py` (动态密钥脱敏)、`custom_theme.css`
├── desktop/                  # `pywebview` 可缩放桌面壳（`standard` 1600x1000，最小 1024x640，含 Win32 DPI、`window_state.json`、系统托盘及 `PostMessageW` 拖动）
├── docs/
│   ├── assets/readme/        # 7 张实机高分 UI 截图资产
│   ├── CUSTOM_MODEL_PLUGIN_SDK_CN.md
│   └── UX_CHANGES_0.9.x.md
├── scripts/                  # `build_portable_release.py`（固定 SHA-256）、`clean_cache.py`、`benchmark_hdd_storage.py`
├── src/                      # 标准 src-layout 后端源码（`222` 个 `.py` 文件，全部 ≤ `788` 行）
│   ├── acquisition/          # 行情适配器 (`akshare`, `baostock`, `yahoo`, `tushare`, `stooq`, `custom_http`, `mock`)、离线种子、调度器、CLI 与任务管理器
│   ├── alerts/               # 四类本地预警规则引擎与可选异步 pinned-SSRF Webhook
│   ├── analysis/             # Polars 技术指标、市场宽度、板块轮动、相对强弱、向量化多标的回测 (`backtest.py` + `backtest_engine.py`)、离线 HTML/MD/PDF/CSV 研报导出 (`report_exporter.py`)、重采样与复权
│   ├── api/                  # FastAPI 工厂 (`api.app:create_app`)、`AppContainer` DI、SSE 广播中心（`MarketStreamHub`、`UnifiedJobsHub`）、CSRF/鉴权/限流与 `/api/v1/*` 路由
│   ├── core/                 # 领域实体、错误码、有界 `executors`、`data_view`、`fx_service`、`metrics`、`secret_vault`、`audit_log`、`network_proxy`、`provider_url_guard` 与版本号 (`0.13.9`)
│   ├── llm/                  # 云端 OpenAI 兼容客户端（共享池与 SSRF 重定向防线）、`FailoverCloudLLMClient`、本地预留存根与密钥仓
│   ├── models/               # 29 维防泄露特征、Conformal 区间校准、7+1 模型、`WalkForwardArena`、Python/ONNX 插件 AST/真沙箱 SDK 与模板
│   ├── news/                 # 6 大权威新闻通道 (`aihot` + 5 核心)、离线 RRF 语义搜索、五维 AI 研判与 `event_study.py`
│   ├── portfolio/            # 纯 Decimal 本地仓位账本 (`weighted_avg` / `fifo`)、CSV/Excel 批导 (`openpyxl`)、历史 NAV/TWR/XIRR、再平衡与追加式 `paper_journal.py`
│   ├── quality/              # 覆盖至 2028 年的分市场交易日历与 K 线数据质量校验器
│   └── storage/              # `CompositeStorageEngine` (热/64 桶冷区 ZSTD Parquet、`WriteQueue`、只读 DuckDB、SQLite WAL `V1–V19` + `FTS5` + `paper_*` + `research_runs`)
├── tests/                    # 按业务域归拢的离线安全与单元测试套件 (`tests/security/` 与 `tests/unit/`)
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest 前端工程 (`0.13.9`，17 个 `types/` 域模块、按需懒加载 i18n、5 标签 `InsightDock`、8 标签设置中心、`TaskDrawer`、`TradeImportModal`、`PortfolioNavCard`、`BacktestLabModal`、本地 `public/fonts/*.woff2`)
├── .dockerignore             # 容器上下文忽略规则
├── .env.example              # 核对一致的 64 项环境变量模板与可选运行时覆写说明
├── .gitignore                # 忽略 `.cache/`、`/data/`、`/logs/`、密钥证书、数据库、`web/node_modules/`、`web/dist/`、`*.exe` 等
├── CHANGELOG.md              # `v0.10.x`–`v0.13.9` 完整变更日志
├── Dockerfile                # 固定摘要 Node 22 Alpine + Python 3.11.9-slim (`libgomp1`) 只读代码多阶段构建
├── docker-compose.yml        # 强化版默认回环容器编排 (`market-insight-engine:0.13.9`)
├── LICENSE                   # MIT 开源许可证
├── MANIFEST.in               # 源码分发打包规则（含文档、`UPGRADE.md` 与 `CHANGELOG.md`）
├── pyproject.toml            # Python 包元数据 (`0.13.9`)、Ruff、Mypy 与 Pytest/覆盖率配置
├── README.md                 # 英文主文档 ([README.md](README.md))
├── README_CN.md              # 简体中文主文档（本文件）
└── UPGRADE.md                # 从 `0.6.8` 原地升级至 `0.13.9`、备份与回退指南
```

---

## 13. 核心 REST / SSE 接口总览 (`/api/v1/*`)

以下端点均已逐一对照 `src/api/app.py` 与 `src/api/v1/*.py` 路由声明核实：

| 业务域 | 方法与路由路径 | 功能说明 |
| :--- | :--- | :--- |
| **系统与日志** | `GET /api/v1/system/{health,auth-status,info,overview,metrics,diagnostics/quick-check,diagnostics/export}`、`POST/DELETE /api/v1/system/auth/session`、`POST /api/v1/system/cache/clear` | 探活与版本号 (`0.13.9`)、HttpOnly 同源会话、运行指标、脱敏诊断导出包与全层缓存清理 |
| **统一作业中心** | `GET /api/v1/jobs`、`GET /api/v1/jobs/events` | 跨采集/训练/预测的全量活动任务快照与共享 SSE 广播流 |
| **画线与预警** | `GET/POST/DELETE /api/v1/market/drawings`、`GET/POST/PATCH/DELETE /api/v1/alerts/rules`、`GET /api/v1/alerts/events`、`GET/PUT /api/v1/alerts/webhook` | 区分大小写周期画线持久化（`1M` vs `1m`）、四类本地预警规则与默认关闭的可选 Webhook |
| **调度维护与质检** | `GET/PUT /api/v1/system/schedules`、`POST /api/v1/system/schedules/{job_id}/run`、`GET /api/v1/system/quality/{summary,reports}`、`GET /api/v1/system/quarantine`、`POST /api/v1/system/quarantine/{id}/{refetch,release,dismiss}` | 自动化后台维护调度管理、数据质量审计与隔离区重拉/放行/忽略工作流 |
| **系统配置与诊断** | `GET/PUT /api/v1/system/provider-config`、`GET /api/v1/system/logs`、`GET /api/v1/system/logs/stream`、`POST /api/v1/system/logs/export` | 数据源/代理脱敏配置、SSE 实时日志推送与 `.zip`/`.txt` 诊断导出 |
| **存储运维** | `GET /api/v1/system/storage/stats`、`POST /api/v1/system/storage/compact`、`POST /api/v1/system/storage/intraday/prune` | 存储冷热指标统计、ZSTD 冷区合并压实与分时滑窗清理 |
| **行情与汇率** | `GET /api/v1/market/{profiles,securities,securities/counts,bars,quote,fx/rates}`、`POST /api/v1/market/intraday/fetch` | 6 市场配置、名录查询、K 线/报价读取、6 币种汇率及按需分时采集 |
| **自选股与在线名录** | `GET/POST/DELETE /api/v1/market/watchlist` (`?include_quotes=true`), `GET/PUT /api/v1/market/indices/config`, `GET /api/v1/market/indices/summary`, `POST /api/v1/market/securities/sync-catalog`, `GET /api/v1/market/securities/resolve`, `POST /api/v1/market/securities/register` | 自选管理与按需本地 D1 快照、Chrome 标签页式顶栏全球指数（`0–20` 项）、在线交易所名录同步与模糊证券检索注册 |
| **数据采集任务** | `GET /api/v1/acquisition/pools`、`POST /api/v1/acquisition/preflight`、`POST /api/v1/acquisition/tasks`、`GET /api/v1/acquisition/tasks/{task_id}/events` | 股票池枚举、Preflight 通道耗时评估、异步任务下发及 SSE 进度订阅 |
| **向量化分析与回测** | `GET /api/v1/analysis/{indicators,breadth,sectors,relative-performance,backtest/templates,backtest/runs/{run_id}}`、`POST /api/v1/analysis/{backtest/run,reports/export}` | 技术指标序列、市场宽度、板块轮动、多标的向量化回测（含 A 股涨跌停与 T+1 约束）、`run_id` 重放及离线 Markdown/HTML/PDF/CSV 研报导出 |
| **预测与插件竞技** | `GET /api/v1/prediction/{forecast,artifacts,walk-forward-report}`、`POST /api/v1/prediction/run`、`GET /api/v1/ml/{status,models,plugins}`、`GET /api/v1/ml/tasks/{task_id}/events`、`POST /api/v1/ml/{train,arena/run,models/prune,plugins/scan,plugins/{id}/trust,plugins/{id}/disable,plugins/{id}/self-test}`、`GET /api/v1/ml/arena/{leaderboard,export}` | 纯只读 `1D`–`20D` 预测点与统一注册表视图、静态 AST 审计、显式 SHA-256 审批与沙箱自检、ML SSE 实时推送、模型裁剪及竞技榜单导出 |
| **新闻搜索与事件研究** | `GET /api/v1/news/{providers,config,status,items,events,search,event-study,event-study/samples}`、`PUT /api/v1/news/{config,providers/{provider_id}}`、`POST /api/v1/news/{sync,test-source,brief,semantic-index/rebuild,{news_id}/analyze}`、`GET/PUT/DELETE /api/v1/llm/config`、`POST /api/v1/llm/test-connection` | 权威直连同步、100% 离线 FTS5 + `tfidf_svd` RRF 语义混合检索、Event Study 事件研究（标的市场日历优先对齐）、五维缓存研判、今日简报与主/副 LLM 管理 |
| **仓位与前向模拟** | `GET/POST/PUT/DELETE /api/v1/portfolio/accounts`、`PATCH /api/v1/portfolio/accounts/{id}/cost-method`、`GET /api/v1/portfolio/accounts/{id}/nav`、`POST /api/v1/portfolio/accounts/{id}/rebalance`、`GET/POST/PUT/DELETE /api/v1/portfolio/trades`、`POST /api/v1/portfolio/trades/import/{parse,preview,commit}`、`GET/POST /api/v1/portfolio/paper/{state,signals,fills}`、`POST /api/v1/portfolio/paper/unfreeze`、`GET /api/v1/portfolio/{summary,export,risk-config}`、`PUT /api/v1/portfolio/{risk-config,alerts/{symbol}}`、`POST /api/v1/portfolio/health-brief` | 账户与成本模式切换（`weighted_avg`/`fifo`）、历史净值归因、目标再平衡/定投、2,000 行 CSV/Excel 批量导入、追加式前向模拟台账（`is_simulation: true`）、风险阈值、预警与 AI 简报 |

---

## 14. 自动化测试、代码质检与实测基线

建议在 `.\.cache\.venv` 内执行全套验证命令：

```powershell
# Windows PowerShell 后端静态质检与离线全量测试
.\.cache\.venv\Scripts\python.exe -m ruff check config src desktop tests scripts
.\.cache\.venv\Scripts\python.exe -m mypy config src desktop
.\.cache\.venv\Scripts\python.exe -m pytest tests/ -m "not live" --no-cov -q
.\.cache\.venv\Scripts\python.exe -m desktop --self-test

# 前端严格类型检查、Vitest 单测与生产产物构建
Set-Location web
npx tsc --noEmit
npm run test
npm run build
Set-Location ..
```

```bash
# Linux / macOS 对应检查命令
.cache/.venv/bin/python -m ruff check config src desktop tests scripts
.cache/.venv/bin/python -m mypy config src desktop
.cache/.venv/bin/python -m pytest tests/ -m "not live" --no-cov -q
cd web && npx tsc --noEmit && npm run test && npm run build && cd ..
```

```python
# 验证打包后 HTML 严禁任何内联 <script> 并保留外置 theme-init.js
import pathlib, re
html = pathlib.Path("web/dist/index.html").read_text(encoding="utf-8")
assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", html, re.I)
assert pathlib.Path("web/dist/theme-init.js").exists()
```

### `v0.13.x`、`v0.12.x` 与 `v0.11.x` 核心升级摘要

* **`v0.13.9`（正式协调发布候选版，`C01`–`C15`）**：完成新闻纯函数、Hook 测试运行器（`WEBTEST -932` 行）、来源解析与覆盖/检查点 SQL 常量、行情/新闻适配器回执与采集辅助、预测输出装配与阈值策略、SSE 公共读取器（补取消后二次检查）、配置/指数/任务/提醒写操作、`BriefModalShell`（补 SSR `document` 守卫）及 `canvasUtils` 画布 HiDPI/净值回撤绘图复用（补 `setTransform` 复位），保留 `v0.13.2` 无边框桌面窗口拖动与八向缩放热修，并完成最终源码审计加固（NumPy 2.x 类型修复、SSD 覆盖率原子写入、僵尸检查点清理、只读与诊断脱敏、嵌入包 zip-slip 与固定哈希校验、Win32 64 位签名及拖拽/DPI 守卫、SSE 流释放、简报弹窗过期响应守卫及画布非有限值保护）；产品源码相对 `0.12.7` 净减 `119` 物理行 / `104` 非空行 / `693` 个 `U8` 重复位置（`130,011 → 129,892`，`-0.0915%`）；SQLite Schema 维持 **`V19`** 零迁移。

* **`v0.12.7`（正式协调发布版，`UI21`–`UI22`）**：`PortfolioPage.tsx` 风险阈值正式接入 `useFormDraft` reducer；`NewsLlmConfigForm` / `ProviderSettingsForm` 补齐晚到初值与请求序列保护；校验简/繁/英三语字典一致性（`1,865` 个键、零占位符差异）；修复 `test_alerts_and_backtest.py` 日期窗口依赖，并全仓统一升版至 **`0.12.7`**（SQLite Schema 维持 **`V19`** 零迁移）。
* **`v0.12.1`–`v0.12.6`（正确性、异步一致性与体验打磨）**：统一组合账户范围与不可变导入快照、单映射涨跌色语义；行情/预测/事件研究/多语言全链路 `createRequestGuard` + `AbortSignal` 隔离；统一任务中心权威总数与三态关窗保护；命令面板键盘/鼠标/IME 同源；1179/1180px 滞回响应式布局与专注模式；五种引导态；双层 Canvas 图表分离绘制（静止悬停不重建底图）；采集预检修订锁；50 行语义导入表与 250 行日志窗口；组合流水下钻与可选金额遮蔽；预测来源/样本外口径与冻结回测 diff；新闻/事件研究跨页往返状态。
* **`v0.11.1`–`v0.11.6`（零信任安全、`V19` 前向模拟台账与打包收口）**：纯静态 AST 扫描 + 显式 SHA-256 审批 + 独立子进程插件真沙箱、DNS Rebinding IP 固定 SSRF 防护、`MIE_VAULT_MASTER_KEY`、SQLite `V18 → V19` 追加式 `paper_*` 模拟台账与 `research_runs`、1D `open_to_open` 目标模式与 Wilder RSI/Sortino 口径对齐、`UnifiedJobsHub` 实时快照版本控制、默认简中懒加载 i18n、`ruff`/`mypy --strict` 清零、SHA-256 校验便携包构建器及只读加固 Docker Compose。
* **更早 `v0.9.x` 里程碑**：密钥保险库（DPAPI/Keyring）、只读分享模式、PIN 锁、盘中 SSE 流、四类本地预警、事件研究、离线 `tfidf_svd`+FTS5 RRF 混合检索及 CVD 色盲友好主题详见 [`docs/UX_CHANGES_0.9.x.md`](docs/UX_CHANGES_0.9.x.md) 与 [`CHANGELOG.md`](CHANGELOG.md)。

### `v0.13.9` 实测质量基线

* **后端静态质检**：`ruff check config src desktop tests scripts --no-fix` 零错误通过；`mypy --strict --explicit-package-bases config src desktop` 完成 **236** 个源码文件严格类型校验零报错（含原生 Windows 与 `--platform win32`）。
* **离线回归测试**：`pytest tests/unit tests/security -m "not live" --no-cov -q --tb=short` → **511/511 项通过**（更新 `test_desktop_portable_and_governance.py` `_FakeUser32` 左键守卫测试替身后复验通过），1 处上游警告（`StarletteDeprecationWarning`）。*默认离线门禁排除 `live` 在线行情测试。*
* **前端工程基线**：`npm run typecheck` 零报错、`vitest run` 共 **33** 个测试文件 **244** 项单测全部通过（`5.91s`，零未捕获错误）、`vite build` 与无内联脚本 CSP 巡检全部通过（`CSP_OK`，默认简中入口 7 项核心资源 gzip **`230,393` B** ≤ `235,000` B，余量 **`4,607` B**，`App.tsx` **379 行**）。
* **桌面端、旧库兼容、便携包与容器配置冒烟**：`python -m desktop --self-test`（`SELF_TEST_OK`）、隔离 `0.12.7 → 0.13.9（无缓存重启）→ 0.12.7` SQLite `V19` 往返校验（`SEED_OK` / `NEW_CYCLE_OK` / `ROLLBACK_OK`）、`scripts/build_portable_release.py --dry-run`（`DRY_RUN_OK version=0.13.9`，零文件写入）与 `docker compose config --quiet`（`COMPOSE_CONFIG_OK`）全部通过。*实机 GUI/WebView2、系统 DPI 缩放、读屏听测、便携包全量 ZIP 实打、Docker 容器启停与 `live` 在线测试未执行。*

---

## 15. 已知局限与工程边界

* **台/日/韩市场多活故障转移**：`TW`、`JP`、`KR` 市场支持按优先级在 `YahooFinanceProvider`、`StooqProvider`（日线 CSV 备源）与 `CustomHttpProvider`（受 DNS Rebinding IP 固定 SSRF 防护保护的 HTTPS JSON/CSV 自定义源）之间自动熔断故障转移；遇外网波动时仍可在设置页填写本机代理或 `MIE_PROXY_URL`。
* **云端单路线 LLM**：当前仅开放云端 OpenAI 兼容协议大模型（主/副双槽位），`local` 本地模型（`ollama`/`vllm`）处于接口预留状态（提交将由服务端以 `HTTP 422` 拦截并提示）。
* **组合回放与回测基线**：组合历史净值（`TWR` / `XIRR`）、`FIFO` 与 `weighted_avg` 成本法及多标的策略回测均在本地前复权 `DataView(adj_type="qfq")` 与 SQLite 账本上完成，零持仓外传风险。
* **广度计算与幸存者偏差**：市场涨跌广度依赖本地预置及已同步在市股票池，未囊括历史上已退市公司全部退市前序列，回测阅读需留意潜在幸存者偏差。
* **本地回环免密安全模型**：开箱运行依赖 `127.0.0.1` 回环地址绑定与 CSRF `Origin` 校验，未实现多租户登录鉴权系统，请勿在无安全反代隔离下公网开放。

---

## 16. 开源协议、研究免责声明与延伸文档

* **开源许可证**：采用 [**MIT License**](LICENSE) 开源发布。
* **免责声明**：Market Insight Engine 仅为量化数据工程、本地账本记录与可视化研究工具。页面内一切行情计算、量化模型预测点/置信区间、新闻 AI 评分以及持仓健康简报**均不构成任何财务、税务、法律或投资建议**；使用者需对自身决策独立承担全部风险。
* **关联技术文档**：
  * [README.md](README.md) — 英文主文档
  * [UPGRADE.md](UPGRADE.md) — 从 `0.6.8` 原地升级至 `0.13.9`、备份与回退指南
  * [CHANGELOG.md](CHANGELOG.md) — `v0.10.x`、`v0.11.x`、`v0.12.x` 与 `v0.13.x`（`v0.13.9`）完整变更记录
  * [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md) — Python AST 安全审计插件与 ONNX 外部序列模型开发规范
  * [.env.example](.env.example) — 完整环境变量模板
  * [pyproject.toml](pyproject.toml) — 包元数据、脚本入口与质检参数配置
