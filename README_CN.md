# Market Insight Engine (MIE)

> **当前版本：** `0.3.0`（Python `0.3.0` · 前端 `0.3.0`） · **许可证：** [MIT](LICENSE) · **English:** [README.md](README.md)

<p align="center">
  <img src="https://img.shields.io/badge/Version-v0.3.0-brightgreen" alt="Version v0.3.0">
  <img src="https://img.shields.io/badge/Python-3.11%2B-blue" alt="Python 3.11+">
  <img src="https://img.shields.io/badge/FastAPI-0.115%2B-009688" alt="FastAPI">
  <img src="https://img.shields.io/badge/React-19-61DAFB" alt="React 19">
  <img src="https://img.shields.io/badge/License-MIT-green" alt="License MIT">
</p>

## 1. 项目简介

**Market Insight Engine (MIE)** 是一个本地优先的模块化量化行情获取、技术分析、预测模型插件化扩展与可视化终端工作台，基于 FastAPI、Polars、DuckDB、SQLite WAL、LightGBM 与 React 19 构建。

* **正式版里程碑 (`0.3.0` GA)**：已完成多阶段 Docker 容器化、双平台 GitHub Actions CI/CD、前端 Vitest 核心单测、插件化预测契约、SQLite V2 动态元数据表与暗色主打双主题终端。
* **研究声明**：项目生成的指标、预测置信区间与多模型对比结论仅用于量化工程与学术研究参考，不构成任何投资建议。

## 2. 终端界面预览 (`v0.3.0`)

| 深石板暗色主打终端 (`terminal-dark.png`) | 暖纸亮色对比主题 (`terminal-light.png`) |
| :---: | :---: |
| ![Dark Terminal](docs/assets/screenshots/terminal-dark.png) | ![Light Terminal](docs/assets/screenshots/terminal-light.png) |

| 数据源 API 与安全配置 (`provider-settings.png`) | 实时采集任务监视器 (`task-progress.png`) |
| :---: | :---: |
| ![Provider Settings](docs/assets/screenshots/provider-settings.png) | ![Task Monitor](docs/assets/screenshots/task-progress.png) |

## 3. 核心特性

* **暗色主打双主题量化终端 (`web/`)**：React 19 + TypeScript + Vite 8，支持深石板暗色与暖纸亮色主题、外置 CSP 安全的 `theme-init.js`、React `ErrorBoundary`、25 类错误码中文可恢复提示、自选股标签切换，以及高 DPI 自绘 K 线与 80%/95% 预测不确定性扇形带。
* **行情获取与元数据闭环 (`src/acquisition/`)**：`AKShareProvider` 与单次换算规范化器分离、SQLite WAL 断电续传 + SSE 进度推流、数据源密钥托管与 SSRF 防护连通性测试、支持 15:00/16:00 跨午夜缓冲的 `AcquisitionScheduler`、2025–2027 分市场 `TradingCalendar` + 动态表覆盖，以及 `POST /api/v1/acquisition/metadata/sync`。
* **分层复合存储 (`src/storage/`)**：Apache Parquet 原子分区 + DuckDB 原生目录沙箱 (`allowed_directories`) + SQLite WAL V2 迁移架构（`watchlist`、`prediction_tasks`、`sector_constituents`、`trading_calendar` 与审计日志）。
* **向量化分析与安全导出 (`src/analysis/`)**：Polars 加速 `MA`、`EMA`、`MACD`、`RSI`、`KDJ`、`BOLL`、`ATR`、市场宽度、动态 SQLite 板块轮动（含自选股降级分组）、前/后复权计算及防公式注入的 CSV / JSON / Markdown 一键导出。
* **插件化预测扩展契约 (`src/models/`)**：升级 `BasePredictor` 契约并支持 `mie.predictors` `entry_points` 自动发现、内置三大模型与 `TemplateMomentumPredictor` 最小模板、零 `pickle` + SHA-256 校验、防泄漏 `FeaturePipeline(standardize=True)` 与跨重启可恢复任务池。
* **`.cache/` 统一缓存收口 (`scripts/`)**：虚拟环境、测试/静态检查缓存、日志与会话 Token 统一收口在 `.cache/` 下（`scripts/clean_cache.py` 自动保护 `data/` 与 `web/node_modules/`）。

## 4. 快速启动 (Quick Start)

### 方式一：Docker Compose 一键部署（推荐容器运行）

```bash
cp .env.example .env
# 可选：在 .env 中设置固定 MIE_API_TOKEN；若宿主机 8000 端口冲突可设 MIE_HOST_PORT=18080
docker compose up -d --build
```

服务就绪后访问 `http://127.0.0.1:8000/ui/`；生产 HTTPS 反向代理配置见 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)。

### 方式二：本地源码启动

1. **创建 `.cache/venv` Python 3.11+ 环境并安装依赖**：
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

## 5. 文档与开源治理导航

| 文档 | 内容说明 |
| :--- | :--- |
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | Mermaid 系统分层架构、数据血缘防泄漏链路、插件扩展与安全纵深边界 |
| [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) | Docker Compose 部署、源码部署、端口覆盖与 Nginx HTTPS + SSE 配置 |
| [`docs/API.md`](docs/API.md) | 全量 `/api/v1/*` 端点速查、鉴权限流与 25 个 `ErrorCode` 对照表 |
| [`docs/CUSTOM_MODEL_GUIDE.md`](docs/CUSTOM_MODEL_GUIDE.md) | 基于 `BasePredictor` 与 `mie.predictors` 接入自定义预测模型指南 |
| [`CONTRIBUTING.md`](CONTRIBUTING.md) | 开发环境、`.cache/` 规范、提交前全量门禁与 PR 规范 |
| [`SECURITY.md`](SECURITY.md) | 漏洞私密报告渠道、响应 SLA 与系统安全边界 |
| [`CHANGELOG.md`](CHANGELOG.md) | `0.3.0` 正式版完整变更日志 |
| [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md) | 开源社区行为准则 (Contributor Covenant v2.1) |

## 6. 工程架构与目录结构

```text
Market_Insight_Engine/
├── .github/                  # 双平台 CI/CD 工作流 (ci.yml / release.yml) 与 Issue/PR 模板
├── config/                   # Pydantic Settings (MIE_*) 与结构化日志脱敏配置
├── data/                     # 本地持久化 Parquet/DuckDB/SQLite 行情与模型数据（不入库）
├── docs/                     # 架构、部署、API、自定义模型指南及实机 UI 截图
├── scripts/                  # 缓存清理 (`clean_cache.py`)、压测与高清截图脚本
├── src/                      # Python 后端源码（标准 src-layout）
│   ├── acquisition/          # 数据源、单次换算规范化、多市场调度器、CLI 与任务管理器
│   ├── analysis/             # Polars 技术指标、市场宽度、动态板块、重采样与复权
│   ├── api/                  # FastAPI 工厂 (`api.app:create_app`)、鉴权、限流与 `/api/v1/*`
│   ├── core/                 # 领域实体、25 错误码、抽象接口、安全工具与版本号
│   ├── models/               # 防泄漏特征管线、预测器契约、插件注册表与公平评估
│   ├── quality/              # 质量校验器与 2021-2027 分市场动态交易日历
│   └── storage/              # Parquet + DuckDB + SQLite WAL (V1/V2) 复合存储引擎
├── tests/                    # 单元测试、集成测试与安全回归测试套件
├── web/                      # React 19 + TypeScript + Tailwind v4 + Vite 8 + Vitest 前端
├── .cache/                   # 统一可重建缓存根目录（venv、pytest、mypy、ruff、vite、logs、runtime）
├── .dockerignore             # 容器构建上下文极简过滤规则
├── .env.example              # 环境变量配置模板
├── Dockerfile                # Node 22 + Python 3.11-slim 多阶段生产镜像
├── docker-compose.yml        # 一键容器化编排（数据持久化卷 + 健康检查）
├── pyproject.toml            # 包元数据 (`0.3.0`)、依赖声明、Ruff/Mypy/Pytest 配置
├── CHANGELOG.md              # 变更日志
├── CONTRIBUTING.md           # 贡献指南
├── CODE_OF_CONDUCT.md        # 行为准则
├── LICENSE                   # MIT 开源许可证
├── SECURITY.md               # 安全政策
├── README.md                 # 英文主文档
└── README_CN.md              # 中文主文档（本文件）
```

## 7. 配置参数清单

`config/settings.py` 按「进程环境变量 > `.env` > 代码默认值」读取配置（统一前缀 `MIE_`），完整模板见 [`.env.example`](.env.example)：

| 环境变量 | 类型 | 默认值 | 敏感性 | 说明 |
| :--- | :--- | :--- | :--- | :--- |
| `MIE_ENV` | `Literal` | `development` | 否 | 运行环境（`development` / `test` / `production`；未知值归为 `unknown` 并按严格隔离处理） |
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
| `MIE_RATE_LIMIT_HEAVY_MAX` | `int` | `20` | 否 | 窗口内重型计算请求上限 |
| `MIE_RATE_LIMIT_WRITE_MAX` | `int` | `10` | 否 | 窗口内写操作/训练/对比上限 |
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
| `MIE_CACHE_TTL_SECONDS` | `int` | `300` | 否 | 热缓存失效秒数 |
| `MIE_MAX_WORKER_THREADS` | `int` | `4` | 否 | 后台工作线程数建议 |
| `MIE_PREDICTION_MAX_CONCURRENCY` | `int` | `2` | 否 | 预测与评估最大并发工作线程（`1`–`8`） |
| `MIE_PREDICTION_TASK_TIMEOUT_SECONDS` | `float` | `60.0` | 否 | 卸载预测任务超时秒数（`5.0`–`600.0`） |
| `MIE_MAX_CPU_PERCENT` | `float` | `75.0` | 否 | CPU 调度保护阈值（`10.0`–`100.0`） |
| `MIE_ENABLE_GPU` | `bool` | `false` | 否 | GPU 加速开关 |

## 8. 测试与质量门禁

```bash
# 后端全量离线测试、Lint 与严格类型检查
pytest tests/ -m "not live" --no-cov
ruff check src tests config scripts
mypy src

# 前端类型检查、Vitest 单元测试与生产打包
cd web && npx tsc --noEmit && npm run test && npm run build
```

## 9. 开源许可证

本项目采用 **MIT License** 开源，授权全文见 [LICENSE](LICENSE)。
