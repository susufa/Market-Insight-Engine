# Changelog

All notable changes across **Market Insight Engine `v0.10.x`, `v0.11.x`, `v0.12.x`, and `v0.13.x`**. Coordinated release version is **`0.13.9`** (SQLite Schema **`v19`**, zero migrations across `v0.12.1`–`v0.13.9`).

## v0.13.9 — Line-Count Reduction, Deduplication & Coordinated Release (2027-01-02)

- **C01–C15 — Source Deduplication & Series Reconciliation (`0.13.1`–`0.13.9`, `B = 0.12.7`)**:
  - `0.13.1` (`C01–C02`): Rebuilt baseline against `0.12.7` and reused `_parse_utc_datetime` / `_compute_volume_ratio` from `news.price_reaction` in `news.analyzer` (explicit PEP 484 re-exports retained; divergent `_exchange_close_hm` preserved). Product net `-22` lines (`U8 -14`).
  - `0.13.2` (`C03` + frameless desktop hotfix): Extracted shared `web/src/test-utils/hookRuntime.ts` across 11 Hook test files (`WEBTEST -932` physical lines, `U8 -793`); applied user-requested frameless window drag & 8-direction edge/corner resize fix (`WindowResizeHandles.tsx`, Win32 64-bit `ctypes` signatures, `start_window_resize`, expanded topbar drag area; `MAIN +275` lines).
  - `0.13.3` (`C04–C06`): Consolidated `parse_data_origin` in `src/core/entities.py`, reused `BAR_COVERAGE_UPSERT_SQL` in `src/storage/sqlite/coverage.py` (preserving divergent `cov_sql_delta`), and extracted task/checkpoint SQL constants and status map in `src/storage/sqlite/tasks.py`. Product net `-94` lines (`U8 -91`).
  - `0.13.4` (`C07`): Shared `_RawResponseBuilder` / `_begin_response` (`stooq`, `custom_http`, `tushare`; dynamic `lambda: time.perf_counter()` lookup preserved) and `_require_api_key` / `_NewsArticleCollector` (`alphavantage`, `finnhub`, `marketaux`). Product net `-65` lines (`U8 -126`).
  - `0.13.5` (`C08`): Shared `Z80`/`Z95`, `resolve_active_threshold_policy`, `build_normal_forecast_output`, `build_normal_batch_bounds` (`src/models/thresholds.py`) and `QuantPredictorAdapter._build_forecast_output` (preserving ensemble metadata, `set_oof_calibration` floor differences, and model algorithms). Product net `-51` lines (`U8 -133`).
  - `0.13.6` (`C09`): Unified `getReader()`/`TextDecoder` SSE reading via `readSseStream` / `isTerminalSseError` in `web/src/api/client.ts` and reused `createSseSubscription` in `market.ts` (preserving endpoint CRLF modes, 401 event semantics, retry/polling limits, and adding post-read cancellation guard). Product net `-166` lines (`U8 -59`).
  - `0.13.7` (`C10–C11`): Deduplicated `NewsLlmConfigForm` payload builders (preserving `hydratedOnceRef`/`dirtyRef` and write isolation), `useTopbarIndices` mutation lifecycle, `TaskDrawerJobsTabs` local `useJobCancel` hook, and `PortfolioPage` price alert scope guard. Product net `-157` lines (`U8 -176`).
  - `0.13.8` (`C12–C14`): Extracted `BriefModalShell.tsx` (single top-level `useModalBehavior` kept per modal; added SSR `document` guard on `PortfolioHealthBriefModal`) and `web/src/lib/canvasUtils.ts` (`prepareHiDpiCanvas` with `setTransform` reset + `drawEquityDrawdownChart`); completed read-only CSS & theme load-order audit (`index.css` unchanged without GUI screenshots). Product net `-59` lines (`U8 -121`).
  - `0.13.9` (`C15` + final source audit): Full-series reconciliation from `B = 0.12.7` plus final audit hardening (`MAIN 130,011 → 129,892`, net **`-119` physical / `-104` nonblank / `U8 -693`**, `-0.0915%`; pure compression batches `-614` lines offset by `+275` retained `0.13.2` desktop hotfix and `+220` audit fixes; `ALL 177,523 → 179,108`), coordinated version bump `0.12.7 → 0.13.9`, isolated `0.12.7 → 0.13.9 (cold cache + restart) → 0.12.7` SQLite `v19` round-trip verification (`SEED_OK` / `NEW_CYCLE_OK` / `ROLLBACK_OK`), and cross-platform CI/Release gate fixes (`pillow` + Linux `mypy --platform win32`).
- **Final Source Audit Hardening (`v0.13.9`)**:
  - Backend/CI/Storage: explicit `float(...)` casts in `backtest_engine.py` (NumPy 2.x `mypy`), atomic SSD `BAR_COVERAGE_UPSERT_SQL` / `BAR_COVERAGE_DELTA_UPSERT_SQL` writes in `composite_engine.py`, `cov_delta_rows`-before-`cov_rows` ordering in `coverage.py`, atomic `cleanup_zombie_tasks` checkpoint update in `tasks.py`, `MIE_STORAGE_IO_PROFILE=ssd` in `test_market_stream_and_macro.py`, `mode` forwarding in `resolve_active_threshold_policy`, finite/positive guards in `thresholds.py`, 1D row count in `naive.py`, `_NewsArticleCollector` UTC/limit=0/whitespace fixes, empty subfeed short-circuit in `authoritative_feed_provider.py`, expanded `_RO_BLOCKED_READ_PREFIXES` & sanitized `disk_quota_handler`, removed proxy host/port from `quick-check` & added `logs_active`, and zip-slip + pinned-hash default enforcement (`--allow-unverified-embed`) in `build_portable_release.py`.
  - Desktop/Frontend: 64-bit Win32 `ctypes` signatures, `is_window_iconic` / `is_left_mouse_button_down` / `work_top` clamp / UI-thread `BeginInvoke` failure propagation in `desktop/display.py`, splash state fix in `desktop/launcher.py`, DPI-safe physical resize min-bounds & active-resize cancellation in `desktop/bridge.py`, `readSseStream` cancel/releaseLock & scoped `localStableTimer` in `client.ts`/`acquisition.ts`/`market.ts`, `BriefModalShell` `zIndex: 1250`, stale-response guards in `NewsBriefModal`/`PortfolioHealthBriefModal`, non-finite canvas & `ctx.restore()` guards across `canvasUtils.ts`/`NewsEventStudyView.tsx`/`EventStudyDrilldownDrawer.tsx`, `plotW` clamp & `onMouseDown` backdrop in `PortfolioNavCard.tsx`/`BacktestLabModal.tsx`, and resize-handle `z-index: 90` / cursor fix in `index.css`.
  - Verification: `pytest 511/511` (`1` upstream `StarletteDeprecationWarning`), `ruff` 0, `mypy --strict` 0/236 (native & `--platform win32`), `desktop --self-test` OK, `vitest 33/33 244/244` (`5.91s`, zero unhandled errors), `tsc` 0, `vite build` + `CSP_OK`, `zh-CN` gzip `230,393` B (`4,607` B headroom), `dry-run` `0.13.9`, `compose config` OK; interactive GUI/WebView2, DPI, screen-reader, full portable ZIP, Docker runtime & `live` tests unexecuted.
- **SQLite Schema & Compatibility**: Remains **`v19`** with zero database migrations and zero new persistent preference keys.

## v0.12.7 — Engineering Hardening, Form Draft Guards & Coordinated Release (2026-12-30)

- **UI21 — Component/Form Draft Boundaries, Late-Init Guards & Style/i18n Alignment (`useFormDraft.ts`, `PortfolioPage.tsx`, `NewsLlmConfigForm.tsx`, `ProviderSettingsForm.tsx`)**:
  - Exported `createFormDraftReducer()` (backward-compatible) from `useFormDraft.ts` and formally adopted `useFormDraft<{ single: string; sector: string }>` for portfolio risk limits in `PortfolioPage.tsx` (eliminating dual-track manual dirty synchronization while preserving save, discard, retry, and server conflict flows).
  - Fixed late server-prop refresh overwriting active user edits/secret key drafts in `NewsLlmConfigForm.tsx` (`hydratedOnceRef` + `dirtyRef` guard).
  - Added `createRequestGuard()` + `hydratedOnceRef` + `dirtyRef` protection in `ProviderSettingsForm.tsx` so late `fetchProviderConfig()` responses never overwrite active edits.
  - Documented five-site `useFormDraft` adoption assessment (`PortfolioPage` adopted; `NewsLlmConfigForm` & `ProviderSettingsForm` guarded without forcing multi-slot secrets/routing into a single flat reducer; `NewsPage` & `DataUpdateDialog` handled by `newsSessionState.ts` and `selectionState.ts`).
  - Verified hardcoded `Row order`/`ASC`/`DESC` strings from the original audit are already localized via `import.colRowOrder`/`import.orderAsc`/`import.orderDesc`, trilingual dictionaries stay strictly aligned (1,865 keys, 0 placeholder mismatches), `custom-theme.css` remains CSP-safe, and `App.tsx` stays at `379` lines (`<= 380`).
- **UI22 — Coordinated Release Bump (`0.11.6` → `0.12.7`) & Full Offline Verification**:
  - Synchronized version `0.12.7` across `src/core/version.py`, `pyproject.toml`, `web/package.json`, `web/package-lock.json`, `docker-compose.yml`, `scripts/build_portable_release.py`, `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md`, `README.md`, `README_CN.md`, `UPGRADE.md`, `CHANGELOG.md`, and `tests/unit/test_step3_release_readiness.py`.
  - Added `web/src/hooks/__tests__/v0127_release_and_u21_u22.test.ts` covering `U21` reducer draft preservation/retry/commit/reset, late-init guards, trilingual key/placeholder parity, CSS/App line-budget checks, and `U22` preference fallback/release version parity.
  - SQLite Schema remains **`v19`** with zero migrations; no new persistent local preference keys introduced in `v0.12.7`.
  - Fixed a date-sensitive test fixture in `tests/unit/test_alerts_and_backtest.py` (`_bars` hardcoded `2026-12-10` aging past `AlertEngine._read_recent_bars`'s 20-day lookback on `2026-12-30`; switched to relative UTC dates).
  - Updated `v0121_interactive_flows.test.ts` and `v0123_tasks_commands_guards.test.ts` custom hook harnesses to support `useReducer` for `useFormDraft`.
  - Verification: Frontend `typecheck` 0 errors, Vitest `29/29` files / `214/214` tests passed (`1.18s`), Vite build & `CSP_OK` (`zh-CN` entry gzip `230,430` B ≤ `235,000` B, headroom `4,570` B), Ruff 0 errors, `mypy --strict` 0 errors (`236` files), `desktop --self-test` `SELF_TEST_OK`, `build_portable_release.py --dry-run` `DRY_RUN_OK version=0.12.7`, `docker compose config --quiet` `COMPOSE_CONFIG_OK`, backend offline `pytest` `503/503` verified (`502` initial + `1` fixed date-bomb re-verified `20/20`, `1` upstream `StarletteDeprecationWarning`).

## v0.12.6 — Portfolio Reconciliation & Masking, Research Provenance & Frozen Diff, News Round-Trip (2026-12-30)

- **UI18 — Portfolio Summary-to-Ledger Drilldown, FX Basis, Session Receipt & Amount Masking (`lib/portfolioMask.ts`, `lib/tradeImportState.ts`, `TradeImportModal.tsx`, `PortfolioHeroBento.tsx`, `PortfolioNavCard.tsx`, `PortfolioPage.tsx`)**:
  - Added pure helpers `formatMaskedValue()`, `filterPortfolioTrades()`, and `buildImportSessionReceiptView()` (explicit `scopeType: 'session_only'`, `hasServerBatchId: false`, preserving `sortOrder` without fabricating a persistent server batch ID).
  - Surfaced display currency, FX timestamp/source (`fx_as_of`, `fx_source`), and cash-flow vs P&L basis notes inside `PortfolioHeroBento`.
  - Added NAV basis range/currency/XIRR-unavailable notes and canvas click-to-filter-ledger drilldown (`onSelectTradeDate`) on `PortfolioNavCard`, plus per-holding `viewTradesBtn` (`holding-trades-*`) and active filter bar (`portfolio-trades-filter-bar`) on `PortfolioPage`.
  - Added session-only import receipt card (`portfolio-last-import-receipt`) with ledger jump, plus explicit session receipt note inside `TradeImportModal`.
  - Added optional local display-only amount masking toggle (`portfolio-mask-amounts-btn`, default off) covering hero cards, NAV hover tooltip equity, holdings cost/PnL, and ledger price/fee, with clear copy/export unmasked notices.
- **UI19 — Prediction Provenance & Backtest Frozen Export Diff (`lib/backtestDiff.ts`, `PredictionPanelCard.tsx`, `PredictionEvalSection.tsx`, `BacktestLabModal.tsx`)**:
  - Added pure helpers `diffBacktestFormState()` (preserving explicit `0` thresholds verbatim), `summarizeBacktestBlotter()`, and `formatBacktestModelSummary()`.
  - Added forecast provenance row (`pred-provenance-row`: effective model, origin/synthetic label, timestamp) on `PredictionPanelCard` and explicit out-of-sample evaluation scope note (`pred-eval-scope-note`, including `train_date_range` when provided) on `PredictionEvalSection`.
  - Added parameter diff chips (`backtest-param-diff`), one-click re-run button, provenance strip (`backtest-run-provenance`: date range, benchmark, initial capital, currency, model summary), explicit displayed vs total/blocked blotter count (`backtest-blotter-count`), and `reason` column on `BacktestLabModal` while keeping exports strictly bound to the frozen `result` record.
- **UI20 — News/Event-Study/Chart Round-Trip & Trilingual Enum Clarity (`lib/newsSessionState.ts`, `lib/labels.ts`, `ChartEventPopover.tsx`, `EventStudyDrilldownDrawer.tsx`, `NewsEventStudyView.tsx`, `NewsPage.tsx`)**:
  - Added lightweight in-memory `newsSessionState` preserving topic tab, sub-view, symbol/search filters, selected article, list scroll anchor, return-to-chart marker, and event-study query parameters across navigation without modifying `App.tsx` (kept at `379` lines, `<=380` contract).
  - Added recoverable missing-target notice (`news-focused-missing-banner`) when navigating from a chart event that is absent from the current list, plus `news-return-origin-btn` and `published_at` timestamp display inside `ChartEventPopover`.
  - Added trilingual formatters `formatMcapBucketLabel()`, `formatEventSigLabel()`, and `formatSentimentLabel()` in `lib/labels.ts`, exposing human-readable labels with raw backend codes preserved in `title`, small-sample tags (`< 5`), and explicit 50-sample API cap notice (`eventStudy.drawerLimitCapHint`) inside `EventStudyDrilldownDrawer`.
- **i18n & Testing (`U18`–`U20`)**:
  - Synchronized 23 new i18n keys identically across `zhCN.ts`, `zhTW.ts`, and `enUS.ts`.
  - Added `v0126_portfolio_research_news.test.ts` (12 tests).
  - Verification: Frontend `typecheck` 0 errors, Vitest `28/28` files / `208/208` tests passed, Vite build (`4.08s`) & `CSP_OK` (`zh-CN` entry gzip `230,430` B ≤ `235,000` B, headroom `4,570` B), Ruff 0 errors, `mypy --strict` 0 errors (`236` files), `desktop --self-test` OK, backend release/security `pytest` `128 passed` (`1` upstream `StarletteDeprecationWarning`). Package version remains `0.11.6`, SQLite Schema remains `v19`.

## v0.12.5 — Dual-Layer Chart Rendering, Acquisition Scope & Preflight Guard, Large-List Navigation (2026-12-30)

- **Entry Bundle Budget Headroom (`ChartWorkspace.tsx`)**:
  - Code-split `BacktestLabModal` and `AlertRuleModal` via `React.lazy` + `Suspense` (mounted only when open), lowering default `zh-CN` entry gzip from `233,842` B (`1,158` B headroom) to **`229,013` B** (**`5,987` B headroom** even after adding `UI15`–`UI17` and 42 trilingual keys).
- **UI15 — Dual-Layer Canvas Separation, Visibility Pause & Keyboard Data Access (`chartCanvasRenderer.ts`, `ChartWorkspace.tsx`, `MarketMainView.tsx`, `index.css`)**:
  - Split `renderChartCanvas()` into shared `ChartLayerContext` + `renderChartBaseCanvas()` (static background, grids, axes, candles, overlays, VWAP, news/macro markers, prediction fan, sub-chart) and `renderChartOverlayCanvas()` (last-close pill, crosshair, axis tags) while keeping `renderChartCanvas()` exported as a backward-compatible wrapper.
  - Wired stacked `.chart-canvas--base` (`aria-hidden="true"`) and `.chart-canvas--overlay` (`role="img"`, `tabIndex={0}`) layers plus `data-base-draws` / `data-overlay-draws` telemetry attributes so static pointer hover never rebuilds the base layer.
  - Added `visible` prop (passed from `MarketMainView`) pausing redraws and cancelling pending pointer rAF while hidden.
  - Added screen-reader live readout (`chart-kb-readout`) on keyboard bar navigation and a `chart-copy-visible-btn` action copying visible OHLCV bars as TSV with explicit forecast-exclusion notice.
- **UI16 — Acquisition Scope Breakdown, Preflight Revision Guard & Submit Lock (`lib/selectionState.ts`, `DataUpdateDialog.tsx`)**:
  - Added pure helpers `computeSelectionSummary()`, `buildPreflightRequestKey()`, `evaluateAcquisitionDispatch()`, `clearAllSelection()`, and `selectRegionSymbols()` separating matched rows, cross-region retained symbols, and final deduplicated target count.
  - Added monotonic `preflightSeqRef` + `currentPreflightKey` invalidation (keyed strictly on target/range/source signature so pool symbol reconciliation cannot self-invalidate), preventing late preflight responses from overwriting newer selections and never showing unknown counts/ETA as `0`.
  - Separated target confirmation from ETA availability: explicit `symbols` selections can proceed with a clear no-ETA warning when preflight is unavailable, while broad scopes (`all`/`pool`/`watchlist`) require a confirmed preflight count and expose a retry control (`preflight-retry-btn`).
  - Added explicit `clear-all-selection-btn` and `select-current-region-btn` controls, synchronous `submitInFlightRef` double-submit lock, and task-ID submission toast (`update.submittedToast`).
- **UI17 — Paged Semantic Import Table & Windowed Logs Navigation (`TradeImportModal.tsx`, `LogsPage.tsx`)**:
  - Upgraded `TradeImportModal` preview to a semantic 9-column table (`<thead>`) with `50`-row pagination preserving the full `commitSnapshot` and total counts, unparsed row count (`trade-import-unparsed-count`), `nextErrorBtn`, `jumpLastBtn`, `jumpRowInput`, and expandable/copyable full error text (`trade-import-copy-error-btn`).
  - Upgraded `LogsPage` with a retention/export metadata bar (`logs-meta-bar`: visible count, retained count vs `1,500` cap, server-side sanitized archive semantics), paused-stream new-entry counter (`pendingWhilePaused` on `logs-resume-new-btn`), and bounded `250`-row rendering window (`logs-load-earlier-btn`) while preserving full-visible copy.
- **i18n & Testing (`U15`–`U17`)**:
  - Synchronized 42 new i18n keys identically across `zhCN.ts`, `zhTW.ts`, and `enUS.ts`.
  - Added `v0125_chart_acq_lists.test.ts` (10 tests).
  - Verification: Frontend `typecheck` 0 errors, Vitest `27/27` files / `196/196` tests passed (`1.13s`), Vite build `286ms` & `CSP_OK` (`zh-CN` entry gzip `229,013` B ≤ `235,000` B), Ruff 0 errors, `mypy --strict` 0 errors (`236` files), `desktop --self-test` OK, backend release/security `pytest` `128 passed` (`1` upstream `StarletteDeprecationWarning`). Package version remains `0.11.6`, SQLite Schema remains `v19`.

## v0.12.4 — Responsive Workspace, Onboarding States, Watchlist Continuity & Accessibility (2026-12-30)

- **UI12 — Responsive Topbar, Market Workspace Hysteresis & Focus Mode (`useUiPreferences.ts`, `MarketMainView.tsx`, `ChartHeroHeader.tsx`, `DockToggleBar.tsx`, `SettingsAppearanceTab.tsx`, `SettingsPage.tsx`, `App.tsx`, `index.css`)**:
  - Added pure helper `computeEffectiveMarketLayout()` with hysteresis around the `1179/1180px` split/stacked boundary (`split -> stacked` at `<1168px`, `stacked -> split` at `>=1192px`) and `scrollbar-gutter: stable` on `.moss-canvas--market` to prevent boundary thrashing without unmounting charts or resetting visible bar ranges.
  - Added persisted `chartFocusMode` preference (`mie.chartFocusMode`) and `resetLayoutPreferences()` while strictly separating temporary small-viewport auto-collapse (`autoCollapsedDock`) from saved `dockCollapsed` user preferences; widened/restored viewports return to the user's original state.
  - Exposed focus-mode and layout-reset controls in `MarketMainView` (`market-focus-mode-toggle`) and `SettingsAppearanceTab` (`settings-focus-mode-toggle`, `settings-dock-reset`).
  - Enabled long-symbol-name wrapping on `.moss-hero-title`, wrapping on `.moss-hero-price-row`, and surfaced explicit cached-data badges (`chart-hero-cache-badge`) beside visible quality warnings in `ChartHeroHeader`.
  - Added responsive compact rules (`<=1279px` / `<=1120px`) shrinking topbar search width, hiding low-frequency button text labels while preserving icons and `aria-label`, auto-hiding `.watchlist-pinned-rail` on narrow desktops so it never overlaps the chart, and keeping `App.tsx` at `379` lines (`<=380` contract).
- **UI13 — Five Onboarding States & Watchlist Continuity/Undo Protection (`OnboardingEmptyState.tsx`, `WatchlistPopover.tsx`, `useWatchlist.ts`, `ChartWorkspace.tsx`)**:
  - Extended `OnboardingEmptyState` with `OnboardingStateKind` and `resolveOnboardingState()` to distinguish `cold_start`, `single_symbol`, `disconnected`, `stale_cache`, and `provider_unready`, each presenting one primary action, one recovery entry, and explicit network/local-write scope notices before pulling online bars.
  - Preserved watchlist filter query on close/reopen with an explicit clear-filter button (`watchlist-clear-filter-btn`), added keyboard reorder buttons (`watchlist-move-up-*` / `watchlist-move-down-*`, `28×28px`), displayed explicit reorder-disabled guidance (`watchlist-reorder-hint`) when filtered/grouped/sorted, and restored trigger focus on Escape.
  - Fixed `useWatchlist` undo conflict protection via `latestWatchlistRef`: if the removed symbol was already re-added before clicking Undo, undo preserves the newer edits and notifies the user instead of overwriting.
- **UI14 — Shared Tokens, Modal Focus Fallback, Toast Deduplication & Reduced Motion (`index.css`, `useDisplay.ts`, `useToast.tsx`, `TopbarIndexStrip.tsx`, `TopbarControls.tsx`)**:
  - Consolidated `--space-1..4`, `--radius-control`, `--radius-card`, and `--focus-ring` tokens, expanded `@media (prefers-reduced-motion: reduce)` across `.page-enter`, `.toast-card`, and `.moss-pill`.
  - Updated `useModalBehavior()` close focus restoration to fall back to `main h1, [data-page-heading], main` when the original trigger unmounted (guarded against `typeof document === 'undefined'`), and restored trigger focus on `TopbarIndexStrip` picker Escape.
  - Added `deduplicateToast()` (`1500ms` window) in `useToast.tsx` to coalesce duplicate `variant + message` live-region announcements.
  - Corrected `TopbarShortcutsPopover` dock toggle key hint from `B` to `Ctrl+J` / `⌘J` to match actual listener behavior.
- **i18n & Testing (`U12`–`U14`, `U04`, `U10`, `U11` regression)**:
  - Synchronized 17 new i18n keys identically across `zhCN.ts`, `zhTW.ts`, and `enUS.ts`.
  - Added `v0124_layout_onboarding_a11y.test.ts` (8 tests) and extended `watchlistPopover.test.ts` (+2 tests).
  - Verification: Frontend `typecheck` 0 errors, Vitest `26/26` files / `186/186` tests passed (`1.14s`), Vite build `1.67s` & `CSP_OK` (`zh-CN` entry gzip `233,842` B ≤ `235,000` B), Ruff 0 errors, `mypy --strict` 0 errors (`236` files), `desktop --self-test` OK. Package version remains `0.11.6`, SQLite Schema remains `v19`.

## v0.12.3 — Unified Jobs Count, Command Palette & Leave-Confirmation Guards (2026-12-30)

- **UI09 — Unified Jobs Count, Instance-Restart Reset & 3-State Close Guard (`api/jobs.ts`, `useUnifiedJobs.ts`, `TopbarControls.tsx`, `TaskDrawer.tsx`, `TaskDrawerJobsTabs.tsx`, `CloseConfirmModal.tsx`)**:
  - Added authoritative total calculation `computeSnapshotActiveTotal()` in `useUnifiedJobs.ts` and exposed `activeCountAuthoritative` plus explicit 3-state `CloseReadinessState = 'idle' | 'busy' | 'unknown'`. `TopbarTaskMenu` consumes `totalActiveCount` and `activeCountAuthoritative` directly so a capped 10-row list never under-counts a 15-job snapshot (`12 acq + 2 train + 1 pred`), while missing snapshots display an explicit `≥` / unconfirmed indicator.
  - Guarded `subscribeUnifiedJobsEvents` and `useUnifiedJobs` with monotonic `instanceEpoch` tracking so server restarts reset stale state and ignore late HTTP re-fetches from previous instances.
  - Returned `'unknown'` whenever stream is non-live/stale and re-checking fails instead of returning `false`/`'idle'`. `CloseConfirmModal` renders an explicit unknown-task state with Retry Check, Cancel, Minimize to Tray (when available), and Exit Anyway.
  - Surfaced all non-live stream states (`connecting`, `paused`, `reconnecting`, `error`) with last confirmed timestamp in `TaskDrawer.tsx`, and added stop-request acknowledgement/failure notices in `TrainingJobsTab` and `PredictionJobsTab`.
- **UI10 — Unified Command Palette Model, Keyboard/Mouse Parity, IME & ARIA (`lib/commandPalette.ts`, `TopBar.tsx`)**:
  - Extracted `buildCommandPaletteOptions()`, `findNextEnabledOptionIndex()`, `resolveValidActiveOptionIndex()`, and `isImeComposingEvent()` into `src/lib/commandPalette.ts`. Combined direct symbols, commands, recent, watchlist, search results, and explicit online search into one deduplicated ordered list shared by keyboard and mouse via `executeOption()`.
  - Wired combobox ARIA attributes (`role="combobox"`, `aria-autocomplete="list"`, `aria-expanded`, `aria-controls`, `aria-activedescendant`, per-option DOM IDs and screen-reader type labels), separated keyboard highlight (`data-active`) from active security selection (`aria-selected` / `data-selected`), guarded IME composition events (`isComposing` / `keyCode === 229`), skipped headers/disabled options, preserved high-cost confirmations, and locked rapid repeat execution.
  - Typing `"系统设置"` with zero securities now highlights and executes `go-settings` on `Enter` with zero online search calls; cancelled commands returning `false` keep the search term and palette intact.
- **UI11 — Navigation Guard Order, Nested Modal Stack, Risk Draft Controls & Import Close Consistency (`App.tsx`, `AppOverlays.tsx`, `useDisplay.ts`, `PortfolioPage.tsx`, `TradeImportModal.tsx`)**:
  - Updated `navigateToPage()` to return `boolean` and gated `handleOpenLogsPage` (unread error clearing & log fetch), `TopBar` / `WatchlistPopover` / `PortfolioPage` / `NewsPage` symbol switches, `openSettings`, and `MarketMainView` news-event focus strictly behind confirmed navigation. Kept `App.tsx` at `379` lines (`<= 380` contract).
  - Added a module-level `modalStack` to `useModalBehavior()` so nested modals only trap focus and close the topmost layer on `Escape`.
  - Added risk draft discard (`risk-discard-limits-btn`), save-failure retry (`risk-retry-save-btn` + preserved draft), and server conflict detection/accept (`risk-conflict-banner` / `risk-accept-server-btn` backed by `lastServerRiskRef`) in `PortfolioPage.tsx`.
  - Aligned `TradeImportModal.tsx` `safeClose`, Escape guard, backdrop click, X button, and always-visible bottom cancel button to block on `closeBlocked` (`busy || phase === 'unknown_result'`).
- **i18n & Testing (`U09`–`U11`, `U02` regression)**:
  - Synchronized 21 new i18n keys identically across `zhCN.ts`, `zhTW.ts`, and `enUS.ts`.
  - Added `v0123_tasks_commands_guards.test.ts` (7 tests) verifying `U09`, `U10`, `U11`, and `U02` close consistency.
  - Verification: Frontend `typecheck` 0 errors, Vitest `25/25` files / `176/176` tests passed (`1.03s`), Vite build `6.84s` & `CSP_OK` (`zh-CN` entry gzip `231,560` B ≤ `235,000` B), Ruff 0 errors, `mypy --strict` 0 errors (`236` files), `desktop --self-test` OK. Package version remains `0.11.6`, SQLite Schema remains `v19`.

## v0.12.2 — Async Consistency Across Market, Prediction, Event Study & i18n (2026-12-30)

- **UI05 — Market Intraday Refresh, Quality Authority & Freshness Clock (`useMarketWorkspace.ts`, `ChartWorkspace.tsx`, `MarketMainView.tsx`, `api/market.ts`, `api/system.ts`, `types/market.ts`)**:
  - Replaced manual `requestId` counters with independent `createRequestGuard()` instances for market loading, intraday refresh, and dock breadth/sector fetches; added optional `signal?: AbortSignal` to `fetchIndicators`, `fetchQuote`, `fetchRelativePerformance`, and `fetchIntradayBars` so `A -> B -> A` switches cancel stale work and prevent late callbacks or errors from mutating newer views.
  - Updated `handleFetchIntraday` to validate against an active view ref (`activeViewRef`) and abort immediately on `viewKey` changes so a late intraday response for symbol A never triggers `loadMarket()` or overwrites timezone/retention settings on B.
  - Stopped fabricating `qualityStatus = 'PASS'` when `/indicators` omits an authoritative quality status (shows `UNKNOWN` / pending verification unless backend provides `data_quality_status` or the exact same `(viewKey, latestTs)` snapshot has a verified `BarsResponse` quality). Added expandable footer source-info popover (`chart-meta-toggle` / `chart-meta-panel`) surfacing raw origin, cache status, data-as-of, last refresh timestamp, and quality status.
  - Decoupled market freshness evaluation from network requests via a visibility-aware 30s clock (`focus` / `visibilitychange` resume) and optional injectable `now?: Date` prop on `ChartWorkspace`.
- **UI06 — Prediction Model Race, Probabilities & Fallback Clarity (`predictionGuard.ts`, `usePredictionWorkbench.ts`, `PredictionPanelCard.tsx`, `ChartWorkspace.tsx`, `api/prediction.ts`)**:
  - Added `src/lib/predictionGuard.ts` (`normalizeDirectionProbabilities`, `isFiniteForecast`, `isPredictionValidForView`, `resolveModelFallbackNotice`). Strictly accepts finite `[0, 1]` probabilities while preserving real `0%` and returning `null` for missing/NaN/out-of-range values.
  - Unified `loadPrediction` and `handleSelectArenaModel` under a shared `forecastGuard` (plus separate `arenaFetchGuard` and `compareGuard`), passing `AbortSignal` to `fetchForecast` and `fetchArenaLeaderboard`. Late `MA` success or failure after switching to `MB` is silently ignored; async prediction task callbacks now verify both symbol and horizon.
  - `PredictionPanelCard` distinguishes missing probabilities (`walkForward`-only renders `—` + `暂无预测概率` + `pred-eval-only-hint`, never `0%`) from real `0%`, surfaces real model fallback (`pred-fallback-notice`), clarifies quote-scaled target price basis (`pred-price-basis`), and notes daily forecast retention in intraday view. `ChartWorkspace` footer fan legend now gates strictly on `activePrediction` (aligned symbol, non-intraday, finite bounds).
- **UI07 — Event Study Snapshot Binding, Debounce/IME & Drilldown Guard (`NewsEventStudyView.tsx`, `EventStudyDrilldownDrawer.tsx`, `api/news.ts`)**:
  - Bound benchmark, window, mode, sentiment, symbol, KPI cards, chart, and heatmap to a single atomic `AppliedStudySnapshot` guarded by `studyGuardRef` (`AbortSignal` + sequence token). Removed the `overview_windows[0]` fallback so missing windows render an explicit `event-study-window-missing` state; refresh failures with an existing snapshot show `event-study-stale-warning` citing the snapshot's actual benchmark and window.
  - Added 250ms debounce on symbol input paused during IME composition (`onCompositionStart` / `onCompositionEnd`) with immediate commit on `Enter`.
  - Guarded drilldown sample loading with `drilldownGuardRef` bound to study snapshot version + cell key; changing study filters or closing the drawer aborts in-flight sample fetches so stale samples cannot backfill. `EventStudyDrilldownDrawer` displays `shown / total` whenever `total > samples.length`.
- **UI08 — Monotonic Locale Switching Guard (`i18n/I18nContext.tsx`)**:
  - Guarded every `setLocale` call (including cache hits) and initial lazy-load effect with `localeGuardRef`. Late slow dictionary downloads may still populate `DICTIONARIES` cache without hijacking active `locale`, `document.documentElement.lang`, `document.title`, or `localStorage`. Added optional `localeError` / `retryLocale` state on failed lazy loads and memoized provider value.
- **Documentation & Verification (`U05`–`U08`, `U03`/`U04` cross-check)**:
  - Synchronized 24 new i18n keys identically across `zhCN.ts`, `zhTW.ts`, and `enUS.ts`.
  - Added `v0122_async_consistency.test.ts` (8 tests) and `v0122_event_study_and_i18n.test.ts` (6 tests), covering `A -> B -> A`, late failure/finally, 30 randomized independent-guard rounds, walkForward-only vs real `0%`, fallback notices, debounce/IME/Enter, missing window, drilldown abort, and slow/failed i18n chunk switching.
  - Verification: Frontend `typecheck` 0 errors, Vitest `24/24` files / `169/169` tests passed (`5.09s`), Vite build `787ms` & `CSP_OK` (`zh-CN` entry gzip `228,874` B ≤ `235,000` B), Ruff 0 errors, `mypy --strict` 0 errors (`236` files), `desktop --self-test` OK, `pytest` contract/security (`128 passed`, 1 `StarletteDeprecationWarning`). Package version remains `0.11.6`, SQLite Schema remains `v19`.

## v0.12.1 — Account Scope, Import Revision Guard & Single-Mapping Delta Semantics (2026-12-30)

- **UI01 / UI03 — Unified Account Scope & Async Ordering (`PortfolioPage`, `TradeEntryModal`, `PortfolioRebalanceDrawer`, `portfolioScope.ts`, `requestGuard.ts`)**:
  - Added `src/lib/portfolioScope.ts` (`empty` / `single` / `aggregate` / `invalid` modes) and removed silent fallback to `accounts[0]` for cost-method switching, CSV import, rebalance, trade entry (`requireExplicitAccount`), and position ownership resolution.
  - Added `src/lib/requestGuard.ts` (monotonic sequence token + `AbortController` cancellation) and optional `signal?: AbortSignal` on `fetchPortfolioAccounts`, `fetchPortfolioSummary`, and `fetchPortfolioTrades` so out-of-order `A slow / B fast`, `A fail / B success`, and `A -> B -> A` switches never overwrite newer state, clear loading prematurely, or leak stale snapshots into rebalance/export/risk inputs (unsaved risk edits preserved across same-scope refreshes).
  - Bound write actions (cost method, price alerts, trade create/delete) to the initiating account ID and label; multi-account aggregate view shows per-account cost method chips and disables account-scoped mutators until a concrete account is selected.
- **UI02 — Import Revision Lifecycle & Immutable Commit Snapshot (`TradeImportModal`, `tradeImportState.ts`)**:
  - Separated `inputRevision`, `parsedRevision`, and `mappingRevision` with explicit phases (`idle`, `input_dirty`, `parsing`, `parsed`, `previewing`, `ready`, `committing`, `done`, `unknown_result`, `error`). Editing text or switching files immediately clears old parsed rows/headers/preview and aborts in-flight callbacks (0 preview requests until re-parsed); file parse failure preserves the new source label and error with old rows cleared.
  - Frozen immutable `commitSnapshot` locks payload (`account_id`, `mapping`, `rows`, `sort_order`, `expected_preview_revision`, `allow_partial: false`) with synchronous double-click guard, client-side `MAX_CLIENT_IMPORT_ROWS = 2000` check, tri-lingual labels/receipt, and `unknown_result` lock on network/timeout/5xx commit errors.
- **UI04 — Single-Mapping Market Direction Semantics (`marketTone.ts`, `chartHelpers.ts`, `ChartWorkspace`, `portfolioUtils.ts`, `InsightDock`, `PredictionPanelCard`, `TopbarIndexStrip`, `WatchlistPopover`, `TopBar`, `PortfolioNavCard`, `BacktestLabModal`)**:
  - Eliminated duplicate `INTL` inversions across DOM classes, inline color vars, swatch dots, drawdown fills, price flash, and Canvas `readChartThemeTokens`. Business logic maps numbers strictly to `up` / `down` / `flat` / `unavailable`; CSS (`:root[data-color-scheme=...]`) maps `--up` / `--down` once.
  - Invalidated `ChartWorkspace` `chartTheme` memo via `fontScaleEpoch` on `data-theme`, `data-color-scheme`, and `data-font-scale` mutations while retaining no-DOM fallbacks.
- **Testing & Reusable Fixtures (`U01`–`U04`)**:
  - Added `src/test-utils/asyncFixture.ts` (`createDeferred`, `createEventRecorder`, `createTwoAccountFixture`) and two suites (`v0121_account_import_tone.test.ts`, `v0121_interactive_flows.test.ts`) verifying all 24 `theme × scheme × input` cases, 30 randomized async race rounds, interactive `TradeImportModal` and `PortfolioPage` callbacks, and updated two legacy assertions expecting inverted `INTL` class polarity.
  - Verification: Frontend `typecheck` 0 errors, Vitest `22/22` files / `155/155` tests passed, production build & CSP OK (default `zh-CN` entry gzip `226,182` B ≤ `235,000` B), Ruff 0 errors, `mypy --strict` 0 errors (`236` files), `desktop --self-test` OK, `pytest` contract/security (`128 passed`) & portfolio/import unit tests passed. Package version remains `0.11.6`, SQLite Schema remains `v19`.

## v0.11.6 — Packaging Hardening, Coordinated Release Bump & Upgrade Readiness (2026-12-29)

- **Coordinated Release Version (`0.11.6`)**: Synchronized `src/core/version.py`, `pyproject.toml`, `web/package.json`, `web/package-lock.json`, `docker-compose.yml`, `README.md`, `README_CN.md`, `UPGRADE.md`, `CHANGELOG.md`, `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md`, `scripts/build_portable_release.py`, and `tests/unit/test_step3_release_readiness.py`.
- **Portable Builder & Packaging (`SCR-02`–`04`, `SCR-06`, `OPS-02`–`04`)**:
  - Pinned official SHA-256 digest verification for `python-3.11.9-embed-amd64.zip` in `scripts/build_portable_release.py`; derived `python<XY>.zip` and `python<XY>._pth` dynamically from `PYTHON_EMBED_VERSION`; made `--dry-run` strictly zero-write (no `.ico` overwrite or directory creation); upgraded purity filtering to case-insensitive matching covering `.env`/`.env.*` (keeping `.env.example`), `.vault_master.key`, `.key`, `.pem`, `.p12`, `.pfx`, `.sqlite`, `.sqlite3`, `.db-journal`, `.bak`, `.tmp`, `.git`, `.github`, `.runtime`, and runtime `data/` subtrees.
  - Updated `scripts/clean_cache.py` to prune `data/`, `web/node_modules/`, `.git/`, and preserved venvs during `os.walk(..., topdown=True)` instead of recursing via `rglob`.
  - Updated `pyproject.toml` coverage configuration (`addopts` & `[tool.coverage.run].source`) to include `alerts`, `desktop`, and `portfolio`.
  - Updated `MANIFEST.in` (added `UPGRADE.md`, `CHANGELOG.md`, `.dockerignore`, `Dockerfile`, `docker-compose.yml`, `docs/`; dropped missing `.gitattributes`; pruned `dist_release`/`runtime`; excluded keys/DB/backups) and `.gitignore` (added `.vault_master.key`, cert/key, SQLite journal, and backup patterns).
  - Hardened `Dockerfile` (pinned multi-arch base image digests, read-only code ownership, removed unused `/app/.cache/logs`, writable `/app/data`, `/app/.cache`, `/app/logs` only) and `docker-compose.yml` (`127.0.0.1` default host port binding, `read_only: true`, `tmpfs: /tmp`, `cap_drop: ALL`, `no-new-privileges:true`, named `mie-cache` volume).
- **Documentation & SDK Alignment (`DOC-01`–`03`)**:
  - Rewrote `docs/CUSTOM_MODEL_PLUGIN_SDK_CN.md` with the exact 29 feature names, order, formulas, fallback metadata, `target_mode`, static AST scan, explicit SHA-256 approval, and subprocess sandbox flow from `src/models/feature_pipeline.py` and `src/models/plugin_ast.py`.
  - Synchronized `README.md`, `README_CN.md`, `UPGRADE.md`, `.env.example` (commented optional runtime overrides incl. `MIE_VAULT_MASTER_KEY`), and `CHANGELOG.md` (`0.10.7`–`0.11.6`, fixing `1600×1000` preset and merged test filenames).
- **Verification**: Release metadata, clean-tree checks, migration/backup/rollback verification (`v1`→`v19`, `v17`→`v18`→`v19`, failure rollback), offline pytest with coverage, Ruff, strict mypy, `desktop --self-test`, frontend typecheck/Vitest/build/CSP, portable `--dry-run`, and `docker compose config --quiet`. *(Docker daemon image build/run reported accurately as not executed when Docker Desktop engine is offline.)*

## v0.11.5 — Engineering Maintenance, Strict Typing & Modular Splits (2026-12-29)

- Cleared `ruff check config src desktop tests scripts --no-fix` (`158 → 0`) and `mypy --strict --explicit-package-bases config src desktop` (`455 → 0`, adding `SQLiteMixinBase`/`ParquetMixinBase` typing protocols and literal `__all__` exports).
- Split 17 >800-line backend modules + `market_watchlist.py` (all `src/*.py` ≤ 788 lines) with backward-compatible re-export facades; added missing `src/models/{baselines,ml,validation}/__init__.py`; split `web/src/types.ts` into 17 domain modules; extracted 11 pure-presentational `.tsx` components (106–401 lines) + `chartCanvasRenderer.ts`; added `useFormDraft.ts` and removed unused `onCatalogUpdated`.
- Completed `API-05`–`09`, `STG-16` LIKE escaping, `STG-17` regression, `ML-16` `random_seed=0` preservation, `NWS-05` domain-boundary blocking & `MEDIATEK` alias, `SCR-05` `--io-profile` flag, unified audit log redaction, `fx_service` pinned SSRF guard, fresh baseline vs stepwise `v19` schema equality test, and `AppContainer` double lifecycle verification. (`497` offline backend tests, `141` frontend tests passed.)

## v0.11.4 — Realtime Job Stream, UX Polish & Performance Baselines (2026-12-29)

- Added shared `UnifiedJobsHub` (`src/api/v1/jobs.py`) with active-first pagination, independent full active counts across acquisition/training/prediction, `SERVER_INSTANCE_ID`, monotonic `version`, bounded drop-oldest queues, and excluded streaming `/events`/`/stream` endpoints from HTTP latency histograms.
- Upgraded SSE client reconnection (`appendSseChunk`, jittered backoff, auth-error pause, visibility pause/resume, shared alert bus in `AlertCenterPopover`), `useUnifiedJobs.ts`, `TaskDrawer` stale-state recovery, `useDesktopWindow` bounded handshake retry (removing blind 300 ms release), `TradeImportModal` accessibility/chunked Base64, `WatchlistPopover` valid DOM editing, CSS tokens, `BASE_URL` theme refresh, `showAllSymbols` reload, and `marketRouting` dirty tracking.
- Implemented lazy i18n locale loading (default `zh-CN` first-load gzip `285.91 kB → 225.69 kB`), decoupled `ChartWorkspace` observers + `rAF` throttling + hidden-tab pause, and bounded `enqueue_batch_async` writes (`721.0 ms / 4 flushes → 182.2 ms / 1 flush` on 4-symbol temp disk test).

## v0.11.3 — Quantitative Research Correctness, Paper Journal & Reproducible Reports (2026-12-29)

- SQLite Schema incremental migration **`v18 → v19`** (`src/storage/sqlite/migrations_v19.py`): added append-only simulation tables (`paper_signals`, `paper_fills`, `paper_journal_state`, `paper_audit_log`) strictly separated from real portfolio tables, plus `research_runs` for deterministic report replay.
- Enforced exact model matching, out-of-sample eligibility boundaries, `open_to_open` 1-day target mode, `build_purged_splits` label-end isolation, fold-safe conformal calibration, coverage/fallback metadata, unified Wilder RSI & zero-target Sortino, `PredictionScorecard`, and A-share T+1/limit/partial-fill/missing-price backtest guards.
- Added `src/portfolio/paper_journal.py` (`is_simulation: true` `/api/v1/portfolio/paper/*` endpoints), full-input `data_snapshot_sha256` & `run_id` replay (`GET /api/v1/analysis/backtest/runs/{run_id}`), multi-page PDF + CSV export with CJK font warnings and explicit `0.0` NAV retention, and symbol-calendar-first `event_study.py` alignment.

## v0.11.2 — Data Integrity, Transaction Isolation, Recovery & Multi-Market Hardening (2026-12-29)

- Fixed `D01`–`D06`, `J01`, `J03`, `M01`–`M04`, `B02`, `B03`, `F01`, `F03`: strict transaction ownership & rollback isolation, idempotent startup recovery for legacy `INTERRUPTED`/`cancelling` states, case-sensitive drawing timeframes (`1M` vs `1m`) with `needs_review` protection for legacy ambiguous drawings, strict 2,000-row / 5,000,000-char trade import (`openpyxl>=3.1`, `external_id` deduplication, deterministic ordering, preview revision binding), subperiod TWR & optional daily FX estimation metadata.
- Hardened Parquet `bar_coverage` delta counting, `reconcile_with_disk` path guard, backfill `read_tail`, UTC/naive timestamp alignment, shutdown queue draining, multi-market trading calendars through **2028** with cron-based exchange-timezone scheduling (`B02`/`DQ-01`), read-only `ai_direction_flip` alerts with rule-level `webhook_notify`, `NWS-03` regional benchmarks, and Win64 `ctypes`/UTF-16 emoji tray/origin-checked `JsApi` desktop guards.

## v0.11.1 — Security Hardening Baseline (2026-12-28)

- Separated static AST plugin scanning (`scan_custom_plugins`, zero `exec_module`) from explicit zero-trust SHA-256 approval (`/trust`) and isolated subprocess sandbox execution (Job Object / `setrlimit`, `_DeniedSocket`, streaming caps, timeout tree-kill).
- Fixed cross-origin credential leaks in LLM and provider probes, SSRF redirect stripping & 6to4/Teredo IP blocking, `SecretVault` master-key support (`MIE_VAULT_MASTER_KEY`) & fail-closed behavior, `PATCH` CORS + persisted `read_only_mode`, auth failure lockout, shared `escape_csv_cell()`, async pinned-SSRF Webhook delivery, diagnostics `WARNING`/`ERROR` log query, `scripts/clean_cache.py` default log preservation, and root `.dockerignore`. *(Archived with package version held at `0.10.10`.)*

## v0.10.10 — Structural Cleanup, Dependency Convergence & Clean Portable Release (2026-12-27)

- Synchronized release metadata to **`0.10.10`**, consolidated tests by domain (backend 93 → 22 files, frontend 37 → 19 files), pruned 4 unused files, 80 unused i18n keys, and 2 dead CSS selectors, and narrowed `pyproject.toml` core dependencies (`xgboost` in `[ml]`, `pywebview` in `[desktop]`).

## v0.10.9 — Provider Dropdown, Empty-DB Quote Guard & Build Warning Fixes (2026-12-25)

- Fixed `DataUpdateDialog` provider health parsing and expanded acquisition provider allowlist (`stooq`/`tushare`/`custom`).
- Avoided HTTP 404 `/market/quote` requests on empty initial DBs, split i18n bundles into dedicated chunks, eliminated LightningCSS/Vite chunk warnings, and synced `document.title` and `<html lang>` immediately on locale switch.

## v0.10.8 — Desktop Window & Chart Toolbar Refinements (snapshot diff)

- *(No standalone report archived; verified from `ver/0.10.7` → `ver/0.10.8` snapshot diff of 12 changed files.)*
- Refined `desktop/launcher.py`, `desktop/window_state.py`, `DesktopShellSettingsCard.tsx`, `ChartToolbar.tsx`, `ChartWorkspace.tsx`, `chartHelpers.ts`, `PortfolioPage.tsx`, `App.tsx`, `index.css`, and tri-lingual i18n bundles.

## v0.10.7 — Snapshot Cleanup & Desktop/Provider Refinements (snapshot diff)

- *(No standalone report archived; verified from `ver/0.10.6` → `ver/0.10.7` snapshot diff: removed 6 `src/market_insight_engine.egg-info/*` files, updated 47 files.)*
- Refined desktop shell modules (`bridge`, `display`, `launcher`, `preflight`, `server`, `tray`, `window_state`), market providers (`akshare`, `baostock`, `yahoo`, `health`), API routes (`app`, `market_stream_hub`, `analysis`, `ml`, `system_core`), and packaging metadata.

## v0.10.6 — Desktop Native Polish, Tray Resident Mode & `0.10.x` Wrap-Up (2026-12-25)

### Added
- **Staged Localized Splash & Inline Error Recovery (`C-1`)**: Added `on_stage` callbacks (`preflight` → `engine` → `database` → `ready`) and localized inline recovery actions (**Retry Startup**, **Open Logs**, **Quit**).
- **Window Geometry Persistence, Resizing & `data/` Bridge (`C-1`)**: Added `desktop/window_state.py` persisting `.cache/runtime/window_state.json` atomically (`min 1024×640`, presets: `compact` `1280×720`, `standard` `1600×1000`, `large` `1920×1080`, multi-monitor clamping) and `JsApi.open_data_dir()`.
- **Close Guard & Zero-Dependency Win32 System Tray (`C-1`)**: Added pure-`ctypes` `desktop/tray.py` and `CloseConfirmModal.tsx` guarding unsaved settings changes and active background jobs.
- **Coalesced Lightweight Native Notifications (`C-1`)**: Replaced cold-start `powershell.exe` toasts with `NotificationCoalescer` + native Win32 `NIF_INFO` tray balloons (`1.2s` debounce).
- **Tests**: Originally added `test_v0106_desktop_native.py` and `v0106DesktopNative.test.ts` (later merged in `v0.10.10` into `tests/unit/test_desktop_portable_and_governance.py` and domain-grouped `web/src/hooks/__tests__/desktop_shell.test.ts`).

## v0.10.5 — Unified Job Center & Quant Research Loops (2026-12-25)
- SQLite Schema incremental migration `v17 → v18` (`batch_id`/`batch_index`/`batch_total` on `ml_training_tasks`, `group_name` on `watchlist`, new `chart_drawings` table).
- Unified `/api/v1/jobs` & `/api/v1/jobs/events`, watchlist groups/notes/reorder, CSV/Excel trade batch importer, optional local Webhook & `indicator_signal` alerts, and chart drawing persistence.

## v0.10.4 — ML Deduplication, Secret Vault Unification & Frontend Slimming (2026-12-25)
- Unified ML payload serialization (`models/artifact_security.py`), purged fold metrics (`models/validation/fold_metrics.py`), `core/secret_vault.py`, route-level `React.lazy`, SSE status frames, and modular components.

## v0.10.3 — AppContainer DI, SSE Broadcast Hub & Hot-Path Speedups (2026-12-25)
- Introduced `AppContainer` DI (`src/api/container.py`), `MarketStreamHub`, shared `src/api/sse.py`, sync route offloading, and Facade splits.

## v0.10.2 — Storage Layer Modularization & WAL / Parquet Optimization (2026-12-25)
- Split `sqlite_meta.py` into `src/storage/sqlite/` and `parquet_manager.py` into 5 modules; added `mode=ro` WAL read pool, two-phase `reconcile_with_disk`, and `AsyncRawArchiveQueue`.

## v0.10.1 — Concurrency Bleeding Control & High-ROI Fixes (2026-12-25)
- Wrapped async SQLite writes in `_write_section()`, added `RLock` bars cache, shared portfolio account locks, `ZoneInfo` exchange timezones, EastMoney circuit reset, and `/api/v1/system/diagnostics/quick-check`.
