# Market Insight Engine 升级与便携维护指南 (`v0.7.7`)

> 适用范围：从 `0.6.8`（或更早 `0.4.x` / `0.5.7` / `0.7.x`）原地升级至 **`0.7.7`**（`0.7.x` 收官总发布版）  
> 核心原则：**极薄启动器（`MIE_Launcher.exe`）+ 外置明文代码与前端静态产物 + 用户行情/私密账本/主题隔离保留**

---

## 一、`0.6.8 → 0.7.7` 重大升级亮点

1. **权威直连新闻与智能代理分流（`0.7.1` / `0.7.3` / `0.7.5`）**
   - 接入 **财联社/新浪快讯、官方 RSS/Atom、国内直连免 Key AIHOT**（`src/news/providers/aihot_provider.py`，支持压缩协商与 `ETag` `304` 增量缓存）及 `Finnhub` / `AlphaVantage` / `Marketaux`；彻底禁用通用网页搜索引擎。
   - 新增 `src/core/network_proxy.py` 自动区分国内直连白名单（零代理流量损耗）与海外行情/模型通道（自动适配 `MIE_PROXY_URL` / 系统代理）。
2. **云端大模型统一网关、双模型硬切断容灾与 AI 研判联动（`0.7.2` / `0.7.4` / `0.7.5.5`）**
   - 打通 `1D` 短期预测，实现五维新闻真实性/重要性/股价反馈（`T-1`/`T0`/`T+1`）联动研判、今日简报及主图 `P0`/`P1` 事件标记，结合本地缓存防重复扣费。
   - 新增 `FailoverCloudLLMClient` 主/副双云端大模型超时自动硬切断（`asyncio.wait_for`）无缝切换，以及 `llm_invalid_api`（请配置正确 API）与 `llm_network_proxy_required`（需要开启代理）精准报错分诊；所有 API Key 写入 `data/config/` 本地文件且经 `SecretRedactingFilter` 全链路动态脱敏。
3. **100% 本地私密个人仓位管理、集中度软预警与三维健康简报（`0.7.5` / `0.7.6` / `0.7.7`）**
   - 新增独立「个人仓位」全页可视化看板，采用纯 `decimal.Decimal` 复式记账与按时间序重放（`BUY`/`SELL`/`DIVIDEND`/`CASH_IN`/`CASH_OUT`），支持跨币种实时折算、大白话仓位水位环、行业/区域分布条、单股/单行业超仓与止盈止损软预警，以及联动「持仓 × `0.6.x` 量化预测 × 近 24h 新闻」的 AI 健康简报（含合规免责声明）。
   - 所有账户资金、流水与参考价 100% 仅保存在本机 SQLite，绝不记入系统日志或诊断导出包；左侧导航已调整为「数据分析与预测 → 实时新闻 → 个人仓位 → 运行日志」，左上角三键升级为 `16×16px` 纯几何绝对居中按钮。

---

## 二、原地升级操作指南（从 `0.6.8` 升级）

### 1. 直接覆盖升级的系统目录与文件
1. 先退出正在运行的 `MIE_Launcher.exe`。
2. 用新版压缩包内的以下目录覆盖旧版目录：
   - `src/`（后端全栈源码）
   - `desktop/`（桌面窗体壳源码，含 `desktop/__main__.py`）
   - `web/dist/`（编译后前端静态资产）
   - `docs/`（含 `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md` 与 `docs/assets/readme/*.png`）
   - `README.md`、`README_CN.md`、`UPGRADE.md`、`LICENSE`
3. **同步升级 `runtime/` 与根目录 `MIE_Launcher.exe`**：确保包含完整 `0.7.7` 依赖栈（`tzdata`、`baostock`、`yfinance`、`xgboost`、`lightgbm`、`scikit-learn`、`scipy`、`polars`、`akshare`、`fastapi`、`uvicorn`、`httpx`、`pywebview`）。如从源码重编前端 `web/dist/`，需准备 `Node.js ^20.19.0 || >= 22.12.0`（推荐 **Node 22 LTS**；Linux/macOS 从 Windows 源码克隆重建时，建议先移除锁文件再执行 `npm install` 以拉取对应平台原生二进制如 `@rolldown/binding-linux-x64-gnu`）。

### 2. 务必保留的用户资产与 SQLite V7 → V10 无损迁移保障
- **切勿删除 `data/` 目录**：
  - `data/meta.db` 将在首次启动时由 SQLite 迁移引擎自动执行 **Schema V7 → V10 无损升级**（依次创建 V8 `news_items`/`news_analyses`、V9 `portfolio_accounts`/`portfolio_trades`/`portfolio_positions`、V10 `portfolio_risk_settings`/`portfolio_price_alerts`），历史行情、自选股、模型注册表与评估记录 100% 零丢失。
  - `data/config/` 内已保存的数据源 / 新闻源 / 云端大模型 API Key 配置自动保留复用。
  - `data/parquet/` 存量日线与分时数据 100% 兼容复用。
- **保留个人配色 `config/custom_theme.css` 与 `logs/`**：个人主题覆写与历史脱敏运行日志保持完好；`.env` 可按需对照 `.env.example` 补充新环境变量。

---

## 三、免重编 `.exe` 热修改与插件扩展指南

1. **实时修改外观主题**：直接编辑 `config/custom_theme.css` 并保存，刷新页面即生效（`Cache-Control: no-cache`）。
2. **源码小补丁热生效**：直接修改外置 `src/` 或 `desktop/` 内 `.py` 脚本并重启 `MIE_Launcher.exe`，无需重编译 `.exe`。
3. **免重编扩展自定义模型插件（`data/models/custom/`）**：
   - **Python SDK 插件**：参考 `data/models/custom/example_momentum_plugin.py.template` 编写子类并保存为 `.py` 放入 `data/models/custom/`，打开终端「训练管理」点击 **「一键扫描校验」** 即可通过 AST 安全审计并直接参战 Walk-Forward 竞技场。
   - **PyTorch / ONNX 深度学习模型**：外部训练 `PatchTST` / `GRU` 并导出 `model.onnx + manifest.json` 放入 `data/models/custom/<dir>/`（详参 `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md`）。
