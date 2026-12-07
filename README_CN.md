# Market Insight Engine (MIE)

> **当前版本：** `0.7.7`（Python `0.7.7` · 前端 `0.7.7`） · **开源协议：** [MIT](LICENSE) · **English:** [README.md](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.7.7-000000?labelColor=C8F135&style=flat-square" alt="Version v0.7.7">
  <img src="https://img.shields.io/badge/Python-3.11%2B-1F2937?style=flat-square" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/Node.js-20.19%2B%20%7C%2022%20LTS-339933?style=flat-square" alt="Node.js 20.19+ or 22 LTS">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688?style=flat-square" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-20232A?style=flat-square" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-2EE59D?style=flat-square" alt="License MIT">
</p>

## 1. 项目定位与核心设计 (`v0.7.7`)

**Market Insight Engine (MIE) `v0.7.7`** 是一款面向桌面端与本地 Web 工作台的**本地优先（Local-First）、隐私安全、模块化股票行情分析、量化预测、权威新闻 AI 研判与个人私密仓位管理终端**。

工程架构由轻量 Windows 原生桌面壳（`pywebview` / `MIE_Launcher.exe`）、异步 `FastAPI` 引擎、机械硬盘友好的冷热分层存储（`ZSTD Parquet` + 只读沙盒 `DuckDB` + `SQLite WAL Schema V1–V10`）、防未来函数泄露多家族预测管线、免 Key / 密钥双轨直连财经新闻源与主/副双云端大模型容灾网关、纯 `decimal.Decimal` 本地私密仓位账本，以及纯哑光高对比 `React 19` 终端共同构成。

* **100% 本地隐私与零遥测**：历史 K 线、SQLite 数据库、第三方 API 密钥及个人账户持仓账本全部仅保存在本机磁盘，内存与磁盘日志及诊断导出包经过 `SecretRedactingFilter` 全链路动态脱敏。
* **严禁通用网页搜索拼凑**：新闻来源严格锁定在官方 RSS/Atom、国内财经直连电报、免 Key `AIHOT` 与白名单财经资讯接口。
* **纯研究与工程用途声明**：所有技术指标、预测点估计、区间置信度、Walk-Forward 榜单、AI 新闻研判及持仓健康简报仅用于量化工程与学术研究，**绝不构成任何投资或买卖建议**。

---

## 2. 实机终端预览 (`v0.7.7`)

| 深石板暗色终端（`#000000` / `#C8F135`） | 暖纸亮色终端（`#F7F5F0` / `#E86A24`） |
| :---: | :---: |
| ![Dark Slate Terminal](docs/assets/readme/dashboard-dark.png) | ![Warm Paper Light Theme](docs/assets/readme/dashboard-light.png) |

| 实时权威新闻与五维 AI 研判工作台 | 本地私密多币种仓位与集中度风险看板 |
| :---: | :---: |
| ![Authoritative Live News Workspace](docs/assets/readme/news-workspace.png) | ![Private Portfolio Dashboard](docs/assets/readme/portfolio-dashboard.png) |

| 全球 6 市场行情采集与预置股票池弹窗 | 居中滚动新闻源与主/副大模型设置弹窗 |
| :---: | :---: |
| ![Global Data Acquisition Modal](docs/assets/readme/data-acquisition-monitor.png) | ![News and Dual-LLM Settings Modal](docs/assets/readme/settings-providers.png) |

---

## 3. 核心能力与全球 6 市场真实通道说明

### 3.1 全球 6 市场覆盖与实盘源路由（`src/acquisition/`、`src/core/`）

| 区域 | 涵盖市场 / 交易所 | 标准后缀规范 | 币种 | 交易所时区 | 离线名录种子与在线名录同步 | 实际行情数据源路由策略 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **CN** | 中国内地（`SSE`、`SZSE`、`BSE`） | `.SH`、`.SZ`、`.BJ` | `CNY` | `Asia/Shanghai` | 内置 **`5,588`** 只 A 股/指数种子（`cn_a_catalog_seed.json.gz`） | `BaoStockProvider` → `AKShareProvider`（东财熔断自动切换新浪）→ `YahooFinanceProvider` |
| **HK** | 中国香港（`HKEX`） | `.HK` | `HKD` | `Asia/Hong_Kong` | 含于 **`167`** 条全球核心种子（`global_catalog_seed.json.gz`） | `YahooFinanceProvider` ↔ `AKShareProvider`（不走 BaoStock） |
| **US** | 美国（`NYSE`、`NASDAQ`） | `.US`、`.NYSE`、`.NASDAQ`、`.N`、`.O` | `USD` | `America/New_York` | 含于全球种子 + 支持 **NASDAQ Trader / SEC EDGAR** 全量在线同步 | `YahooFinanceProvider` ↔ `AKShareProvider`（不走 BaoStock） |
| **TW** | 中国台湾（`TWSE`、`TPEX`） | `.TW`、`.TWO` | `TWD` | `Asia/Taipei` | 含于全球种子 + 支持 **TWSE / TPEx OpenAPI** 在线名录同步 | `YahooFinanceProvider` *（当前仅单上游源）* |
| **JP** | 日本（`TSE`） | `.T`、`.JP` | `JPY` | `Asia/Tokyo` | 含于全球核心种子名录 | `YahooFinanceProvider` *（当前仅单上游源）* |
| **KR** | 韩国（`KRX`） | `.KS`、`.KQ`、`.KR` | `KRW` | `Asia/Seoul` | 含于全球核心种子名录 | `YahooFinanceProvider` *（当前仅单上游源）* |

* **按需分时 K 线滑窗热区（`IntradayHotStore`）**：支持 `1m`、`5m`、`15m`、`30m`、`60m`、`1h` 单标的按需拉取，落盘于 `data/parquet/intraday/` 并受 LRU 标的数与容量上限保护，支持按交易日重置 Polars VWAP 计算。
* **4 级容灾 reference FX 汇率服务（`FxRateService`）**：支持 `CNY`、`USD`、`HKD`、`TWD`、`JPY`、`KRW` 互转，依次按 Yahoo 现汇 → `open.er-api.com` → 本地磁盘过期缓存（`fx_rates_cache.json`）→ 静态离线兜底表自动降级。

### 3.2 分层存储、向量化技术分析、量化预测与插件生态

* **机械硬盘友好的存储引擎**：64 哈希分桶 `ZSTD` 热冷分层 Parquet + 有界顺序异步写盘队列（`WriteQueue`）+ 只读沙盒 `DuckDB` OLAP + `SQLite WAL`（`Schema V1–V10`）+ `30s` 读取短缓存（`ShortTTLCache`）。
* **向量化指标与安全导出**：基于 Polars 高速计算 `MA`、`EMA`、`MACD`、`RSI`、`KDJ`、`BOLL`、`ATR`、VWAP、全市场涨跌广度、行业轮动、`QFQ`/`HFQ` 复权及防公式注入 CSV/Markdown/JSON 导出。
* **严格因果 29 维量化特征管线（`0.6.5.v1`）**：受 `LeakageGuard` 强制核验（`gap >= horizon` 与前缀因果不变性 `< 1e-12`）。
* **7 大内置模型家族 + 动态集成 + 自定义插件 SDK**：
  * 内置模型（`src/models/predictors/factory.py`）：`lightgbm`、`xgboost`、`hist_gbm`、`catboost`（未装包时自动降级 `hist_gbm`）、`ridge`、`elasticnet_vol`、`ets_arima`，以及动态加权集成 `ensemble_quant_model`。
  * 预测周期与区间校准：完整支持 `1D` / `5D` / `10D` / `20D` 预测点估计及 Walk-Forward OOS `Conformal` `80%` / `95%` 置信扇形带。
  * `WalkForwardArena` 与沙盒扩展：单并发训练调度队列（`TrainingTaskManager`）、绝对同口径公平竞技场、零 Pickle 纯文本/JSON 工件序列化、AST 静态审计 Python SDK 插件（`data/models/custom/*.py`）以及 SHA-256 核验轻量 CPU `ONNXSequencePredictor` 推理包（详见 [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md)）。

### 3.3 权威新闻研判、双模型容灾、私密仓位账本与终端壳

* **四大功能主页面（`web/`、`desktop/`）**：左侧 56px 极简导轨按 **`数据分析与预测 → 实时新闻 → 个人仓位 → 运行日志`** 排列；顶栏固定 6 大全球自定义指数与在线标的检索；纯黑（`#000000`/`#C8F135`）与道林纸白（`#F7F5F0`/`#E86A24`）纯哑光零毛玻璃双主题；简/繁/英三语；严格 CSP（`script-src 'self'`）与无边框 `16:10` `pywebview` 桌面窗口（`MIE_Launcher.exe` 或 `python -m desktop`）。
* **100% 本地私密仓位账本（`src/portfolio/`）**：基于 SQLite `V9–V10` 与纯 `decimal.Decimal` 复式记账，按时间序确定性重算 `BUY`、`SELL`、`DIVIDEND`、`CASH_IN`、`CASH_OUT` 流水（卖超精确 `HTTP 422` 拦截，清仓归零零浮点误差），提供多币种统一折算、集中度超仓/止盈止损温和预警及三维联动（「持仓 × 量化预测 × 近 24h 新闻」）AI 健康简报。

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

    STORE["分层本地存储引擎<br/>ZSTD Parquet (热区/64桶冷区/分时滑窗) · 只读 DuckDB · SQLite WAL Schema V1-V10"]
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
| **Python 核心** | 数据与存储 | `numpy>=1.26`、`pandas>=2.0`、`polars>=1.12`、`pyarrow>=17`、`duckdb>=1.1`、`aiosqlite>=0.20` | Parquet 列式存储、SQLite WAL `V1–V10`、DuckDB 查询 |
| **Python 核心** | 行情与 HTTP | `akshare>=1.14`、`baostock>=0.8.9`、`yfinance>=0.2.50`、`httpx>=0.27` | 全球 6 市场行情、汇率、直连新闻与异步大模型请求 |
| **Python 核心** | 量化机器学习 | `scikit-learn>=1.4`、`lightgbm>=4.3`、`xgboost>=2.1`、`scipy>=1.12` | 多家族量化预测、分位数区间校准与回测评测 |
| **Python 核心** | 桌面壳与工具 | `pywebview>=5.3`、`cachetools>=5.5`、`rich>=13.9`、`python-dotenv>=1.0`、`tzdata>=2024.1` | 原生 WebView2 窗口、内存缓存、全球时区与日志格式化 |
| **可选分组** | `[build]` | `pyinstaller>=6.0`、`pillow>=10.0` | 在当前根目录自编译极薄 `MIE_Launcher.exe` 与图标转换 |
| **可选分组** | `[onnx]` / `[ml]` / `[gpu]` | `onnxruntime>=1.19`；`scikit-learn>=1.5`、`lightgbm>=4.5`；`torch>=2.5` | 按需启用外部导出的 `.onnx` 深度学习推理包与扩展 |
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
.\.cache\.venv\Scripts\python.exe -m pip install -e ".[build]"
# 若需运行开发测试/静态检查，可安装开发完整组：
# .\.cache\.venv\Scripts\python.exe -m pip install -e ".[dev,build]"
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

> **跨平台前端锁文件特别说明**：本仓库 `web/package-lock.json` 默认在 Windows 环境下生成。当您在 **Linux 或 macOS** 上从零构建前端时，请先删除旧锁文件与 `node_modules` 再执行 `npm install`（需 **Node 20.19+ 或 22 LTS**），以便 npm 正确拉取当前平台对应的原生编译器二进制包（如 `@rolldown/binding-linux-x64-gnu`）：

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

### 7.3 Windows 绿色便携免安装版（`Market_Insight_Engine_v0.7.7_win64_portable.zip`）

1. 解压便携压缩包至任意有写入权限的本地文件夹（内含极薄 `MIE_Launcher.exe`、独立 `runtime/python-embed/` 与外置明文 `src/`、`desktop/`、`config/`、`web/dist/`、`docs/`）。
2. 双击 `MIE_Launcher.exe` 即可开箱启动，无需提前安装 Python 或 Node.js。
3. **免重编热维护说明**：
   * 直接编辑 `config/custom_theme.css` 并刷新界面即可即时生效（`Cache-Control: no-cache`）。
   * 直接修改外置 `src/` 或 `desktop/` 内 `.py` 文件后重启 `MIE_Launcher.exe` 即可生效。
   * 从 `0.6.8` 等早期版本原地覆盖升级，请参阅 [`UPGRADE.md`](UPGRADE.md)（支持 `meta.db` SQLite `V7 → V10` 无损自动升级）。

### 7.4 Docker Compose 一键容器化运行

```bash
cp .env.example .env
docker compose up -d --build
```

容器健康检查（`/api/v1/system/health`）就绪后访问 `http://127.0.0.1:8000/ui/`。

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

### 9.1 关于 `MIE_API_TOKEN` 与本地免密模式的安全说明

* Market Insight Engine 桌面版与本地 Web 版当前运行在 **`127.0.0.1` 本机免密模式**：`MIE_API_TOKEN` 与 `MIE_AUTH_REQUIRE_FOR_READS` 为兼容性预留配置项（`effective_auth_require_for_reads` 恒为 `false`）；写接口安全边界由本机回环绑定（`MIE_HOST=127.0.0.1`）、`TrustedHostMiddleware`（`MIE_ALLOWED_HOSTS`）与状态变更请求的 CSRF `Origin` / `Sec-Fetch-Site` 严格校验（`require_auth`）共同保障。
* **安全红线**：**切勿**在未前置可信反向代理与认证网关的情况下直接将 `MIE_HOST=0.0.0.0` 暴露到不可信局域网或公网！

### 9.2 全部 59 项核心环境变量清单（与 `Settings` 逐一核对）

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
| `MIE_API_TOKEN` | `SecretStr \| None` | *（留空）* | **是** | 兼容性预留令牌字段（本地免密模式默认不校验 Bearer Token，严禁直接公网暴露） |
| `MIE_AUTH_REQUIRE_FOR_READS` | `bool` | `false` | 否 | 兼容性预留读认证开关（`effective_auth_require_for_reads` 恒为 `false`） |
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

*（如未在界面表单保存密钥，新闻与云端 LLM 模块亦支持读取可选环境变量：`MIE_FINNHUB_API_KEY`、`MIE_ALPHAVANTAGE_API_KEY`、`MIE_MARKETAUX_API_KEY`、`MIE_LLM_PROVIDER_PRESET`、`MIE_LLM_BASE_URL`、`MIE_LLM_MODEL_NAME`、`MIE_LLM_API_KEY`。）*

---

## 10. 权威直连新闻、双模型自动容灾与智能代理分流

* **权威白名单新闻源（`src/news/governance.py`）**：
  * **3 条免 Key 官方/直连渠道**：`cn_finance_wire`（财联社 7x24 电报 / 新浪财经）、`authoritative_feeds`（禁外链实体防 XXE 解析的官方 RSS/Atom：OpenAI、NVIDIA Blog、Hugging Face、Federal Reserve、SEC、ECB、HKMA）与 `aihot`（`aihot.news`，支持 gzip/br 压缩协商、`ETag` `304` 增量缓存与 >= 60s 节流保护）。
  * **3 条可选结构化财经密钥渠道**：`finnhub`、`alphavantage`、`marketaux`（凭证仅存本地 `data/config/news_providers.json`）。
  * 任何通用网页搜索引擎尝试均被策略防火墙以 `HTTP 422` 拦截。
* **主/副双模型超时硬取消切换（`src/llm/cloud_client.py`）**：
  * 完全基于 `httpx` 原生实现（零重型大模型 SDK 膨胀），内置 `deepseek`、`dashscope`、`openai`、`gemini_compat`、`zhipu`、`custom` 预设；`local`（`ollama`/`vllm`）在 `0.7.x` 保持 `LocalLLMClientStub` 预留并返回 `HTTP 422`。
  * `FailoverCloudLLMClient` 在主模型超过 `failover_timeout_seconds` 或返回连通错误时通过 `asyncio.wait_for` 立即硬切断连接并无缝切换至副模型，结合 `llm_invalid_api` / `llm_network_proxy_required` 输出中文可操作分诊指引。
* **国内直连 / 海外代理分流（`src/core/network_proxy.py`）**：`cls.cn`、`sina.com.cn`、`eastmoney.com`、`sse.com.cn`、`szse.cn`、`bse.cn`、`aihot.news`、`baostock.com` 及国内大模型域（`api.deepseek.com`、`dashscope.aliyuncs.com`、`open.bigmodel.cn`、`api.moonshot.cn`、`api.baichuan-ai.com`、`ark.cn-beijing.volces.com`）与回环地址强制直连（`proxy=None, trust_env=False`），海外通道自动遵循 `MIE_PROXY_URL` 或系统代理。

---

## 11. 数据源路由策略与质量可靠性保障

* **A 股与内地指数**：以 `BaoStockProvider` 为高稳定主力，`AKShareProvider` 若遇东方财富 `push2` 断连或限流即刻进入冷却熔断（`MIE_ACQ_EM_COOLDOWN_SECONDS=300`）并自动切往新浪财经同构源，`YahooFinanceProvider` 兜底。
* **港股与美股**：严格绕开 BaoStock，仅在 `YahooFinanceProvider` 与 `AKShareProvider` 间调度。
* **台 / 日 / 韩市场**：当前统一调度单一上游 `YahooFinanceProvider`。
* **入库质量防线（`src/quality/validator.py`）**：每次采集均经过高开低收顺序、涨跌幅度、指数点位量级校验（`check_index_price_plausibility` 防止个股假名混淆）与动态交易日历缺口核查；通过标记 `PASS` 写入分层储仓，致命畸变数据转入 `quarantine/`。

---

## 12. 工程目录结构总览

```text
Market_Insight_Engine/
├── .github/                  # GitHub Actions CI (`ci.yml`) 与 Tag 发版流水线 (`release.yml`)
├── config/                   # `settings.py` (MIE_*)、`logging_config.py` (动态密钥脱敏)、`custom_theme.css`
├── desktop/                  # `pywebview` 桌面窗口壳 (`__main__.py`、`launcher.py`、`launcher_stub.py`、`bridge.py`、`display.py`、`preflight.py`、`server.py`、`single_instance.py`、`assets/mie_icon.ico`)
├── docs/
│   ├── assets/readme/        # 文档实机截图资产 (6 张 PNG)
│   └── CUSTOM_MODEL_PLUGIN_SDK_CN.md
├── scripts/                  # `build_portable_release.py`、`clean_cache.py`、`benchmark_hdd_storage.py`
├── src/                      # 标准 src-layout 后端源码
│   ├── acquisition/          # 行情适配器 (`akshare`, `baostock`, `yahoo`, `mock`)、离线种子、名录同步、CLI 与任务管理器
│   ├── analysis/             # Polars 技术指标、市场宽度、板块轮动、相对强弱、重采样与复权
│   ├── api/                  # FastAPI 工厂 (`api.app:create_app`)、CSRF 来源防线、限流与 `/api/v1/*` 路由
│   ├── core/                 # 领域实体、错误码、`fx_service`、SSE 日志缓冲、`market_profile`、`network_proxy`、安全防线与版本号 (`0.7.7`)
│   ├── llm/                  # 云端 OpenAI 兼容客户端、`FailoverCloudLLMClient`、本地预留存根与密钥仓
│   ├── models/               # 29 维防泄露特征、Conformal 区间校准、7+1 模型、`WalkForwardArena`、Python/ONNX 插件 SDK 与模板
│   ├── news/                 # 6 大权威新闻通道 (`aihot` + 5 核心)、五维 AI 研判与量价反馈提取器
│   ├── portfolio/            # 纯 Decimal 本地仓位账本、多币种估值、集中度/止盈止损预警与三维 AI 健康简报
│   ├── quality/              # 2021–2027 分市场交易日历与 K 线数据质量校验器
│   └── storage/              # `CompositeStorageEngine` (热/64 桶冷区/分时滑窗 Parquet、只读 DuckDB、SQLite WAL `V1–V10`、写队列)
├── tests/                    # 自动化安全与离线单元测试套件 (`tests/security/` 与 `tests/unit/`)
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest 前端工程 (`0.7.7`)
├── .dockerignore             # 容器上下文忽略规则
├── .env.example              # 核对一致的 59 项环境变量模板
├── .gitattributes            # 跨平台换行符规范
├── .gitignore                # Git 忽略 `.cache/`、`data/`、`logs/`、`web/node_modules/`、`web/dist/`、`*.exe` 等
├── Dockerfile                # Node 22 Alpine + Python 3.11-slim (`libgomp1`) 多阶段构建
├── docker-compose.yml        # 一键容器编排 (`market-insight-engine:0.7.7`)
├── LICENSE                   # MIT 开源许可证
├── MANIFEST.in               # 源码分发打包规则
├── pyproject.toml            # Python 包元数据 (`0.7.7`)、Ruff、Mypy 与 Pytest 配置
├── README.md                 # 英文主文档 ([README.md](README.md))
├── README_CN.md              # 简体中文主文档（本文件）
└── UPGRADE.md                # 从 `0.6.8` 原地无损升级与热定制指南
```

---

## 13. 核心 REST / SSE 接口总览 (`/api/v1/*`)

以下端点均已逐一对照 `src/api/app.py` 与 `src/api/v1/*.py` 路由声明核实：

| 业务域 | 方法与路由路径 | 功能说明 |
| :--- | :--- | :--- |
| **系统与日志** | `GET /api/v1/system/health`、`GET /api/v1/system/info`、`GET /api/v1/system/overview` | 探活与版本号 (`0.7.7`)、运行态信息、全库与目录概览 |
| **系统配置与诊断** | `GET/PUT /api/v1/system/provider-config`、`GET /api/v1/system/logs`、`GET /api/v1/system/logs/stream`、`POST /api/v1/system/logs/export` | 数据源/代理脱敏配置、SSE 实时日志推送与 `.zip`/`.txt` 诊断导出 |
| **存储运维** | `GET /api/v1/system/storage/stats`、`POST /api/v1/system/storage/compact`、`POST /api/v1/system/storage/intraday/prune` | 存储冷热指标统计、ZSTD 冷区合并压实与分时滑窗清理 |
| **行情与汇率** | `GET /api/v1/market/{profiles,securities,securities/counts,bars,quote,fx/rates}`、`POST /api/v1/market/intraday/fetch` | 6 市场配置、名录查询、K 线/报价读取、6 币种汇率及按需分时采集 |
| **自选股与在线名录** | `GET/POST/DELETE /api/v1/market/watchlist`、`GET/PUT /api/v1/market/indices/config`、`GET /api/v1/market/indices/summary`、`POST /api/v1/market/securities/sync-catalog`、`GET /api/v1/market/securities/resolve`、`POST /api/v1/market/securities/register` | 自选管理、顶栏 6 指数定制、在线交易所名录同步与模糊证券检索注册 |
| **数据采集任务** | `GET /api/v1/acquisition/pools`、`POST /api/v1/acquisition/preflight`、`POST /api/v1/acquisition/tasks`、`GET /api/v1/acquisition/tasks/{task_id}/events` | 股票池枚举、Preflight 通道耗时评估、异步任务下发及 SSE 进度订阅 |
| **向量化分析** | `GET /api/v1/analysis/{indicators,breadth,sectors,relative-performance}` | 技术指标序列、全市场宽度、板块热点轮动及基准相对走势 |
| **预测与插件竞技** | `GET /api/v1/prediction/forecast`、`POST /api/v1/prediction/run`、`GET /api/v1/ml/plugins`、`POST /api/v1/ml/plugins/scan`、`POST /api/v1/ml/train`、`POST /api/v1/ml/arena/run`、`GET /api/v1/ml/arena/{leaderboard,export}` | `1D`–`20D` 预测点与置信区间、Python/ONNX 插件 AST 扫描审计、模型训练与竞技榜单导出 |
| **新闻与大模型** | `GET /api/v1/news/{providers,config,status,items,events}`、`PUT /api/v1/news/{config,providers/{provider_id}}`、`POST /api/v1/news/{sync,test-source,brief,{news_id}/analyze}`、`GET/PUT/DELETE /api/v1/llm/config`、`POST /api/v1/llm/test-connection` | 权威直连同步、列表过滤、五维缓存研判、今日简报、主图事件与主/副 LLM 管理 |
| **个人私密仓位** | `GET/POST/PUT/DELETE /api/v1/portfolio/accounts`、`GET/POST/PUT/DELETE /api/v1/portfolio/trades`、`GET /api/v1/portfolio/{summary,export,risk-config}`、`PUT /api/v1/portfolio/{risk-config,alerts/{symbol}}`、`POST /api/v1/portfolio/health-brief` | 账户及成交流水维护、多币种资产汇总、CSV/JSON 备份、风险阈值、止盈止损预警与 AI 健康简报 |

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

### `v0.7.7` 实测质量基线

* **后端静态质检**：`ruff check config src desktop tests scripts` 零错误通过；`mypy config src desktop` 完成 134 个源码文件严格类型校验零报错。
* **离线回归测试集**：`pytest tests/ -m "not live" --no-cov` 共包含 **283** 项离线单元测试与隐私安全/容灾/账本专项验证（55 个测试模块）；*默认离线 CI 门禁按 `-m "not live"` 排除依赖外部实时行网的测试项。*
* **前端工程基线**：`npx tsc --noEmit` 零报错、`vitest run` 共 15 个测试文件 52 项单测全部通过、`vite build` 与无内联脚本 CSP 巡检全部通过。

---

## 15. 已知局限与工程边界

* **台/日/韩市场当前仅接单源**：`TW`、`JP`、`KR` 行情目前仅走单一上游 `YahooFinanceProvider`（无离线本地券商备用通道）；遇外网波动时可在设置页填写本机代理或 `MIE_PROXY_URL`。
* **`0.7.x` 云端单路线 LLM**：当前仅开放云端 OpenAI 兼容协议大模型（主/副双槽位），`local` 本地模型（`ollama`/`vllm`）处于接口预留状态（提交将由服务端以 `HTTP 422` 拦截并提示）。
* **组合净值走势局限**：个人仓位中心侧重精确 `Decimal` 多币种净值总览、仓位比例、集中度与止盈止损软提醒及历史流水账本，历史每日组合净值模拟回放曲线不在当前版本渲染范围内。
* **广度计算与幸存者偏差**：市场涨跌广度依赖本地预置及已同步在市股票池，未囊括历史上已退市公司全部退市前序列，回测阅读需留意潜在幸存者偏差。
* **本地回环免密安全模型**：开箱运行依赖 `127.0.0.1` 回环地址绑定与 CSRF `Origin` 校验，未实现多租户登录鉴权系统，请勿在无安全反代隔离下公网开放。

---

## 16. 开源协议、研究免责声明与延伸文档

* **开源许可证**：采用 [**MIT License**](LICENSE) 开源发布。
* **免责声明**：Market Insight Engine 仅为量化数据工程、本地账本记录与可视化研究工具。页面内一切行情计算、量化模型预测点/置信区间、新闻 AI 评分以及持仓健康简报**均不构成任何财务、税务、法律或投资建议**；使用者需对自身决策独立承担全部风险。
* **关联技术文档**：
  * [README.md](README.md) — 英文主文档
  * [UPGRADE.md](UPGRADE.md) — 从 `0.6.8` 等版本原地无损升级与热修改说明
  * [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md) — Python AST 安全审计插件与 ONNX 外部序列模型开发规范
  * [.env.example](.env.example) — 完整环境变量模板
  * [pyproject.toml](pyproject.toml) — 包元数据、脚本入口与质检参数配置
