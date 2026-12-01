# Market Insight Engine (MIE)

> **当前版本：** `0.4.7`（Python `0.4.7` · 前端 `0.4.7`） · **许可证：** [MIT](LICENSE) · **English:** [README.md](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.4.7-brightgreen" alt="Version v0.4.7">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. 项目简介

**Market Insight Engine (MIE)** 是一款本地优先的模块化股票行情采集、向量化技术分析与量化预测评估终端，采用 FastAPI + Polars + DuckDB + SQLite WAL + LightGBM + React 19 技术栈构建。

* **发行版本 (`0.4.7`)**：`0.4.x` 最终体验收口版 — 内置压缩离线全市场 A 股基础名录（`src/acquisition/data/`，5,580+ 只含真实中文原名/拼音/行业）、轻量 `stock_info_a_code_name()` 优先与 BaoStock 降级实时刷新、`DataUpdateDialog` 60fps 虚拟滚动 +「刷新名录」、SQLite `name == symbol` 历史占位自动修复与防覆盖写入；以及 Windows 任务栏独立图标（`AppUserModelID` + `WM_SETICON`）、全项目彻底取消本地 API Token 认证即开即用、全链路 `CREATE_NO_WINDOW` 消除终端黑框闪烁与根目录 `MIE_Launcher.exe` 同步重编。
* **合规声明**：所有技术指标、预测点估计、区间置信度与样本外评估仅用于量化工程与学术回测研究，不构成任何投资或买卖建议。

## 2. 终端界面预览 (`v0.4.7`)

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
* **插件化预测框架与 3 秒防连点保护 (`src/models/`)**：`BasePredictor` 契约与 `mie.predictors` 入口点扩展机制，内置 `NaiveBaselinePredictor`、`MovingAverageLinearPredictor`、`LightGBMPredictor` 与 `TemplateMomentumPredictor`，无 Pickle 纯 JSON + SHA-256 完整性校验、`FeaturePipeline` 防前瞻归一化、SQLite 持久化 `prediction_tasks` 及统一 3 秒预测冷却限流 (`rate_limit_prediction`)。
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
│   ├── acquisition/          # AKShare/BaoStock 多源适配器、离线全市场名录种子、调度器与任务管理器
│   ├── analysis/             # Polars 技术指标、市场宽度、动态板块、重采样与复权
│   ├── api/                  # FastAPI 工厂 (`api.app:create_app`)、CSRF 来源校验、限流与 `/api/v1/*`（含 `/ml/status`）
│   ├── core/                 # 领域实体、25 错误码、抽象接口、实时日志流、安全工具与版本号 (`0.4.7`)
│   ├── models/               # 防泄漏特征管线、预测器契约、插件注册表与公平评估
│   ├── quality/              # 质量校验器与 2021-2027 分市场动态交易日历
│   └── storage/              # 热冷分层 ZSTD Parquet + DuckDB + SQLite WAL (V1–V4) 复合存储引擎
├── tests/                    # 精简核心离线单元测试与安全回归测试套件
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest 前端源码
├── .dockerignore             # 容器构建上下文极简过滤规则
├── .env.example              # 环境变量配置模板
├── .gitattributes            # 跨平台换行符规范
├── .gitignore                # Git 忽略规则（自动排除 `.cache/`、`web/node_modules/`、`web/dist/`、`data/`、`logs/`、`*.exe`）
├── Dockerfile                # Node 22 + Python 3.11-slim 多阶段生产镜像
├── docker-compose.yml        # 一键容器化编排 (`market-insight-engine:0.4.7`)
├── LICENSE                   # MIT 开源许可证
├── MANIFEST.in               # 源码分发打包包含规则
├── pyproject.toml            # 包元数据 (`0.4.7`)、Ruff/Mypy/Pytest 配置
├── README.md                 # 英文主文档
└── README_CN.md              # 中文主文档（本文件）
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
| `MIE_RATE_LIMIT_PREDICTION_COOLDOWN_SECONDS` | `int` | `3` | 否 | 所有模型预测、训练与对比计算接口共享的单客户统一冷却时间（`1`–`3600` 秒） |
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
| `MIE_STORAGE_COLD_BUCKET_COUNT` | `int` | `64` | 否 | 冷区确定性哈希分桶数量（`16`–`128`） |
| `MIE_STORAGE_SQLITE_CACHE_MB` | `int` | `64` | 否 | SQLite 内存页缓存大小（MB，`4`–`2048`） |
| `MIE_STORAGE_BATCH_COMMIT_SIZE` | `int` | `50` | 否 | 顺序写盘队列单批最大聚合标的数量（`1`–`1000`） |
| `MIE_STORAGE_BATCH_FLUSH_SECONDS` | `float` | `2.0` | 否 | 顺序写盘队列最大刷盘等待秒数（`0.1`–`60.0`） |
| `MIE_STORAGE_WRITE_QUEUE_MAX_SIZE` | `int` | `512` | 否 | 有界顺序写盘队列最大容量（背压保护，`8`–`10000`） |
| `MIE_STORAGE_COMPACTION_COMPRESSION` | `Literal` | `zstd` | 否 | 热冷分层 Parquet 与 Compaction 压缩算法 |
| `MIE_ACQ_PROVIDER_PRIORITY` | `list[str]` | `["akshare","baostock","tushare","custom"]` | 否 | 增量极速通道多数据源优先级链路 |
| `MIE_ACQ_HISTORY_PROVIDER_PRIORITY` | `list[str]` | `["baostock","akshare","tushare","custom"]` | 否 | 全历史冷启动慢通道数据源优先级链路 |
| `MIE_ACQ_FETCH_CONCURRENCY` | `int` | `4` | 否 | 采集任务最大并发协程数（`1`–`32`） |
| `MIE_ACQ_PROVIDER_QPS` | `float` | `2.0` | 否 | 单数据源全局 QPS 限流上限（`0.1`–`50.0`） |
| `MIE_ACQ_MIN_REQUEST_INTERVAL_SECONDS` | `float` | `0.25` | 否 | 单数据源最小请求间隔秒数（`0.0`–`30.0`） |
| `MIE_ACQ_MAX_RETRIES` | `int` | `3` | 否 | 单次拉取触发故障转移前的最大重试次数（`0`–`10`） |
| `MIE_ACQ_REQUEST_TIMEOUT_SECONDS` | `float` | `15.0` | 否 | 单次数据接口请求超时秒数（`1.0`–`120.0`） |
| `MIE_ACQ_BATCH_WRITE_LIMIT` | `int` | `500` | 否 | 极速快照批写每块最大 K 线条数上限（`1`–`10000`） |
| `MIE_ACQ_MAX_BACKFILL_YEARS` | `int` | `20` | 否 | 全历史冷启动回填最大追溯年数（`1`–`50`） |
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | 否 | 内存缓存最大条目数 |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | 否 | 缓存过期时间（秒） |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | 否 | 通用线程池大小建议 |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | 否 | 模型训练与评估并发数上限（`1`–`8`） |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | 否 | 预测任务卸载超时秒数（`5.0`–`600.0`） |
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
