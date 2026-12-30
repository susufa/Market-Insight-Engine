import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { createDeferred, createTwoAccountFixture } from '../../test-utils/asyncFixture';
import {
  COMMAND_PALETTE_LISTBOX_ID,
  buildCommandPaletteOptions,
  findNextEnabledOptionIndex,
  getCommandPaletteOptionDomId,
  isImeComposingEvent,
  resolveValidActiveOptionIndex,
} from '../../lib/commandPalette';

type CleanupFn = () => void;

interface HookRuntime {
  states: unknown[];
  refs: Array<{ current: unknown }>;
  callbacks: Array<{ deps?: unknown[]; fn: unknown }>;
  memos: Array<{ deps?: unknown[]; value: unknown }>;
  effectCleanups: Array<CleanupFn | undefined>;
  pendingEffects: Array<{ index: number; deps?: unknown[]; create: () => void | CleanupFn }>;
  prevDeps: Array<unknown[] | undefined>;
  cursorState: number;
  cursorRef: number;
  cursorCallback: number;
  cursorMemo: number;
  cursorEffect: number;
}

const runtime: HookRuntime = {
  states: [],
  refs: [],
  callbacks: [],
  memos: [],
  effectCleanups: [],
  pendingEffects: [],
  prevDeps: [],
  cursorState: 0,
  cursorRef: 0,
  cursorCallback: 0,
  cursorMemo: 0,
  cursorEffect: 0,
};

function depsChanged(prev?: unknown[], next?: unknown[]): boolean {
  if (prev === undefined || next === undefined) return true;
  if (prev.length !== next.length) return true;
  return next.some((d, i) => !Object.is(d, prev[i]));
}

function resetRuntime() {
  for (const fn of runtime.effectCleanups) fn?.();
  runtime.states = [];
  runtime.refs = [];
  runtime.callbacks = [];
  runtime.memos = [];
  runtime.effectCleanups = [];
  runtime.pendingEffects = [];
  runtime.prevDeps = [];
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
}

function flushEffects() {
  const pending = runtime.pendingEffects.splice(0);
  for (const eff of pending) {
    runtime.effectCleanups[eff.index]?.();
    const cleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof cleanup === 'function' ? cleanup : undefined;
  }
}

async function flushMicrotasks(ticks = 6) {
  for (let i = 0; i < ticks; i += 1) await Promise.resolve();
}

const jobsApiMocks = vi.hoisted(() => ({
  fetchUnifiedJobs: vi.fn(),
  subscribeUnifiedJobsEvents: vi.fn(),
}));

const appApiMocks = vi.hoisted(() => ({
  fetchSecurities: vi.fn(async () => ({ total: 0, items: [] })),
  resolveOnlineSecurities: vi.fn(async () => ({ items: [] })),
  registerOnlineSecurity: vi.fn(async () => ({})),
  parseTradeImport: vi.fn(),
  previewTradeImport: vi.fn(),
  commitTradeImport: vi.fn(),
  fetchPortfolioAccounts: vi.fn(),
  fetchPortfolioSummary: vi.fn(),
  fetchPortfolioTrades: vi.fn(),
  fetchNewsConfig: vi.fn(async () => ({ has_cloud_llm_ready: false, providers: [] })),
  fetchLlmConfig: vi.fn(async () => ({ enabled: false, has_api_key: false })),
  updatePortfolioCostMethod: vi.fn(),
  updatePortfolioRiskConfig: vi.fn(),
  upsertPortfolioPriceAlert: vi.fn(),
  deletePortfolioPriceAlert: vi.fn(),
  deletePortfolioTrade: vi.fn(),
  createPortfolioAccount: vi.fn(),
  exportPortfolioLedgerText: vi.fn(),
}));

const modalCaptureRef = vi.hoisted(() => ({
  lastOnBeforeEscape: undefined as (() => boolean | void) | undefined,
  lastOnClose: undefined as (() => void) | undefined,
}));

const toastSpy = vi.hoisted(() => vi.fn());

vi.mock('../../api/jobs', () => ({
  fetchUnifiedJobs: jobsApiMocks.fetchUnifiedJobs,
  subscribeUnifiedJobsEvents: jobsApiMocks.subscribeUnifiedJobsEvents,
}));

vi.mock('../../api', () => appApiMocks);

vi.mock('../../hooks/useToast', () => ({
  emitToast: toastSpy,
  useToast: () => ({ showToast: toastSpy }),
}));

vi.mock('../../hooks/useDisplay', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../hooks/useDisplay')>();
  return {
    ...actual,
    useElementSize: () => ({ ref: { current: null }, size: { width: 800, height: 400 } }),
    useModalBehavior: (
      open: boolean,
      onClose: () => void,
      options?: { onBeforeEscape?: () => boolean | void },
    ) => {
      if (open) {
        modalCaptureRef.lastOnClose = onClose;
        modalCaptureRef.lastOnBeforeEscape = options?.onBeforeEscape;
      }
      return actual.useModalBehavior(open, onClose, options);
    },
  };
});

vi.mock('../../i18n/I18nContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../i18n/I18nContext')>();
  const stableI18n = {
    locale: 'zh-CN' as const,
    setLocale: vi.fn(),
    t: (
      key: keyof typeof import('../../i18n/zhCN').zhCN,
      vars?: Record<string, string | number>,
    ) => actual.translate('zh-CN', key, vars),
  };
  return {
    ...actual,
    useI18n: () => stableI18n,
  };
});

vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useState: <T,>(initial: T | (() => T)) => {
      const idx = runtime.cursorState++;
      if (!(idx in runtime.states)) {
        runtime.states[idx] = typeof initial === 'function' ? (initial as () => T)() : initial;
      }
      const setter = (next: T | ((prev: T) => T)) => {
        const cur = runtime.states[idx] as T;
        runtime.states[idx] = typeof next === 'function' ? (next as (prev: T) => T)(cur) : next;
      };
      return [runtime.states[idx] as T, setter] as const;
    },
    useReducer: <S, A>(
      reducer: (state: S, action: A) => S,
      initialArg: S,
      init?: (arg: S) => S,
    ) => {
      const idx = runtime.cursorState++;
      if (!(idx in runtime.states)) {
        runtime.states[idx] = init ? init(initialArg) : initialArg;
      }
      const dispatch = (action: A) => {
        runtime.states[idx] = reducer(runtime.states[idx] as S, action);
      };
      return [runtime.states[idx] as S, dispatch] as const;
    },
    useRef: <T,>(initial: T) => {
      const idx = runtime.cursorRef++;
      if (!(idx in runtime.refs)) runtime.refs[idx] = { current: initial };
      return runtime.refs[idx] as { current: T };
    },
    useCallback: <T extends (...args: never[]) => unknown>(fn: T, deps?: unknown[]) => {
      const idx = runtime.cursorCallback++;
      const prev = runtime.callbacks[idx];
      if (!prev || depsChanged(prev.deps, deps)) runtime.callbacks[idx] = { deps, fn };
      return runtime.callbacks[idx].fn as T;
    },
    useMemo: <T,>(factory: () => T, deps?: unknown[]) => {
      const idx = runtime.cursorMemo++;
      const prev = runtime.memos[idx];
      if (!prev || depsChanged(prev.deps, deps)) runtime.memos[idx] = { deps, value: factory() };
      return runtime.memos[idx].value as T;
    },
    useEffect: (create: () => void | CleanupFn, deps?: unknown[]) => {
      const idx = runtime.cursorEffect++;
      if (!(idx in runtime.prevDeps) || depsChanged(runtime.prevDeps[idx], deps)) {
        runtime.prevDeps[idx] = deps;
        runtime.pendingEffects.push({ index: idx, deps, create });
      }
    },
  };
});

import { useUnifiedJobs } from '../useUnifiedJobs';
import { TopbarTaskMenu } from '../../components/TopbarControls';
import { CloseConfirmModal } from '../../components/CloseConfirmModal';
import { TopBar } from '../../components/TopBar';
import { TradeImportModal } from '../../components/TradeImportModal';
import { PortfolioPage } from '../../components/PortfolioPage';
import { useModalBehavior } from '../useDisplay';

interface AnyElement {
  type: unknown;
  props: Record<string, unknown>;
}

function findElements(
  node: unknown,
  predicate: (el: AnyElement) => boolean,
  acc: AnyElement[] = [],
): AnyElement[] {
  if (!node || typeof node !== 'object') return acc;
  if (Array.isArray(node)) {
    for (const item of node) findElements(item, predicate, acc);
    return acc;
  }
  const el = node as AnyElement;
  if (el.props && typeof el.props === 'object') {
    if (predicate(el)) acc.push(el);
    if (el.props.children) findElements(el.props.children, predicate, acc);
  }
  return acc;
}

function findByTestId(tree: unknown, testId: string): AnyElement {
  const found = findElements(tree, (el) => el.props['data-testid'] === testId);
  if (found.length === 0) throw new Error(`Missing data-testid="${testId}"`);
  return found[0];
}

function beginRender() {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
}

function renderUnifiedJobsHook(opts: Parameters<typeof useUnifiedJobs>[0]) {
  beginRender();
  const res = useUnifiedJobs(opts);
  flushEffects();
  return res;
}

function renderTopBarTree(overrides: Partial<React.ComponentProps<typeof TopBar>> = {}) {
  beginRender();
  const props: React.ComponentProps<typeof TopBar> = {
    indices: [],
    securities: [],
    selectedSymbol: '600519.SH',
    onSelectSymbol: vi.fn(),
    colorScheme: 'CN',
    onColorSchemeChange: vi.fn(),
    isRefreshing: false,
    onRefresh: vi.fn(),
    onOpenMonitor: vi.fn(),
    onOpenUpdate: vi.fn(),
    onSelectPage: vi.fn(),
    ...overrides,
  };
  const tree = (TopBar as unknown as (p: typeof props) => AnyElement)(props);
  flushEffects();
  return tree;
}

describe('v0.12.3: U09 unified jobs & close guard, U10 command palette, U11 navigation/draft/modal guards', () => {
  beforeEach(() => {
    resetRuntime();
    vi.clearAllMocks();
    modalCaptureRef.lastOnBeforeEscape = undefined;
    modalCaptureRef.lastOnClose = undefined;
    vi.stubGlobal('window', {
      localStorage: { getItem: vi.fn(() => null), setItem: vi.fn() },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
  });

  afterEach(() => {
    resetRuntime();
    vi.unstubAllGlobals();
  });

  it('U09: uses authoritative snapshot total 15 (12 acq + 2 train + 1 pred), marks fallback unconfirmed, and returns unknown on disconnect/failure', async () => {
    let onSnap!: (snap: Record<string, unknown>) => void;
    let onStatus!: (st: 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error') => void;
    jobsApiMocks.subscribeUnifiedJobsEvents.mockImplementation(
      (cb: typeof onSnap, _err: unknown, _lim: number, statusCb: typeof onStatus) => {
        onSnap = cb;
        onStatus = statusCb;
        return () => {};
      },
    );

    const onServerRestart = vi.fn();
    let hook = renderUnifiedJobsHook({
      activeTaskSnap: null,
      realRunningCount: 10, // capped list length must NOT override snapshot total
      onServerRestart,
    });

    // Fallback before snapshot arrives -> not authoritative
    expect(hook.activeCountAuthoritative).toBe(false);
    expect(hook.activeTaskCount).toBe(10);
    const fallbackHtml = renderToStaticMarkup(
      React.createElement(TopbarTaskMenu, {
        activeTasks: [],
        unifiedExtraActive: 0,
        totalActiveCount: hook.activeTaskCount,
        activeCountAuthoritative: hook.activeCountAuthoritative,
        taskMenuOpen: false,
        onToggleTaskMenu: () => {},
        onCloseTaskMenu: () => {},
        onOpenMonitor: () => {},
      }),
    );
    expect(fallbackHtml).toContain('data-count-authoritative="false"');
    expect(fallbackHtml).toContain('至少 10 个任务运行中');

    // Authoritative snapshot arrives: 12 acq + 2 train + 1 pred = 15
    onStatus('live');
    onSnap({
      acquisition: [],
      training: [],
      prediction: [],
      active_counts: { acquisition: 12, training: 2, prediction: 1 },
      active_count: 15,
      instance_id: 'inst-a',
      version: 1,
      ts: '2026-12-30T01:00:00Z',
    });
    hook = renderUnifiedJobsHook({
      activeTaskSnap: null,
      realRunningCount: 10,
      onServerRestart,
    });
    expect(hook.activeCountAuthoritative).toBe(true);
    expect(hook.activeTaskCount).toBe(15);

    const authHtml = renderToStaticMarkup(
      React.createElement(TopbarTaskMenu, {
        activeTask: {
          task_id: 'acq-1',
          status: 'RUNNING',
          total_symbols: 10,
          completed_symbols: 5,
          skipped_symbols: 0,
          failed_symbols: 0,
          progress_percent: 50,
          elapsed_seconds: 10,
          eta_seconds: 10,
          current_symbol: '600519.SH',
        },
        activeTasks: [],
        unifiedExtraActive: hook.unifiedExtraActive,
        totalActiveCount: hook.activeTaskCount,
        activeCountAuthoritative: hook.activeCountAuthoritative,
        taskMenuOpen: false,
        onToggleTaskMenu: () => {},
        onCloseTaskMenu: () => {},
        onOpenMonitor: () => {},
      }),
    );
    expect(authHtml).toContain('data-count-authoritative="true"');
    expect(authHtml).toContain('15 · 50%');

    // Cached 0 + disconnected stream + failed re-check => must return 'unknown', NEVER 'idle'
    onSnap({
      acquisition: [],
      training: [],
      prediction: [],
      active_counts: { acquisition: 0, training: 0, prediction: 0 },
      active_count: 0,
      instance_id: 'inst-a',
      version: 2,
      ts: '2026-12-30T01:01:00Z',
    });
    onStatus('reconnecting');
    jobsApiMocks.fetchUnifiedJobs.mockRejectedValueOnce(new Error('offline'));
    hook = renderUnifiedJobsHook({
      activeTaskSnap: null,
      realRunningCount: 0,
      onServerRestart,
    });
    expect(await hook.confirmActiveBeforeClose()).toBe('unknown');

    // CloseConfirmModal unknown state renders retry/cancel/explicit exit
    const modalHtml = renderToStaticMarkup(
      React.createElement(CloseConfirmModal, {
        isOpen: true,
        hasUnsavedChanges: false,
        activeTaskCount: 0,
        closeStatus: 'unknown',
        lastJobsConfirmedAt: '2026-12-30T01:01:00Z',
        trayAvailable: true,
        onCancel: () => {},
        onRetryCheck: () => {},
        onMinimizeToTray: () => {},
        onForceExit: () => {},
      }),
    );
    expect(modalHtml).toContain('data-close-status="unknown"');
    expect(modalHtml).toContain('暂时无法确认后台任务');
    expect(modalHtml).toContain('data-testid="close-guard-retry-btn"');
    expect(modalHtml).toContain('data-testid="close-guard-cancel-btn"');
    expect(modalHtml).toContain('data-testid="close-guard-exit-btn"');

    // Instance restart resets stale snapshot and ignores late fetch from inst-a
    const staleInstARefresh = createDeferred<Record<string, unknown>>();
    jobsApiMocks.fetchUnifiedJobs.mockImplementationOnce(() => staleInstARefresh.promise);
    onSnap({
      acquisition: [],
      training: [],
      prediction: [],
      active_counts: { acquisition: 3, training: 0, prediction: 0 },
      active_count: 3,
      instance_id: 'inst-b',
      version: 1,
      ts: '2026-12-30T01:05:00Z',
    });
    expect(onServerRestart).toHaveBeenCalledTimes(1);
    staleInstARefresh.resolve({
      acquisition: [],
      training: [],
      prediction: [],
      active_counts: { acquisition: 99, training: 0, prediction: 0 },
      active_count: 99,
      instance_id: 'inst-a',
      version: 50,
      ts: '2026-12-30T00:59:00Z',
    });
    await flushMicrotasks();
    hook = renderUnifiedJobsHook({
      activeTaskSnap: null,
      realRunningCount: 0,
      onServerRestart,
    });
    expect(hook.activeTaskCount).toBe(0);
    expect(hook.activeCountAuthoritative).toBe(false);
  });

  it('U10: unified command list executes go-settings on Enter without online search, ignores IME, and skips disabled options', () => {
    const opts = buildCommandPaletteOptions({
      term: '系统设置',
      directSymbol: null,
      commands: [
        { id: 'go-market', label: '行情工作区', keys: 'market', run: vi.fn() },
        { id: 'go-settings', label: '系统设置', keys: 'settings', run: vi.fn() },
      ],
      results: [],
      recentEntries: [],
      watchlistEntries: [],
      onlineLoading: true,
      onlineResults: null,
      onlineBusySymbol: null,
      onlineTriggerLabel: '联网搜索…',
    });
    expect(opts[0].key).toBe('command:go-settings');
    expect(opts[1].key).toBe('online:系统设置');
    expect(opts[1].disabled).toBe(true);
    expect(findNextEnabledOptionIndex(opts, 0, 1)).toBe(0); // skips disabled online option
    expect(resolveValidActiveOptionIndex(opts, 1)).toBe(0);
    expect(isImeComposingEvent({ nativeEvent: { isComposing: true } })).toBe(true);
    expect(isImeComposingEvent({ keyCode: 229 })).toBe(true);
    expect(getCommandPaletteOptionDomId('command:go-settings')).toBe('topbar-opt-command_go-settings');

    // Interactive TopBar test: typing 系统设置 + Enter navigates once, 0 online searches
    const onSelectPage = vi.fn(() => true);
    let tree = renderTopBarTree({ onSelectPage });
    const input = findElements(tree, (el) => el.type === 'input' && el.props.className === 'search__input')[0];
    expect(input.props.role).toBe('combobox');
    (input.props.onChange as (ev: { target: { value: string } }) => void)({ target: { value: '系统设置' } });
    tree = renderTopBarTree({ onSelectPage });

    const input2 = findElements(tree, (el) => el.type === 'input' && el.props.className === 'search__input')[0];
    expect(input2.props['aria-controls']).toBe(COMMAND_PALETTE_LISTBOX_ID);
    expect(input2.props['aria-activedescendant']).toBe('topbar-opt-command_go-settings');

    // IME composing Enter must do nothing
    const imePrevent = vi.fn();
    (input2.props.onKeyDown as (ev: unknown) => void)({
      key: 'Enter',
      nativeEvent: { isComposing: true },
      preventDefault: imePrevent,
      stopPropagation: vi.fn(),
    });
    expect(onSelectPage).not.toHaveBeenCalled();
    expect(imePrevent).not.toHaveBeenCalled();

    // Real Enter executes go-settings once and never triggers online search
    const enterPrevent = vi.fn();
    (input2.props.onKeyDown as (ev: unknown) => void)({
      key: 'Enter',
      nativeEvent: { isComposing: false },
      preventDefault: enterPrevent,
      stopPropagation: vi.fn(),
    });
    expect(enterPrevent).toHaveBeenCalledTimes(1);
    expect(onSelectPage).toHaveBeenCalledTimes(1);
    expect(onSelectPage).toHaveBeenCalledWith('settings');
    expect(appApiMocks.resolveOnlineSecurities).not.toHaveBeenCalled();
  });

  it('U10: cancelled command returning false keeps search term and open state intact', () => {
    const onSelectPage = vi.fn(() => false);
    let tree = renderTopBarTree({ onSelectPage });
    const input = findElements(tree, (el) => el.type === 'input' && el.props.className === 'search__input')[0];
    (input.props.onChange as (ev: { target: { value: string } }) => void)({ target: { value: '系统设置' } });
    tree = renderTopBarTree({ onSelectPage });
    const input2 = findElements(tree, (el) => el.type === 'input' && el.props.className === 'search__input')[0];
    (input2.props.onKeyDown as (ev: unknown) => void)({
      key: 'Enter',
      nativeEvent: { isComposing: false },
      preventDefault: vi.fn(),
      stopPropagation: vi.fn(),
    });
    tree = renderTopBarTree({ onSelectPage });
    expect(onSelectPage).toHaveBeenCalledWith('settings');
    const inputAfter = findElements(tree, (el) => el.type === 'input' && el.props.className === 'search__input')[0];
    expect(inputAfter.props.value).toBe('系统设置');
    expect(inputAfter.props['aria-expanded']).toBe(true);
  });

  it('U11 + U02: TradeImportModal blocks Escape, backdrop, X, and bottom cancel during unknown_result until acknowledged', async () => {
    const onClose = vi.fn();
    const props = {
      isOpen: true,
      accountId: 'acc-b',
      accountLabel: 'US Account (USD)',
      onClose,
      onImported: vi.fn(),
    };
    appApiMocks.parseTradeImport.mockResolvedValueOnce({
      headers: ['symbol'],
      suggested_mapping: { symbol: 'symbol' },
      total_rows: 1,
      rows: [{ symbol: 'AAPL.US' }],
    });
    appApiMocks.previewTradeImport.mockResolvedValueOnce({
      account_id: 'acc-b',
      preview_revision: 'rev-1',
      total_rows: 1,
      committed: false,
      imported_count: 0,
      valid_count: 1,
      duplicate_count: 0,
      error_count: 0,
      replay_ok: true,
      replay_error: null,
      projected_cash: '10000',
      projected_positions: 1,
      rows: [{ row_index: 1, status: 'valid', trade: { symbol: 'AAPL.US' } }],
    });
    appApiMocks.commitTradeImport.mockRejectedValueOnce({ status: 503, message: 'timeout' });

    let tree = (TradeImportModal as unknown as (p: typeof props) => AnyElement)(props);
    flushEffects();
    (findByTestId(tree, 'trade-import-textarea').props.onChange as (e: unknown) => void)({
      target: { value: 'symbol\nAAPL.US' },
    });
    beginRender();
    tree = (TradeImportModal as unknown as (p: typeof props) => AnyElement)(props);
    flushEffects();
    await (findByTestId(tree, 'trade-import-parse-btn').props.onClick as () => Promise<void>)();
    beginRender();
    tree = (TradeImportModal as unknown as (p: typeof props) => AnyElement)(props);
    flushEffects();
    await (findByTestId(tree, 'trade-import-preview-btn').props.onClick as () => Promise<void>)();
    beginRender();
    tree = (TradeImportModal as unknown as (p: typeof props) => AnyElement)(props);
    flushEffects();
    await (findByTestId(tree, 'trade-import-commit-btn').props.onClick as () => Promise<void>)();
    beginRender();
    tree = (TradeImportModal as unknown as (p: typeof props) => AnyElement)(props);
    flushEffects();

    expect(tree.props['data-import-phase']).toBe('unknown_result');
    expect(findByTestId(tree, 'trade-import-close-btn').props.disabled).toBe(true);
    expect(findByTestId(tree, 'trade-import-cancel-btn').props.disabled).toBe(true);
    expect(modalCaptureRef.lastOnBeforeEscape?.()).toBe(true);

    // Clicking backdrop during unknown_result must NOT close modal
    (tree.props.onClick as (e: unknown) => void)({ target: tree, currentTarget: tree });
    expect(onClose).not.toHaveBeenCalled();

    // After acknowledging unknown result, closing is allowed again
    (findByTestId(tree, 'trade-import-ack-unknown-btn').props.onClick as () => void)();
    beginRender();
    tree = (TradeImportModal as unknown as (p: typeof props) => AnyElement)(props);
    flushEffects();
    expect(findByTestId(tree, 'trade-import-close-btn').props.disabled).toBe(false);
    expect(modalCaptureRef.lastOnBeforeEscape?.()).toBe(false);
    (findByTestId(tree, 'trade-import-cancel-btn').props.onClick as () => void)();
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('U11: PortfolioPage risk draft preserves edits on save error, detects server conflict, and supports discard/retry', async () => {
    const fx = createTwoAccountFixture();
    appApiMocks.fetchPortfolioAccounts.mockResolvedValue([fx.accountA]);
    appApiMocks.fetchPortfolioSummary
      .mockResolvedValueOnce({ ...fx.summaryA, risk_config: { max_single_weight_pct: '30.00', max_sector_weight_pct: '50.00' } })
      .mockResolvedValueOnce({ ...fx.summaryA, risk_config: { max_single_weight_pct: '40.00', max_sector_weight_pct: '60.00' } })
      .mockResolvedValueOnce({ ...fx.summaryA, risk_config: { max_single_weight_pct: '25.00', max_sector_weight_pct: '60.00' } });
    appApiMocks.fetchPortfolioTrades.mockResolvedValue(fx.tradesA);
    appApiMocks.updatePortfolioRiskConfig
      .mockRejectedValueOnce(new Error('save failed'))
      .mockResolvedValueOnce({ ok: true });

    const pageProps = { colorScheme: 'CN' as const, securities: [], onSelectMarketSymbol: vi.fn() };
    beginRender();
    let tree = (PortfolioPage as unknown as (p: typeof pageProps) => AnyElement)(pageProps);
    flushEffects();
    await flushMicrotasks();
    beginRender();
    tree = (PortfolioPage as unknown as (p: typeof pageProps) => AnyElement)(pageProps);
    flushEffects();

    // User edits single weight limit to 25.00
    (findByTestId(tree, 'risk-single-limit-input').props.onChange as (e: unknown) => void)({ target: { value: '25.00' } });
    beginRender();
    tree = (PortfolioPage as unknown as (p: typeof pageProps) => AnyElement)(pageProps);
    flushEffects();
    expect(findElements(tree, (el) => el.props['data-testid'] === 'risk-discard-limits-btn')).toHaveLength(1);

    // Save fails -> draft preserved & retry button visible
    const form = findElements(tree, (el) => el.type === 'form' && findElements(el, (c) => c.props['data-testid'] === 'risk-save-limits-btn').length > 0)[0];
    await (form.props.onSubmit as (e: { preventDefault: () => void }) => Promise<void>)({ preventDefault: () => {} });
    beginRender();
    tree = (PortfolioPage as unknown as (p: typeof pageProps) => AnyElement)(pageProps);
    flushEffects();
    expect(findByTestId(tree, 'risk-single-limit-input').props.value).toBe('25.00');
    expect(findElements(tree, (el) => el.props['data-testid'] === 'risk-retry-save-btn')).toHaveLength(1);

    // Trigger same-scope reload (via TradeEntryModal onSaved) bringing server conflict (40/60) -> draft stays 25.00 and conflict banner appears
    const tradeModal = findElements(tree, (el) => typeof el.props.onSaved === 'function')[0];
    (tradeModal.props.onSaved as (accId?: string) => void)(fx.accountA.account_id);
    await flushMicrotasks();
    beginRender();
    tree = (PortfolioPage as unknown as (p: typeof pageProps) => AnyElement)(pageProps);
    flushEffects();
    expect(findByTestId(tree, 'risk-single-limit-input').props.value).toBe('25.00');
    expect(findElements(tree, (el) => el.props['data-testid'] === 'risk-conflict-banner')).toHaveLength(1);

    // Retry save succeeds -> clears error and conflict
    await (findByTestId(tree, 'risk-retry-save-btn').props.onClick as () => Promise<void>)();
    await flushMicrotasks();
    beginRender();
    tree = (PortfolioPage as unknown as (p: typeof pageProps) => AnyElement)(pageProps);
    flushEffects();
    expect(findElements(tree, (el) => el.props['data-testid'] === 'risk-save-error')).toHaveLength(0);
    expect(findElements(tree, (el) => el.props['data-testid'] === 'risk-conflict-banner')).toHaveLength(0);
  });

  it('U11: nested useModalBehavior stack closes only the topmost layer on Escape', () => {
    const listeners = new Map<string, Set<EventListener>>();
    vi.stubGlobal('HTMLElement', class {});
    vi.stubGlobal('window', {
      addEventListener: (ev: string, fn: EventListener) => {
        if (!listeners.has(ev)) listeners.set(ev, new Set());
        listeners.get(ev)!.add(fn);
      },
      removeEventListener: (ev: string, fn: EventListener) => {
        listeners.get(ev)?.delete(fn);
      },
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
    vi.stubGlobal('document', {
      body: { style: { overflow: '' } },
      activeElement: null,
      getElementById: () => null,
    });

    const closeBottom = vi.fn();
    const closeTop = vi.fn();
    beginRender();
    useModalBehavior(true, closeBottom);
    useModalBehavior(true, closeTop);
    flushEffects();

    const dispatchEsc = () => {
      const ev = { key: 'Escape', stopPropagation: vi.fn() } as unknown as KeyboardEvent;
      for (const fn of Array.from(listeners.get('keydown') ?? [])) fn(ev);
    };

    dispatchEsc();
    expect(closeTop).toHaveBeenCalledTimes(1);
    expect(closeBottom).not.toHaveBeenCalled();

    // Unmount top layer cleanup
    runtime.effectCleanups[1]?.();
    dispatchEsc();
    expect(closeBottom).toHaveBeenCalledTimes(1);
  });

  it('U11: App.tsx guards logs unread clear, symbol selection, and news focus behind navigateToPage()', async () => {
    const fsMod = await import(/* @vite-ignore */ 'node:' + 'fs') as { readFileSync: (p: string, e: string) => string };
    const pathMod = await import(/* @vite-ignore */ 'node:' + 'path') as { resolve: (...a: string[]) => string };
    const urlMod = await import(/* @vite-ignore */ 'node:' + 'url') as { fileURLToPath: (u: string) => string };
    const appPath = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '../../../App.tsx');
    const appSrc = fsMod.readFileSync(appPath, 'utf-8');

    expect(appSrc.split(/\r?\n/).length).toBeLessThanOrEqual(380);
    expect(appSrc).toContain('if (!navigateToPage(\'logs\')) return;');
    expect(appSrc).toContain('if (!navigateToPage(\'market\')) return false; market.setSelectedSymbol(sym); return true;');
    expect(appSrc).toContain('if (navigateToPage(\'news\')) setFocusedNewsId(newsId);');
    expect(appSrc).toContain('if (status === \'idle\' && !settingsDirty) desktop.handleCloseWindow(false);');
  });
});
