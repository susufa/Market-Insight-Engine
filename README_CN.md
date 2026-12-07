# Market Insight Engine (MIE)

> **当前版本：** `0.7.7`（Python `0.7.7` · 前端 `0.7.7`） · **许可证：** [MIT](LICENSE) · **English:** [README.md](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.7.7-brightgreen" alt="Version v0.7.7">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. 项目简介

**Market Insight Engine (MIE)** 是一款本地优先的模块化股票行情采集、向量化技术分析、多模型量化预测、权威新闻 AI 研判与私密仓位核算终端，采用 FastAPI + Polars + DuckDB + SQLite WAL + LightGBM + pywebview + React 19 技术栈构建。

* **发行版本 (`0.7.7`)**：`0.7.x` 隐私安全金丝雀审计、彻底断网优雅降级、左侧导航顺位调整（`数据分析与预测 → 实时新闻 → 个人仓位 → 运行日志`）、18 矩阵全量回归与 `v0.7.7` 绿色便携总发布 — 新增 `tests/unit/test_security_privacy_audit_077.py` 验证 5 组新闻/LLM 金丝雀密钥与私密持仓金额/备注在磁盘轮转日志、内存 SSE 缓冲、诊断导出压缩包与只读接口中 100% 零泄露，并在模拟完全断网与零密钥状态下保障本地行情/预测/仓位核算全链路正常运行及精准报错分诊；调整 `MossbeamLayout.tsx` 左侧 4 大页面导航顺位；更新 `UPGRADE.md` 覆盖 SQLite V7→V10 原地无损升级；完成 18 组合全矩阵 CDP 巡检并构建及洁净室实测 `Market_Insight_Engine_v0.7.7_win64_portable.zip`。
* **发行版本 (`0.7.6`)**：个人仓位可视化看板、集中度风险软预警、三维 AI 持仓健康简报联动与左上角窗口三键放大及像素级居中精调。
* **发行版本 (`0.7.5.5`)**：新闻页 AI 报错分诊、设置弹窗居中滚动重构、预设已配置标识、去返回按钮、主/副双模型硬切断容灾、极简源码根目录自编译 `.exe` 与 README 全面校准。
* **发行版本 (`0.7.5`)**：个人仓位管理本地私密交易账本（SQLite V9 + `Decimal` 复式核算）、国内直连 / 海外代理智能分流与 AIHOT 权威 AI 新闻源 — 新增 `src/core/network_proxy.py`（`is_domestic_direct_host`、`resolve_httpx_proxy_kwargs` 强制国内直连白名单零代理流量、海外域名自动适配 `MIE_PROXY_URL` 或系统代理）；接入免 Key 国内直连 `AIHotNewsProvider`（`src/news/providers/aihot_provider.py`，支持压缩协商、`ETag` `304` 增量缓存、60s 节流与 `429`/`566`/`567` 退避）；SQLite WAL 无损升级至 Schema V9（`portfolio_accounts`、`portfolio_trades`、`portfolio_positions` 纯十进制字符串持久化）；落地纯 `decimal.Decimal` `PortfolioLedgerEngine`（`src/portfolio/`，按时间序重算 `CASH_IN/OUT`/`BUY`/`SELL`/`DIVIDEND`、超卖 `HTTP 422` 拦截、清仓归零、多币种 `FxRateService` 统一折算及区域/币种/行业暴露归因），并开放 `/api/v1/portfolio/{accounts,trades,summary,export}` 本地接口与 CSV/JSON 备份导出（严禁出境与日志泄露）。
* **发行版本 (`0.7.4`)**：AI 新闻真实性 / 重要性 / 股价反馈联动研判引擎、缓存防重复扣费与主图重大事件标记（`NewsAIAnalyzer`、`PriceReactionExtractor`、`news_analyses` 缓存与 `/api/v1/news/{brief,events,analyze}`）。
* **发行版本 (`0.7.3`)**：左侧「实时新闻」独立全页激活、首次两步引导向导与 `NewsLlmSettingsModal.tsx` 共用配置中心。
* **发行版本 (`0.7.2`)**：云端大模型统一网关（`src/llm/`）、全链路动态密钥脱敏、`LocalLLMClientStub` 本地模型预留及 `1D` 短期预测打通。
* **发行版本 (`0.7.1`)**：权威直连新闻源适配层（`Finnhub` / `AlphaVantage` / `Marketaux` / 财联社新浪 / 官方 RSS）与 SQLite Schema V8。
* **发行版本 (`0.6.1`–`0.6.8`)**：全球 6 市场实盘与全量名录同步、6 币种参考汇率、分时 K 线滑动热区与 VWAP、29 维防泄露量化特征、`TrainingTaskManager` + 模型注册表、7 家族零 Pickle 模型、Conformal 80%/95% 校准、`WalkForwardArena`、动态集成 `EnsembleQuantPredictor`、沙盒化 Python / ONNX 插件 SDK（详见 [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)）及 `v0.6.8` 便携总发布。
* **合规声明**：所有技术指标、预测点估计、区间置信度与样本外评估仅用于量化工程与学术回测研究，不构成任何投资或买卖建议。

## 2. 终端界面预览 (`v0.6.8`)

| 深石板暗色终端 (`terminal-dark.png`) | 暖纸亮色终端 (`terminal-light.png`) |
| :---: | :---: |
| ![Dark Terminal](docs/assets/screenshots/terminal-dark.png) | ![Light Terminal](docs/assets/screenshots/terminal-light.png) |

| 数据源与网络代理设置 (`provider-settings.png`) | 采集任务实时进度抽屉 (`task-progress.png`) |
| :---: | :---: |
| ![Provider Settings](docs/assets/screenshots/provider-settings.png) | ![Task Monitor](docs/assets/screenshots/task-progress.png) |

## 3. 版本功能全景 (`v0.7.7`) 与完整依赖栈

### 3.1 核心能力模块
* **全球 6 市场实盘采集、全量名录同步与 6 币种汇率服务（`src/acquisition/`、`src/core/`）**：覆盖 `CN` / `HK` / `US` / `TW` / `JP` / `KR` 真实行情（`BaoStockProvider`、`AKShareProvider` + 东财熔断切换新浪、`YahooFinanceProvider`）；内置 A 股 `5,580+` 与全球 `167` 核心种子、美/台全量名录同步、在线代码检索注册、顶栏 6 全球指数自定义及 4 级容灾 `FxRateService`（`CNY`/`USD`/`HKD`/`TWD`/`JPY`/`KRW`）。
* **机械硬盘友好的分时 K 线引擎与向量化技术分析（`src/storage/`、`src/analysis/`）**：64 分桶 ZSTD 热冷 Parquet + 只读沙盒 DuckDB + SQLite WAL（V1–V9）+ 有界顺序写盘队列 + `30s` 读取短缓存；独立分时滑动热区 `IntradayHotStore`（`1m`/`5m`/`15m`/`30m`/`60m`，`data/parquet/intraday/`，LRU 限额保护）支持按交易日重置 Polars VWAP、`MA`/`EMA`/`MACD`/`RSI`/`KDJ`/`BOLL`/`ATR`、市场宽度、板块轮动与防公式注入导出。
* **29 维防泄露量化特征、7 家族预测、动态集成与插件 SDK（`src/models/`）**：严格因果 `QuantFeaturePipeline`（`0.6.5.v1`）与 `LeakageGuard`；单并发 `TrainingTaskManager`；7 大零 Pickle 内置模型（`lightgbm`、`xgboost`、`hist_gbm`、`catboost` 降级、`ridge`、`elasticnet_vol`、`ets_arima`）、Conformal 80%/95% 区间校准（`1D`/`5D`/`10D`/`20D`）、绝对同口径 `WalkForwardArena`、动态加权 `EnsembleQuantPredictor` 及沙盒化 Python / 可选 `ONNX` 插件 SDK（详见 [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)）。
* **权威直连新闻、智能代理分流与主/副双模型容灾研判（`src/news/`、`src/llm/`）**：内置免 Key 财联社/新浪快讯、官方 AI/央行 RSS/Atom、国内直连 `AIHOT`（`ETag` 增量缓存）与 `Finnhub`/`AlphaVantage`/`Marketaux`；`src/core/network_proxy.py` 强制国内直连零代理、海外通道自动匹配代理；`FailoverCloudLLMClient` 支持主模型报错或超时 `asyncio.wait_for` 立即切断连接并无缝切换至副模型，结合 `PriceReactionExtractor` 输出五维新闻研判、今日简报与主图 `P0`/`P1` 事件标记。
* **本地私密 `Decimal` 仓位账本（`src/portfolio/`）**：SQLite V9 本地账户与成交流水重演（`BUY`/`SELL`/`DIVIDEND`/`CASH_IN`/`CASH_OUT`），全程 `decimal.Decimal` 零浮点误差核算、卖超 `HTTP 422` 拦截及脱敏 CSV/JSON 本地备份（永不出境与记入日志）。
* **纯哑光高对比终端与无边框桌面窗口壳（`web/`、`desktop/`）**：纯黑（`#000000`/`#C8F135`）与道林纸白（`#F7F5F0`/`#E86A24`）零毛玻璃双主题、严格 CSP（`script-src 'self'`）、简/繁/英三语及原生 WebView2 窗口（根目录 `MIE_Launcher.exe` 与 `python -m desktop`）。

### 3.2 完整依赖包与技术栈清单（严格核对 `pyproject.toml` 与 `web/package.json`）

| 层级 | 分类 | 依赖包清单 | 用途说明 |
| :--- | :--- | :--- | :--- |
| **Python 主依赖** | Web 服务与校验 | `fastapi>=0.115`、`uvicorn[standard]>=0.30`、`pydantic>=2.9`、`pydantic-settings>=2.5` | 本地 FastAPI 引擎、SSE 推送与强类型环境变量配置 |
| **Python 主依赖** | 存储与向量计算 | `numpy>=1.26`、`pandas>=2.0`、`polars>=1.12`、`pyarrow>=17`、`duckdb>=1.1`、`aiosqlite>=0.20` | Parquet 列式存储、DuckDB OLAP 与 SQLite WAL V1–V9 |
| **Python 主依赖** | 行情采集与 HTTP | `akshare>=1.14`、`baostock>=0.8.9`、`yfinance>=0.2.50`、`httpx>=0.27` | 多市场实盘行情、汇率服务、新闻直连与云端 LLM 请求 |
| **Python 主依赖** | 量化与机器学习 | `scikit-learn>=1.4`、`lightgbm>=4.3`、`xgboost>=2.1`、`scipy>=1.12` | 多家族量化预测、分位数区间校准与 Walk-Forward 评估 |
| **Python 主依赖** | 桌面窗口与工具 | `pywebview>=5.3`、`cachetools>=5.5`、`rich>=13.9`、`python-dotenv>=1.0`、`tzdata>=2024.1` | 开箱即用 WebView2 无边框窗口、缓存、全球时区与控制台日志 |
| **可选分组** | 编译 `.exe` (`[build]`) | `pyinstaller>=6.0`、`pillow>=10.0` | 在当前项目根目录编译 `MIE_Launcher.exe`（`pip install -e ".[build]"`） |
| **可选分组** | 扩展与开发 (`[onnx]`, `[dev]`, `[gpu]`) | `onnxruntime>=1.19`；`pytest>=8.3,<9.0`、`pytest-asyncio`、`pytest-cov`、`ruff>=0.7`、`mypy>=1.12`；`torch>=2.5` | 自定义 ONNX 模型推理插件、自动化测试静态检查与可选 GPU 扩展 |
| **前端 (`web/`)** | 运行时与图标 | `react@^19.3.1`, `react-dom@^19.3.1`, `lucide-react@^1.72.0` | 高对比度金融工作台界面与纯净矢量图标 |
| **前端 (`web/`)** | 构建与测试工具 | `vite@^8.3.8`, `typescript@^7.0.2`, `tailwindcss@^4.3.5`, `@tailwindcss/vite`, `@vitejs/plugin-react`, `vitest@^5.1.2` | 严格类型检查、无外链生产包构建与 Vitest 单元测试 |

## 4. 快速开始：极简源码从零部署并编译根目录 `MIE_Launcher.exe`

### 方式 A：本地极简源码部署与根目录自编译（Windows 推荐步骤）

> GitHub 极简源码仓库不包含 `.cache/.venv/`、`web/dist/` 或预编译二进制文件。所有虚拟环境与缓存统一收口至 `.cache/`（严禁在根目录创建 `.venv/`）。运行 `--launcher-only` **仅会在当前项目根目录生成 `MIE_Launcher.exe`**，绝不往 Windows 系统桌面写入或复制任何文件。

1. **创建 `.cache\.venv` 并一步装齐运行与 `.exe` 编译依赖**：
   ```powershell
   # Windows PowerShell（在项目根目录执行）
   python -m venv .cache\.venv
   .\.cache\.venv\Scripts\python.exe -m pip install --upgrade pip
   .\.cache\.venv\Scripts\python.exe -m pip install -e ".[build]"
   # 若需同时运行开发单测/静态检查，可改为：pip install -e ".[dev,build]"
   # 国内网络环境可附加镜像参数：-i https://pypi.tuna.tsinghua.edu.cn/simple
   Copy-Item .env.example .env
   ```
   ```bash
   # Linux / macOS
   python3 -m venv .cache/.venv
   .cache/.venv/bin/python -m pip install -e ".[dev]"
   cp .env.example .env
   ```

2. **安装前端依赖并构建静态界面产物（`web/dist/`）**：
   ```powershell
   Set-Location web
   npm install
   # 国内网络可选淘宝镜像：npm install --registry=https://registry.npmmirror.com
   npm run build
   Set-Location ..
   ```

3. **在项目根目录编译 `MIE_Launcher.exe` 并窗口模式启动**：
   ```powershell
   # 跳过重复前端构建，仅在当前项目根目录编译 MIE_Launcher.exe：
   .\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --launcher-only --skip-frontend-build

   # 自检窗口与本地端口生命周期，通过后直接双击或命令行启动：
   .\MIE_Launcher.exe --self-test
   .\MIE_Launcher.exe
   ```

4. **其他启动方式（Python 直接拉起桌面窗体或纯 Web 服务）**：
   ```powershell
   # 无需 .exe 直接以无边框窗口模式启动桌面端：
   .\.cache\.venv\Scripts\python.exe -m desktop
   .\.cache\.venv\Scripts\python.exe -m desktop --self-test
   .\.cache\.venv\Scripts\python.exe -m desktop --web-only

   # 或直接启动 FastAPI Web 后端（浏览器访问 http://127.0.0.1:8000/ui/）：
   .\.cache\.venv\Scripts\python.exe -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   ```
   ```bash
   # Linux / macOS
   .cache/.venv/bin/python -m uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   ```

   **常见报错速查表**：
   * 提示 `Missing build dependencies (pyinstaller / pillow)`：执行 `.\.cache\.venv\Scripts\python.exe -m pip install -e ".[build]"` 后重试编译。
   * 启动后端报错缺少 `web/dist/`：请先完成第 2 步 `cd web && npm install && npm run build && cd ..`。
   * **新闻 AI 研判「需要开启代理 / 请配置正确 API」**：`DeepSeek`/`通义千问`/`智谱` 与 `AIHOT`/国内财经快讯默认直连免代理；`Gemini`/`OpenAI` 等海外接口依赖本机代理或 `MIE_PROXY_URL`，推荐在模型设置中将国内直连模型配置为**副模型备选**以实现报错/超时自动容灾切换。

### 方式 B：Docker Compose 一键部署

```bash
cp .env.example .env
docker compose up -d --build
```
容器健康检查通过后访问 `http://127.0.0.1:8000/ui/`。

## 5. 工程架构与目录结构

```text
Market_Insight_Engine/
├── .github/                  # GitHub Actions CI (`ci.yml`) & Tag 自动发版 (`release.yml`)
├── config/                   # Pydantic Settings (`MIE_*` 含 `MIE_ACQ_*`)、脱敏日志与 `custom_theme.css`
├── desktop/                  # 无边框桌面窗口壳（`__main__.py`、`launcher.py`、`launcher_stub.py`、`mie_icon.ico`）
├── docs/assets/screenshots/  # 终端 UI 实机截图
├── scripts/                  # `build_portable_release.py`、`clean_cache.py` & `benchmark_hdd_storage.py`
├── src/                      # Python 后端源码（标准 src-layout）
│   ├── acquisition/          # AKShare/BaoStock/YahooFinance 多源适配器、CN+全球离线名录种子 (`global_catalog_seed.json.gz`) 与任务调度器
│   ├── analysis/             # Polars 技术指标、市场宽度、动态板块、重采样与复权
│   ├── api/                  # FastAPI 工厂 (`api.app:create_app`)、CSRF 来源校验、限流与 `/api/v1/*`
│   ├── core/                 # 领域实体、ErrorCodes 与 `LLMGatewayError`、实时日志流、安全工具、市场轮廓、汇率服务、智能代理分流与版本号 (`0.7.7`)
│   ├── llm/                  # 云端 OpenAI 兼容大模型网关、`FailoverCloudLLMClient` 双模型容灾、本地预留与双槽位密钥仓
│   ├── models/               # 因果特征管线 (`0.6.5.v1`)、多家族预测器、动态集成、插件 SDK/ONNX 适配器、分位数校准与 Walk-Forward 竞技场
│   ├── news/                 # 权威直连新闻源（含免 Key AIHOT）、五维 AI 研判与量价反馈提取器、本地密钥仓
│   ├── portfolio/            # 本地私密仓位账本、交易重放、`Decimal` 多币种核算、集中度/止盈止损软预警与三维 AI 健康简报引擎
│   ├── quality/              # 质量校验器与 2021-2027 分市场动态交易日历
│   └── storage/              # 热冷分层 ZSTD Parquet + DuckDB + SQLite WAL (V1–V10) 复合存储引擎
├── tests/                    # 核心离线单元测试、安全回归与双模型容灾测试套件
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest 前端源码 (`0.7.7`)
├── .dockerignore             # 容器构建上下文极简过滤规则
├── .env.example              # 环境变量配置模板
├── .gitattributes            # 跨平台换行符规范
├── .gitignore                # Git 忽略规则（自动排除 `.cache/`、`web/node_modules/`、`web/dist/`、`data/`、`logs/`、`*.exe`）
├── Dockerfile                # Node 22 + Python 3.11-slim 多阶段生产镜像
├── docker-compose.yml        # 一键容器化编排 (`market-insight-engine:0.7.7`)
├── LICENSE                   # MIT 开源许可证
├── MANIFEST.in               # 源码分发打包包含规则
├── pyproject.toml            # 包元数据 (`0.7.7` 含 `pywebview` 与 `[build]`)、Ruff/Mypy/Pytest 配置
├── README.md                 # 英文主文档
├── README_CN.md              # 中文主文档（本文件）
└── UPGRADE.md                # 原地升级与热维护指南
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
| `MIE_META_DB_PATH` | `Path \| None` | *（留空）* | 否 | 自定义 SQLite 元数据库路径（默认 `${MIE_DATA_ROOT}/meta.db`） |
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
| `MIE_NEWS_RETENTION_DAYS` | `int` | `90` | 否 | 本地 SQLite 新闻保留天数（`1`–`3650`，同步后自动清理过期新闻） |

## 7. 质量验证与测试

```powershell
# Windows PowerShell（使用 `.cache\.venv`）
.\.cache\.venv\Scripts\python.exe -m pytest tests/ -m "not live" --no-cov
.\.cache\.venv\Scripts\python.exe -m ruff check config src desktop tests scripts
.\.cache\.venv\Scripts\python.exe -m mypy config src desktop
.\.cache\.venv\Scripts\python.exe -m desktop --self-test
.\.cache\.venv\Scripts\python.exe scripts\build_portable_release.py --help

# 前端类型检查、Vitest 单元测试与生产环境构建
Set-Location web; npx tsc --noEmit; npm run test; npm run build; Set-Location ..
```

```bash
# Linux / macOS（在 `.cache/.venv` 下执行）
.cache/.venv/bin/python -m pytest tests/ -m "not live" --no-cov
.cache/.venv/bin/python -m ruff check config src desktop tests scripts
.cache/.venv/bin/python -m mypy config src desktop
cd web && npx tsc --noEmit && npm run test && npm run build
```

## 8. 开源许可

本项目采用 **MIT 许可证** — 详见 [LICENSE](LICENSE)。
