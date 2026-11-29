# Market Insight Engine (`v0.3.0` / `beta0.3.1_test`) — 发行版源码清单说明、本地从零部署与完整使用手册

> 本文档面向在干净环境（如本目录 `beta0.3.1_test`）中**从零手动部署、日常重复启动、数据批量获取、元数据同步及量化预测全流程使用**的开发者与用户。

---

## 一、如何准确筛选上传到 GitHub 的发行版文件

在导出或提交开源仓库前，遵循仓库自带的三重过滤规则即可 100% 识别“哪些是必须上传 GitHub 的源码、哪些是必须剔除的本地运行残留”：

1. **核心依据**：[`.gitignore`](.gitignore)（Git 忽略黑名单）、[`MANIFEST.in`](MANIFEST.in)（Python 源码分发包白/黑名单）与 [`.dockerignore`](.dockerignore)（容器打包最小上下文）。
2. **必须保留的发行版文件（本目录 `beta0.3.1_test` 已完整保留，共 196 项源码/配置/测试/文档/截图 + 本手册）**：
   - **根目录配置与开源治理**：`pyproject.toml`、`MANIFEST.in`、`LICENSE`、`README.md`、`README_CN.md`、`.env.example`、`.gitignore`、`.gitattributes`、`.editorconfig`、`Dockerfile`、`.dockerignore`、`docker-compose.yml`、`CHANGELOG.md`、`CONTRIBUTING.md`、`SECURITY.md`、`CODE_OF_CONDUCT.md`
   - **CI/CD 与协作模板**：`.github/workflows/ci.yml`、`.github/workflows/release.yml`、`.github/ISSUE_TEMPLATE/*.yml`、`.github/PULL_REQUEST_TEMPLATE.md`
   - **后端核心源码与配置**：`config/`、`src/`（仅 `.py` 源码）
   - **前端核心源码**：`web/`（仅 `index.html`、`package.json`、`package-lock.json`、`tsconfig.json`、`vite.config.ts`、`vitest.config.ts`、`.npmrc`、`public/`、`src/`）
   - **测试与运维脚本**：`tests/`、`scripts/`（仅 `.py` 脚本）
   - **技术文档与界面截图**：`docs/ARCHITECTURE.md`、`docs/DEPLOYMENT.md`、`docs/API.md`、`docs/CUSTOM_MODEL_GUIDE.md`、`docs/assets/screenshots/`
3. **必须剔除的多余/隐私/缓存内容（均未带入 `beta0.3.1_test`）**：
   - 运行环境与依赖目录：`.cache/`（含 `.cache/venv`、各类测试/静态检查/Vite/日志/运行时缓存）、`web/node_modules/`
   - 编译与打包中间产物：`__pycache__/`、`*.py[cod]`、`src/*.egg-info/`、`build/`、`dist/`、`web/dist/`、`web/.vite/`、`*.tsbuildinfo`
   - 本地行情数据与凭据：`data/`（Parquet、DuckDB、`meta.db*`、已训练模型 `models/`、评估结果 `evaluations/`）、`.env`、`.runtime/`、`*.log`、`*.tmp`
   - 本地开发过程产物：阶段验收报告 `beta_ver_0.3.0_*_total_report.md` 与历史遗留探针目录 `docs/OPERATIONAL_RELIABILITY/`
4. **上传 GitHub 前的自检验证命令**（在准备推送的 Git 仓库执行）：
   ```bash
   git init
   git status --short
   # 确认输出中绝对不存在 .env、.cache/、data/、web/node_modules/、web/dist/、__pycache__/
   ```

---

## 二、环境前置要求

在开始初次部署前，请在终端检查基础工具版本：

1. **Python `>= 3.11`**（推荐 `3.11.x` 或 `3.12.x`）：
   ```powershell
   python --version
   ```
2. **Node.js `^20.19.0 || >= 22.12.0`** 与 **npm**：
   ```powershell
   node -v
   npm -v
   ```
3. **系统运行库说明**：
   
   - **Windows 10/11**：通常无需额外系统库；若使用 PowerShell 无法执行虚拟环境激活脚本，可先以当前用户授权执行策略：
     ```powershell
     Set-ExecutionPolicy -Scope CurrentUser RemoteSigned
     ```
   - **Linux（Ubuntu / Debian）**：`LightGBM` 需要 OpenMP 运行库：
     ```bash
     sudo apt-get update && sudo apt-get install -y libgomp1 python3-venv
     ```

---

## 三、本地初次完整部署流程（从零搭建，只需做一次）

假设当前已进入干净目录 `E:\00_Ai_Workspace\Antigravity\workspace\Market_Insight_Engine\beta0.3.1_test`（下文简称“项目根目录”）。

### 第 1 步：创建并激活 Python 虚拟环境（统一收口至 `.cache/venv`）

**Windows PowerShell：**

```powershell
cd E:\00_Ai_Workspace\Antigravity\workspace\Market_Insight_Engine\beta0.3.3_test
python -m venv .cache\venv
.\.cache\venv\Scripts\Activate.ps1
```

**Linux / macOS：**
```bash
cd /path/to/beta0.3.1_test
python3 -m venv .cache/venv
source .cache/venv/bin/activate
```

> 提示：激活后终端前缀会出现 `(venv)`，且所有 Python 依赖都会严格安装在 `.cache/venv` 中，不会污染全局系统 Python。

### 第 2 步：安装后端核心与依赖包

```powershell
# 升级 pip（可选，建议执行）
python -m pip install --upgrade pip

# 二选一：
# 1) 仅安装运行所需依赖（以可编辑模式安装 src/ 布局）
pip install -e .

# 2) 安装运行 + 测试 + 代码检查完整开发依赖（推荐用于验证部署完整性）
pip install -e ".[dev]"
```

### 第 3 步：创建并检查 `.env` 运行配置

```powershell
# Windows PowerShell
Copy-Item .env.example .env
```
```bash
# Linux / macOS
cp .env.example .env
```

打开 `.env` 核对常用配置（初次本地试用可直接用默认值，或按需调整）：

| 变量名 | 默认值 | 初次部署建议说明 |
| :--- | :--- | :--- |
| `MIE_ENV` | `development` | 本地个人使用设为 `development`；开启严格全接口强制鉴权设 `production` |
| `MIE_HOST` | `127.0.0.1` | 保持仅监听本机回环地址最安全 |
| `MIE_PORT` | `8000` | 若宿主机 `8000` 端口被占用，可改为如 `8080` 并同步将 `http://127.0.0.1:8080` 加入 `MIE_CORS_ORIGINS` |
| `MIE_API_TOKEN` | *(留空)* | **关键**：留空时每次启动会在 `.cache/runtime/api_token` 随机生成临时密码；若不想每次重启都在网页重新贴密码，建议填入固定随机字符串（如 `my_local_mie_token_2026`） |
| `MIE_DATA_ROOT` | `./data` | 真实行情、SQLite 元数据库与模型产物保存目录 |
| `MIE_CACHE_ROOT` | `./.cache` | 日志、会话临时密钥及工具缓存根目录 |

### 第 4 步：安装前端依赖并构建网页端静态资源 (`web/dist/`)

FastAPI 后端启动时会自动检测 `web/dist/` 目录并将其直接托管在 `/ui/` 路径下，实现单端口前后端一体访问：

```powershell
cd web
npm install
npm ci
# 类型检查 + Vitest 前端单测 + 生产环境打包
npx tsc --noEmit
npm run test
npm run build
cd ..
```

> 说明：由于 `web/.npmrc` 与 `web/vite.config.ts` 已配置 `../.cache/npm`、`../.cache/vite`、`../.cache/ts`，依赖下载与编译缓存会自动收口到根目录 `.cache/` 下，不会散落在 `web/` 中。

### 第 5 步：验证初次部署健康状态（建议执行）

```powershell
# 1. 验证数据采集工具与引擎可正常加载（未联网下检查框架自检）
python -m acquisition.cli health

# 2. 如果安装的是 ".[dev]"，强烈建议跑一遍全量离线回归确认前后端无环境缺陷
pytest tests/ -m "not live" -q --no-cov
```

---

## 四、本地初次启动流程

部署完成后，按以下步骤完成首次启动、认证并进入 Web 控制台。

### 1. 启动后端与内置 Web 终端（推荐单端口模式）

确保当前目录在 `beta0.3.1_test` 且已激活 `.cache\venv`：

```powershell
# Windows PowerShell（推荐）
uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000

# 或使用包注册的快捷命令入口：
mie-api
```

> 可选前端开发热重载模式：如果你需要实时修改 React 前端代码，可在保持上述 `8000` 端口后端运行的同时，另开一个终端进入 `web/` 运行 `npm run dev`，通过 Vite 代理地址 `http://127.0.0.1:3000/` 访问。

### 2. 获取并记录本次启动的 API Token

系统所有写操作（下载行情、配置数据源、增删自选股、触发模型训练/预测、同步元数据）均受 Bearer Token 保护：

- **情况 A：你在 `.env` 中配置了固定 `MIE_API_TOKEN`** —— 直接使用你配置的字符串即可。
- **情况 B：`.env` 中 `MIE_API_TOKEN` 留空** —— 服务启动瞬间会自动在 `.cache/runtime/api_token` 生成会话密钥。另开终端查看：
  ```powershell
  # Windows PowerShell
  Get-Content .\.cache\runtime\api_token
  ```
  ```bash
  # Linux / macOS
  cat .cache/runtime/api_token
  ```

### 3. 打开 Web 控制台并完成网页端鉴权

1. 浏览器打开 **`http://127.0.0.1:8000/`**（系统自动 307 重定向至 `http://127.0.0.1:8000/ui/`）。
2. 检查顶部状态栏：显示绿灯 `API ONLINE` 表示后端健康探测（`/api/v1/system/health`）成功。
3. 点击顶部右侧 **「Token」**（钥匙图标）弹窗，粘贴第 2 步获取到的 Token 并保存：
   - 前端只会将 Token 保存在浏览器当前标签页的 **`sessionStorage`** 中（不写入 `localStorage` 防止长期明文驻留）。
   - 保存后右上角会变成 **「已认证」**，此时所有写操作与受保护界面均可正常使用。

---

## 五、第二次及以后启动流程（日常使用指南）

本地部署只需做一次；之后每天开机或重启使用时流程极简：

### 场景 1：代码与依赖无变更，日常直接启动

直接执行以下命令即可（无需重复 `pip install` 或 `npm run build`）：

```powershell
# Windows PowerShell（无需手动激活亦可直接调用 venv 内 uvicorn）
cd E:\00_Ai_Workspace\Antigravity\workspace\Market_Insight_Engine\beta0.3.1_test
.\.cache\venv\Scripts\uvicorn.exe api.app:create_app --factory --host 127.0.0.1 --port 8000
```

```bash
# Linux / macOS
cd /path/to/beta0.3.1_test
./.cache/venv/bin/uvicorn api.app:create_app --factory --host 127.0.0.1 --port 8000
```

**日常重启注意点：**
1. **Token 刷新提示**：若 `.env` 未设置固定 `MIE_API_TOKEN`，每次重启进程都会生成全新的 `.cache/runtime/api_token`，若前端提示 `401 / AUTH_INVALID_TOKEN`，重新复制 `.cache/runtime/api_token` 填入顶部「Token」弹窗即可；若在 `.env` 配置了固定 `MIE_API_TOKEN`，重新打开页面只需填入同一 Token。
2. **断点僵尸任务自动兜底**：若上次关机或强杀进程时仍有未完成的采集任务或模型训练任务，重启后服务会自动检测并将残留的 `RUNNING` / `PENDING` 任务安全收敛（防止任务队列假死锁）。
3. **优雅退出**：在运行服务的终端按 `Ctrl + C`，FastAPI `lifespan` 会自动中止后台任务、关闭计算线程池、关闭 DuckDB / SQLite WAL 连接并刷盘日志文件。

### 场景 2：更新了源码或前端后的启动

- **若修改了 `pyproject.toml` 依赖**：先激活 `.cache\venv` 执行 `pip install -e .`。
- **若修改了 `web/src/` 前端代码**：进入 `web` 执行 `npm run build` 重新生成 `web/dist/`（如 `package.json` 有依赖变更先运行 `npm install` 再执行 `npm ci`），然后启动后端即可生效。

### 场景 3：日常安全清理可重建缓存（不伤及数据与依赖）

```powershell
# 预览将被清理的测试、日志、编译和 Vite 缓存
.\.cache\venv\Scripts\python.exe scripts/clean_cache.py --dry-run

# 确认清理（脚本硬编码严格保护 data/ 真实行情库、web/node_modules/ 以及默认保留 .cache/venv）
.\.cache\venv\Scripts\python.exe scripts/clean_cache.py
```

---

## 六、数据获取、元数据同步与量化预测全流程使用手册

全新初始化的数据库 `data/` 为空，系统**绝不会**自动伪造假行情填充图表。请按下面任一方式（或组合）采集真实行情与元数据。

### 步骤 6.1：检查并配置外部行情数据源

1. 在 Web UI 顶部点击 **「数据源」** 按钮打开「外部行情数据源设置」弹窗：
   - **AKShare（默认主源）**：内置启用且免 API Key 直连，默认提供 A 股日线/指数/复权参考数据。
   - **Tushare Pro / 自定义 HTTPS 源（可选扩展）**：如需扩展可勾选启用并填入 Token / 公网 HTTPS 地址（服务端校验拦截内网 SSRF 地址；Token 仅存服务端受限目录，不回传明文）。
   - **网络代理与自定义 CA 证书**：若处于公司内网/代理网络环境，可填写 HTTP/HTTPS 代理及 `.pem`/`.crt` 根证书路径。
2. 点击数据源旁的 **「测试连接」** 确认返回绿色连通提示。

### 步骤 6.2：获取股票历史行情（K 线 Bar）

#### 方式 A：通过 Web 界面直观采集与监控（推荐单个或少量标的）
1. 点击页面右上角（或空状态引导卡片上的）**「更新行情」** 按钮。
2. 输入规范股票代码（格式为 `6位代码.交易所`）：
   - 沪市主板/科创板/指数：`600519.SH`（贵州茅台）、`000001.SH`（上证指数）、`688981.SH`（中芯国际）
   - 深市主板/创业板/指数：`000858.SZ`（五粮液）、`300750.SZ`（宁德时代）、`399001.SZ`（深证成指）
   - 港股/指数：`00700.HK`（腾讯控股）、`HSI.HK`（恒生指数）
   - 注：多个代码可用逗号分隔，单次任务默认上限由 `MIE_MAX_TASK_SYMBOLS`（默认 100）控制。
3. 选择周期（如 `1d` 日线）与起止日期（跨度默认最多 7300 天）并提交。
4. 顶部进度胶囊会亮起并可点击展开右侧 **「采集任务监视器」**：
   - 通过 **SSE 实时推送** 每只标的完成情况；
   - 网络中断可点击 **「恢复/续传」**，也可随时点击 **「取消任务」**。
5. 行情入库成功后，主图立即渲染高精度 Canvas K 线、成交量及均线，并可切换 **日/周/月/季/年** 重采样、**不复权 / 前复权 (`QFQ`) / 后复权 (`HFQ`)**、副图 (`VOL`/`MACD`/`RSI`/`KDJ`/`ATR`) 及 **「导出 CSV」**（含 UTF-8 BOM 与防 Excel 公式注入）。

#### 方式 B：通过独立 CLI 批量历史补全（推荐大批量冷启动拉取）

CLI 工具不依赖启动 Web 服务，直接操作本地 `data/`，支持实时 ASCII 进度条与 SQLite 断点续传：

```powershell
# 确保已激活 .cache\venv
.\.cache\venv\Scripts\Activate.ps1

# 1. 检测数据源连通性
python -m acquisition.cli health

# 2. 拉取单只标的（推荐先拉基准指数 + 核心个股）
python -m acquisition.cli fetch --symbol 000001.SH --timeframe 1d --start 2023-01-01 --end 2026-11-29
python -m acquisition.cli fetch --symbol 600519.SH --timeframe 1d --start 2023-01-01 --end 2026-11-29

# 3. 批量拉取多只标的
python -m acquisition.cli batch --symbols 600519.SH,000858.SZ,300750.SZ,601398.SH,002594.SZ --timeframe 1d --start 2024-01-01

# 4. 查看某次任务明细 / 从断点恢复中断任务 / 清理僵尸任务
python -m acquisition.cli status --task-id <任务ID>
python -m acquisition.cli resume --task-id <任务ID>
python -m acquisition.cli cleanup-zombies
```

> 注意：CLI 支持 `--mock` 标志以离线模拟数据联调功能，但**仅限**在 `MIE_ENV=development` 或 `test` 下生效；`production` 环境会自动阻止并报错。

### 步骤 6.3：配置自选股与元数据同步（证券名录 / 板块成分 / 交易日历 / 除权除息）

1. **添加自选股**：
   - 在顶部搜索框选中某只股票后，点击标题栏旁的 **星标** 图标，即可持久化写入 SQLite `watchlist` 表，后续可在标题下方自选条一键切换或点击「更新全部自选」批量刷新行情。
2. **同步元数据使板块轮动与动态日历生效**（`POST /api/v1/acquisition/metadata/sync`）：
   若未导入行业板块映射，页面「广度与轮动 -> 板块排行」会优雅降级显示你的「自选股分组」；如希望查看多行业板块排行、同步全市场名称或补充复权事件，可通过 API 写入：

   ```powershell
   # 先把当前 Token 存入 PowerShell 临时变量
   $TOKEN = Get-Content .\.cache\runtime\api_token
   $HEADERS = @{ Authorization = "Bearer $TOKEN"; "Content-Type" = "application/json" }
   
   # (1) 同步 A 股证券名录（之后搜索框可按中文简称搜索全部证券）
   Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/acquisition/metadata/sync" `
     -Headers $HEADERS `
     -Body '{"target":"securities","market":"CN_A"}'
   
   # (2) 同步动态行业板块成分映射（同步后「板块轮动」自动切换为行业聚合视角）
   Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/acquisition/metadata/sync" `
     -Headers $HEADERS `
     -Body '{
       "target": "sectors",
       "records": [
         {"sector_name": "食品饮料", "symbol": "600519.SH", "security_name": "贵州茅台", "source": "custom_sync"},
         {"sector_name": "食品饮料", "symbol": "000858.SZ", "security_name": "五粮液", "source": "custom_sync"},
         {"sector_name": "电力设备", "symbol": "300750.SZ", "security_name": "宁德时代", "source": "custom_sync"}
       ]
     }'
   
   # (3) 同步动态交易日历覆盖（例如新增临时休市或调整开市日期）
   Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/acquisition/metadata/sync" `
     -Headers $HEADERS `
     -Body '{
       "target": "trading_calendar",
       "market": "CN_A",
       "records": [
         {"trade_date": "2026-11-04", "is_open": false, "holiday_name": "临时维护休市", "source": "manual"}
       ]
     }'
   
   # (4) 同步个股除权除息事件（供行情切换 QFQ/HFQ 时精确复权计算）
   Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/acquisition/metadata/sync" `
     -Headers $HEADERS `
     -Body '{
       "target": "adjustments",
       "symbol": "600519.SH",
       "records": [
         {"ex_date": "2025-06-20", "cash_dividend": 2.76, "bonus_ratio": 0.0, "rights_ratio": 0.0, "rights_price": 0.0}
       ]
     }'
   ```

### 步骤 6.4：执行一键量化预测与公平多模型验证

1. **前置数据要求**：为保证滚动特征（60 日均线等窗口）与 Walk-Forward 前向校验收敛，建议为目标标的采集至少 **1~2 年（>= 320 个交易日）** 历史日线。
2. **启动预测**：
   - 在界面底部切换至 **「04 预测验证」** 标签页（或右侧 Signal 卡片），选择预测视界（如 `5D`）及模式（`recommended` 单主模型 / `compare_all` 多模型共识对比），点击 **「一键预测」**。
   - **冷启动路径**：若本地尚无该股票该模型的已验证权重，后端会异步进入训练与校准流程（`features -> training -> calibration`），页面展示进度提示且可随时「取消」。
   - **热启动快路径**：权重持久化落盘并带 SHA-256 清单校验（位于 `data/models/`），后续同一标的预测直接毫秒/秒级返回点估计与 **80% / 95% 区间预测扇形带**，并同步绘制到主 K 线图右侧。
3. **导出公平评估报告**：多模型对比运行完成后，支持一键导出标准 **JSON** 与 **Markdown 排行榜对比报告**。

---

## 七、Docker 容器化部署替代方案（可选）

若目标部署机安装了 **Docker Desktop / Docker Engine (Compose v2)**，可跳过第 1–4 步环境安装，直接一键启动前后端一体化容器：

```powershell
Copy-Item .env.example .env
# 在 .env 设置 MIE_API_TOKEN=你的强随机密码
docker compose up -d --build
```

- 持久化数据自动保存在当前目录 `./data/`（挂载至容器 `/app/data`），升级或重建容器数据不丢失。
- 若宿主机 `8000` 端口被占用，可在启动前设置 `MIE_HOST_PORT=18080` 并将其加入 `MIE_CORS_ORIGINS`（详见 [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)）。

---

## 八、常见报错与排查速查

| 现象 / 错误提示 | 常见原因 | 解决方法 |
| :--- | :--- | :--- |
| PowerShell 提示“禁止运行脚本” | Windows 默认执行策略阻止 `Activate.ps1` | 运行 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` 后重试 |
| 网页右上角显示 `OFFLINE` 或打开空白 | 仅启动前端未启动后端，或未构建 `web/dist/` | 检查 `web/dist/` 是否存在；启动 `uvicorn api.app:create_app --factory ...` 并访问 `http://127.0.0.1:8000/ui/` |
| 报错 `AUTH_REQUIRED` / `AUTH_INVALID_TOKEN` (`401`) | 未填入 Token 或重启后端后临时 Token 已更换 | 从 `.cache/runtime/api_token` 读取最新密钥或在 `.env` 固定 `MIE_API_TOKEN`，填入网页右上角「Token」弹窗 |
| 报错 `NO_LOCAL_DATA` (`404`) | 本地仓库暂无该股票历史日线 | 通过「更新行情」或 `python -m acquisition.cli fetch` 拉取该标的日线 |
| `DATA_SOURCE_SSL_ERROR` | 代理环境拦截或缺少企业根证书 | 在网页「数据源」弹窗配置正确的 HTTPS 代理或 `.pem`/`.crt` CA 证书路径并测试连接 |
| 预测提示 `样本不足` / `UNSTABLE_SMALL_SAMPLE` | 历史日线少于滚动窗口与前向切分最低要求 | 扩大拉取开始日期（如回溯 2 年以上日线后重试训练） |
| 8000 端口冲突启动失败 | 宿主机其他进程占用 `8000` | 改用 `--port 8080` 启动并在 `.env` 中加入对应 `MIE_PORT` 与 `MIE_CORS_ORIGINS` |
