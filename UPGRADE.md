# Market Insight Engine 升级与便携维护指南 (`v0.13.9`)

> 适用范围：从 `0.6.8` / `0.7.x` / `0.8.x` / `0.9.x` / `0.10.x` / `0.11.1`–`0.11.6` / `0.12.1`–`0.12.7` / `0.13.1`–`0.13.8` 原地升级至 **`0.13.9`**（`v0.13.x` 正式协调发布候选版，应用包/API/前端/Docker 统一版本号 **`0.13.9`**，SQLite Schema **`v19`**）  
> 核心原则：**极薄启动器（`MIE_Launcher.exe`）+ 外置明文代码与前端静态产物 + 用户行情/私密账本/配置隔离保留**

---

## 一、`v0.13.x`、`v0.12.x` 与 `v0.11.x` 核心升级摘要（相对于 `v0.10.10`）

0a. **源码去重压缩与无边框桌面体验修复（`v0.13.1`–`v0.13.9`，SQLite Schema 维持 `v19` 零迁移）**
    - 完成 `C01–C15` 全系列重复实现收敛：新闻纯函数复用、Hook 测试运行器抽取、来源解析与覆盖/检查点 SQL 常量收敛、行情/新闻适配器回执与采集辅助、预测输出装配与阈值策略、SSE 公共读取器（补取消后二次检查）、配置/指数/任务/提醒写操作收敛、简报弹窗外框（补 SSR `document` 守卫）与画布 HiDPI/净值回撤绘图复用（补 `setTransform` 复位）。
    - `v0.13.2` 包含无边框桌面端顶栏空白区拖动及四边/四角 8 向缩放热修（`WindowResizeHandles.tsx` + Win32 64 位 `ctypes` 签名 + `start_window_resize`），已完整保留。
    - 相对 `v0.12.7` 零数据库迁移、零新增持久本地偏好键；`v0.12.7` 可直接兼容读取 `v19` 数据。

0. **前端正确性、异步一致性、性能与可访问性体系收口（`v0.12.1`–`v0.12.7`，SQLite Schema 维持 `v19` 零迁移）**
   - `v0.12.1`–`v0.12.2`：统一组合账户范围与导入修订/不可变快照提交，单映射涨跌色语义；行情、预测、事件研究与多语言切换全链路请求序号与 `AbortSignal` 保护，取消旧响应覆写与伪造质量通过。
   - `v0.12.3`–`v0.12.4`：统一任务中心权威总数、实例重启 epoch 重置与三态关窗保护；命令面板键盘/鼠标同源与 IME 保护；导航离开确认门控与嵌套弹窗焦点栈；1179/1180px 滞回布局、专注模式、五种引导态与自选撤销冲突保护。
   - `v0.12.5`–`v0.12.7`：双层 Canvas 图表分离绘制（静止悬停不重建底图）、采集预检修订锁与 50 行语义导入表/250 行日志窗口；组合下钻流水、会话导入回执与可选金额遮蔽、预测来源/样本外口径与回测冻结 diff、新闻跨页往返；`PortfolioPage` 风险草稿正式接入 `useFormDraft`，修复 `NewsLlmConfigForm`/`ProviderSettingsForm` 晚到初值覆写草稿问题，协调升版 `0.12.7`。

1. **安全与零信任加固（`v0.11.1`）**
   - 自定义模型插件改为纯静态 AST 扫描 + 显式审批固定 `SHA-256`（`POST /api/v1/ml/plugins/{id}/trust`）+ 独立子进程真沙箱执行（禁出网、OS 资源限额、超时强杀）。
   - 修复跨源凭证泄露与 3xx 重定向头剥离，增强 SSRF 校验（拦截 6to4/Teredo），`SecretVault` 支持 `MIE_VAULT_MASTER_KEY` 注入且损坏/读错 fail-closed。
   - `MIE_READ_ONLY_MODE` 重启持久生效，保护 `/portfolio`、审计日志、Metrics 与诊断导出（HTTP `403`）；Webhook 改走异步 pinned-SSRF 客户端并支持规则级开关。
2. **数据完整性、事务隔离与多市场恢复（`v0.11.2`）**
   - 强化 SQLite 事务所有者隔离与取消回滚，兼容历史 `INTERRUPTED` / `cancelling` 启动恢复；画线周期区分大小写（`1M` 与 `1m`），无法确定原周期的存量旧画线标为 `needs_review` 并免于误批删。
   - 交易导入统一 **2,000 行** / **5,000,000 字符**上限（默认遇错零写入、`openpyxl>=3.1`），按账户/来源/可靠成交号去重，保留同日稳定排序与预览修订绑定；净值计算支持子区间 TWR 与逐日汇率估算标注。
   - 修复 Parquet `bar_coverage` 增量行数、回填尾读、UTC/naive 对齐及并发压实重试；扩展多市场交易日历至 **2028** 年并支持交易所时区 `cron` 收盘调度。
3. **量化研究正确性、前向模拟与报告重放（`v0.11.3`）**
   - SQLite 无损增量迁移 **`v18 → v19`**：新增物理隔离的追加式模拟台账（`paper_signals`、`paper_fills`、`paper_journal_state`、`paper_audit_log`）及研究运行重放表 `research_runs`。
   - 显式模型精确匹配、样本外资格校验、新增 1 日 `open_to_open` 目标模式、隔离分折、统一 Wilder RSI / 零目标 Sortino、A 股 T+1/涨跌停/部分成交约束。
   - 报告导出绑定完整输入摘要 `data_snapshot_sha256` 与冻结 `run_id`，保留 `0.0` 净值，按时间排序取最新 100 笔并附完整 CSV，支持多页 PDF 与缺失中文字体告警；新闻事件研究优先按标的市场交易日对齐。
4. **实时作业流、体验与性能对照（`v0.11.4`）**
   - 统一作业中心 `UnifiedJobsHub` 提供全量活动计数（含 `PENDING`/`cancelling`）、`instance_id`、单调 `version` 与断线自动恢复；长连接 `/stream`/`/events` 排除于普通 HTTP 耗时统计之外。
   - 默认简中词典按需懒加载（`zh-TW`/`en-US` 延迟加载），图表观察器解耦与 `rAF` 节流，有界批量写盘确认回执。
5. **工程维护与严格类型归零（`v0.11.5`）**
   - `ruff --no-fix` = **0**、`mypy --strict` = **0**、`src/` 无超 800 行文件，拆分前端域类型与 11 个纯展示组件，补齐 `models/{baselines,ml,validation}/__init__.py`。
6. **发布、容器与文档收口（`v0.11.6`）**
   - `scripts/build_portable_release.py` 增加官方 `python-3.11.9-embed-amd64.zip` 固定 SHA-256 核验、严格零写入 `--dry-run`、动态 `python<XY>._pth` 与大小写无关纯净度过滤。
   - `pyproject.toml` 覆盖率范围补齐 `alerts`、`desktop`、`portfolio`；`Dockerfile` 固定镜像摘要并改为代码只读（仅 `/app/data`、`/app/.cache`、`/app/logs` 可写）；`docker-compose.yml` 默认绑定 `127.0.0.1` 并启用 `read_only`、`cap_drop: ALL`、`no-new-privileges:true` 与 `tmpfs: /tmp`。

*(历史 `0.6.8 → 0.10.10` 演变记录详见 [CHANGELOG.md](CHANGELOG.md) 与 [docs/UX_CHANGES_0.9.x.md](docs/UX_CHANGES_0.9.x.md)。)*

---

## 二、重要行为变更提示（升级前必读）

| 变更项 | 新行为与兼容说明 |
| :--- | :--- |
| **交易导入上限** | CSV、粘贴与 Excel 统一上限 **2,000 个非空数据行**（文本/Base64 字段上限 5,000,000 字符），超限整批拒绝、默认遇错零写入；多账户汇总视图禁止隐式选首账户 |
| **旧画线待归类** | 旧库中已小写化且仅含日期锚点的画线无法可靠还原原周期，将被保留并标记为 `needs_review`，批量清空默认跳过此类项 |
| **同日成交顺序** | 导入与回放使用稳定排序与独立 `external_id` 去重（不再因同价同量自动合并不同成交号）；无时刻流水需用户确认正/倒序 |
| **历史汇率估计** | 仅存在当前参考汇率时返回 `fx_estimated=true` 并披露来源与时间，历史估值优先使用逐日汇率 |
| **回测结果与目标模式** | 修复未来函数、首日缺价、T+1/涨跌停、Wilder RSI 与 Sortino 口径后，历史策略指标可能与旧版不同；`open_to_open` 仅限 `horizon=1` |
| **前向模拟冻结** | 模拟台账独立存于 `paper_*` 表；检测到日历缺口、重复或历史改价时会冻结新可执行目标，需复核并记录原因解冻，不重写历史 |
| **任务恢复与关闭** | 重启后遗留 `RUNNING`/`cancelling` 会收敛至可追踪状态并兼容旧 `INTERRUPTED`；关窗/退出统一校验未保存设置与全量活动任务 |
| **Webhook 默认关闭** | 全局 Webhook 开关默认关闭，任何规则均不得外发；存量规则缺少 `webhook_notify` 字段时按 `true` 兼容，关闭全局仍完全阻断 |
| **Python 安装包说明** | wheel/sdist 源码包不包含 `web/dist/` 编译产物（纯 API 入口）；需要 Web UI 时请自行构建 `web/dist/`、使用 Docker 镜像或 Windows 便携包 |

---

## 三、备份、原地升级、验证与回退操作手册

### 1. 升级前备份（强制推荐）

1. 完全退出正在运行的 `MIE_Launcher.exe`、后端 `uvicorn` 或 Docker 容器，确认无后台写入队列运行。
2. 完整备份以下目录与文件至独立安全位置（确保磁盘空间充足）：
   - `data/`（尤其是含已提交 WAL 内容的 `meta.db`——建议停止服务后拷贝 `meta.db`、`meta.db-wal`、`meta.db-shm`，或使用 `python -c "import sqlite3; ...backup(...)"` 生成一致性快照、`parquet/`、`config/`、`models/`）
   - `config/custom_theme.css`、`.env`、`logs/`
   - 旧版程序目录（用于必要时与旧库配对回退）
3. 核验备份的 `meta.db` 可只读打开且记录升级前核心统计：账户数、交易数、逐币种现金、画线总数、任务数及 `PRAGMA user_version;`。

### 2. 原地升级步骤

1. **直接覆盖升级的系统目录与文件**：
   - `src/`、`desktop/`、`web/dist/`（如使用便携包/构建版）、`docs/`、`scripts/`、`config/settings.py`、`config/logging_config.py`、`README.md`、`README_CN.md`、`UPGRADE.md`、`CHANGELOG.md`、`LICENSE`、`pyproject.toml`、`MANIFEST.in`
   - 同步替换 `runtime/` 与 `MIE_Launcher.exe`（便携包用户），确保包含 `openpyxl>=3.1` 等依赖；源码用户请按 `pyproject.toml` 更新 `.cache/.venv` 并重编 `web/dist/`。
2. **严禁覆盖或删除**：`data/`、`config/custom_theme.css`、`.env`、`logs/`。
3. **自动迁移与校验**：首次启动时 SQLite 迁移引擎会自动将 `meta.db` 从 `v1..v18` 在 `BEGIN IMMEDIATE` 事务中逐级无损升级至 **`v19`**（迁移前自动生成一致性备份 `meta.db.bak.v<N>`；若中途失败会回滚并关闭连接）。

### 3. 判断升级成功

- `GET /api/v1/system/health` 返回 `status: "ok"` 且 `version: "0.13.9"`、`step: "0.13.9"`。
- `PRAGMA user_version;` 返回 **`19`**，且存在 `paper_signals`、`paper_fills`、`paper_journal_state`、`paper_audit_log` 与 `research_runs` 表。
- 核对账户数、交易数、逐币种现金、持仓、画线总数（含 `needs_review` 计数）、历史任务列表及模型清单与升级前一致；检查 `logs/` 无未解释错误。
- **何时立即停止写入**：出现任何未解释金额/数量差异、任务列表无法加载、迁移失败报错或旧数据被无提示改写时，立即停止服务与写入并执行回退。

### 4. 安全回退步骤

1. 立即停止候选版服务写入；若升级后已产生新数据，先将其单独导出/备份留存增量。
2. **严禁**使用旧程序直接打开高版本 `v19` 数据库，也**严禁**用旧备份直接覆盖尚未保存的新增记录。
3. 将配对的**旧版程序**与**升级前一致性备份 `data/`** 恢复到隔离目录启动核验，确认账本、任务、画线无误后再切回正式入口并人工补核增量记录。

---

## 四、免重编热定制与插件扩展

1. **实时修改主题**：编辑 `config/custom_theme.css` 保存并刷新 UI 即可生效（`Cache-Control: no-cache`）。
2. **源码小补丁**：修改外置 `src/` 或 `desktop/` 内 `.py` 文件后重启 `MIE_Launcher.exe` 即可生效。
3. **自定义模型插件（`data/models/custom/`）**：遵循 [docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md](docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md) 编写 Python SDK 或导出 ONNX 模型包，扫描通过后**显式审批**方可在子进程真沙箱中运行。
