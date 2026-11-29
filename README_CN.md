# Market Insight Engine (MIE)

> **当前版本：** `0.3.3`（Python `0.3.3` · 前端 `0.3.3`） · **许可证：** [MIT](LICENSE) · **English:** [README.md](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.3.3-brightgreen" alt="Version v0.3.3">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. 项目简介

**Market Insight Engine (MIE)** 是一款本地优先的模块化股票行情采集、向量化技术分析与量化预测评估终端，采用 FastAPI + Polars + DuckDB + SQLite WAL + LightGBM + React 19 技术栈构建。

* **精简发行版 (`0.3.3`)**：已完成全栈精简打包与版本号对齐，涵盖暗色主打双主题终端（`v0.3.3`）、统一蓝框趋势图标与 Favicon、4 行定高可滚动全量标的选择与回车直切、K 线入库联动标目录与轻量 A 股名录同步、以及全预测计算接口统一 3 秒防连点冷却限流。
* **合规声明**：所有技术指标、预测点估计、区间置信度与样本外评估仅用于量化工程与学术回测研究，不构成任何投资或买卖建议。

## 2. 终端界面预览 (`v0.3.3`)

| 深石板暗色终端 (`terminal-dark.png`) | 暖纸亮色终端 (`terminal-light.png`) |
| :---: | :---: |
| ![Dark Terminal](docs/assets/screenshots/terminal-dark.png) | ![Light Terminal](docs/assets/screenshots/terminal-light.png) |

| 数据源与网络代理设置 (`provider-settings.png`) | 采集任务实时进度抽屉 (`task-progress.png`) |
| :---: | :---: |
| ![Provider Settings](docs/assets/screenshots/provider-settings.png) | ![Task Monitor](docs/assets/screenshots/task-progress.png) |

## 3. 核心特性

* **暗色主打双主题交互终端 (`web/`)**：React 19 + TypeScript + Vite 8 架构，外部 CSP 合规 `theme-init.js`、全局 `ErrorBoundary`、中文友好错误映射层、4 行定高可拖拽滚动全量搜索下拉框与回车直切代码、自选股标签栏以及高 DPI Canvas K 线 + 80%/95% 预测不确定性扇形区间。
* **解耦行情采集与目录联动 (`src/acquisition/`)**：`AKShareProvider` 优先走轻量全量 A 股名录 `stock_info_a_code_name()`（异常平滑回退 `stock_zh_a_spot_em`）+ `BarNormalizer` 单次换算防重复、K 线落盘自动补充 `securities` 占位并支持启动自动从 `bar_coverage` 回填、SQLite WAL 断点续传任务 + SSE 实时进度流、SSRF 防护连通性测试、多市场调度器与 2021–2027 交易日历。
* **复合本地存储 (`src/storage/`)**：原子 Apache Parquet 分区 + 只读沙盒化 DuckDB OLAP 查询 + SQLite WAL 元数据（`schema_migrations` V1/V2、`watchlist`、`prediction_tasks`、`sector_constituents`、`trading_calendar` 与审计日志）。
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

1. **创建 `.cache/venv`（Python 3.11+）并安装依赖**：
   ```powershell
   # Windows PowerShell
   python -m venv .cache\venv
   .\.cache\venv\Scripts\Activate.ps1
   pip install -e ".[dev]"
   Copy-Item .env.example .env
   ```
   ```bash
   # Linux / macOS
   python3 -m venv .cache/venv
   source .cache/venv/bin/activate
   pip install -e ".[dev]"
   cp .env.example .env
   ```

2. **构建前端静态产物 (`web/dist/`)**：
   ```bash
   cd web
   npm install
   npm ci
   npm run build
   cd ..
   ```

3. **启动后端与终端服务**：
   ```bash
   uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
   # 或直接运行：mie-api
   ```
   - Web 终端：`http://127.0.0.1:8000/ui/`
   - 健康检查：`http://127.0.0.1:8000/api/v1/system/health`
   - OpenAPI 文档（仅 `development`）：`http://127.0.0.1:8000/docs`
   - 独立采集 CLI：`python -m acquisition.cli health`（或 `mie-acquire health`）

## 5. 工程架构与目录结构

```text
Market_Insight_Engine/
├── .github/                  # GitHub Actions CI (`ci.yml`) 与 Tag 自动发版 (`release.yml`)
├── config/                   # Pydantic Settings (MIE_*) 与结构化日志脱敏配置
├── docs/assets/screenshots/  # 终端 UI 实机截图
├── scripts/clean_cache.py    # 安全清理 `.cache/` 工具脚本
├── src/                      # Python 后端源码（标准 src-layout）
│   ├── acquisition/          # 数据源、单次换算规范化、多市场调度器、CLI 与任务管理器
│   ├── analysis/             # Polars 技术指标、市场宽度、动态板块、重采样与复权
│   ├── api/                  # FastAPI 工厂 (`api.app:create_app`)、鉴权、限流与 `/api/v1/*`
│   ├── core/                 # 领域实体、25 错误码、抽象接口、安全工具与版本号 (`0.3.3`)
│   ├── models/               # 防泄漏特征管线、预测器契约、插件注册表与公平评估
│   ├── quality/              # 质量校验器与 2021-2027 分市场动态交易日历
│   └── storage/              # Parquet + DuckDB + SQLite WAL (V1/V2) 复合存储引擎
├── tests/                    # 精简核心离线单元测试与安全回归测试套件
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest 前端
├── .dockerignore             # 容器构建上下文极简过滤规则
├── .env.example              # 环境变量配置模板
├── .gitattributes            # 跨平台换行符规范
├── .gitignore                # Git 仓库忽略规则
├── Dockerfile                # Node 22 + Python 3.11-slim 多阶段生产镜像
├── docker-compose.yml        # 一键容器化编排 (`market-insight-engine:0.3.3`)
├── LICENSE                   # MIT 开源许可证
├── MANIFEST.in               # 源码分发打包包含规则
├── pyproject.toml            # 包元数据 (`0.3.3`)、Ruff/Mypy/Pytest 配置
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
| `MIE_API_TOKEN` | `SecretStr` | *(自动生成)* | **是** | 静态 Bearer Token；留空则生成 `.cache/runtime/api_token` |
| `MIE_AUTH_REQUIRE_FOR_READS` | `bool` | `false` | 否 | 开发/测试环境读取接口是否强制认证（生产/未知环境恒为 `true`） |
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
| `MIE_CACHE_MAX_SIZE` | `int` | `256` | 否 | 内存缓存最大条目数 |
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | 否 | 缓存过期时间（秒） |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | 否 | 通用线程池大小建议 |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | 否 | 模型训练与评估并发数上限（`1`–`8`） |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | 否 | 预测任务卸载超时秒数（`5.0`–`600.0`） |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | 否 | CPU 调度保护阈值（`10.0`–`100.0`） |
| `MIE_ENABLE_GPU` | `bool` | `false` | 否 | GPU 算力加速开关 |

## 7. 质量验证与测试

```bash
# 后端离线测试、静态规范检查与严格类型检查
pytest tests/ -m "not live" --no-cov
ruff check src tests config scripts
mypy src

# 前端类型检查、Vitest 单元测试与生产环境构建
cd web && npx tsc --noEmit && npm run test && npm run build
```

## 8. 开源许可

本项目采用 **MIT 许可证** — 详见 [LICENSE](LICENSE)。
