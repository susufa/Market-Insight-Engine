import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createDeferred, createTwoAccountFixture } from '../../test-utils/asyncFixture';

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

function resetHookRuntime() {
  for (const cleanup of runtime.effectCleanups) {
    if (cleanup) cleanup();
  }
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

const apiMocks = vi.hoisted(() => ({
  parseTradeImport: vi.fn(),
  previewTradeImport: vi.fn(),
  commitTradeImport: vi.fn(),
  fetchPortfolioAccounts: vi.fn(),
  fetchPortfolioSummary: vi.fn(),
  fetchPortfolioTrades: vi.fn(),
  fetchNewsConfig: vi.fn(),
  fetchLlmConfig: vi.fn(),
  updatePortfolioCostMethod: vi.fn(),
  updatePortfolioRiskConfig: vi.fn(),
  upsertPortfolioPriceAlert: vi.fn(),
  deletePortfolioPriceAlert: vi.fn(),
  deletePortfolioTrade: vi.fn(),
  createPortfolioAccount: vi.fn(),
  exportPortfolioLedgerText: vi.fn(),
}));

const toastSpy = vi.hoisted(() => vi.fn());

vi.mock('../../api', () => apiMocks);
vi.mock('../../hooks/useToast', () => ({
  emitToast: toastSpy,
  useToast: () => ({ showToast: toastSpy }),
}));
vi.mock('../../hooks/useDisplay', () => ({
  useModalBehavior: vi.fn(),
  useElementSize: () => ({ ref: { current: null }, size: { width: 800, height: 400 } }),
}));
vi.mock('../../i18n/I18nContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../i18n/I18nContext')>();
  const stableSetLocale = vi.fn();
  const stableT = (
    key: keyof typeof import('../../i18n/zhCN').zhCN,
    vars?: Record<string, string | number>,
  ) => actual.translate('zh-CN', key, vars);
  const stableI18n = {
    locale: 'zh-CN' as const,
    setLocale: stableSetLocale,
    t: stableT,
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
      if (!(idx in runtime.refs)) {
        runtime.refs[idx] = { current: initial };
      }
      return runtime.refs[idx] as { current: T };
    },
    useCallback: <T extends (...args: never[]) => unknown>(fn: T, deps?: unknown[]) => {
      const idx = runtime.cursorCallback++;
      const prev = runtime.callbacks[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        runtime.callbacks[idx] = { deps, fn };
      }
      return runtime.callbacks[idx].fn as T;
    },
    useMemo: <T,>(factory: () => T, deps?: unknown[]) => {
      const idx = runtime.cursorMemo++;
      const prev = runtime.memos[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        runtime.memos[idx] = { deps, value: factory() };
      }
      return runtime.memos[idx].value as T;
    },
    useEffect: (create: () => void | CleanupFn, deps?: unknown[]) => {
      const idx = runtime.cursorEffect++;
      const prev = runtime.prevDeps[idx];
      if (depsChanged(prev, deps)) {
        runtime.prevDeps[idx] = deps;
        runtime.pendingEffects.push({ index: idx, deps, create });
      }
    },
  };
});

import { TradeImportModal } from '../../components/TradeImportModal';
import { PortfolioPage } from '../../components/PortfolioPage';

function flushEffects() {
  const pending = runtime.pendingEffects.splice(0, runtime.pendingEffects.length);
  for (const eff of pending) {
    runtime.effectCleanups[eff.index]?.();
    const cleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof cleanup === 'function' ? cleanup : undefined;
  }
}

async function flushMicrotasks(ticks = 6) {
  for (let i = 0; i < ticks; i += 1) {
    await Promise.resolve();
  }
}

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
  if (found.length === 0) {
    throw new Error(`Could not find element with data-testid="${testId}"`);
  }
  return found[0];
}

function renderTradeImport(props: Parameters<typeof TradeImportModal>[0]): AnyElement {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  const tree = (TradeImportModal as unknown as (p: typeof props) => AnyElement)(props);
  flushEffects();
  return tree;
}

function renderPortfolioPage(props: Parameters<typeof PortfolioPage>[0]): AnyElement {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  const tree = (PortfolioPage as unknown as (p: typeof props) => AnyElement)(props);
  flushEffects();
  return tree;
}

describe('v0.12.1 interactive flows: TradeImportModal (U02) & PortfolioPage (U01/U03)', () => {
  beforeEach(() => {
    resetHookRuntime();
    vi.clearAllMocks();
    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
    apiMocks.fetchNewsConfig.mockResolvedValue({ has_cloud_llm_ready: false, providers: [] });
    apiMocks.fetchLlmConfig.mockResolvedValue({ enabled: false, has_api_key: false });
  });

  afterEach(() => {
    resetHookRuntime();
    vi.unstubAllGlobals();
  });

  it('U02: A parsed -> edit to B invalidates A (0 preview calls); B parsed -> preview -> commit immutable B once; 503 locks retry', async () => {
    const onImported = vi.fn();
    const onClose = vi.fn();
    const props = {
      isOpen: true,
      accountId: 'acc-b',
      accountLabel: 'US Account (USD)',
      onClose,
      onImported,
    };

    const rowsA = [{ trade_date: '2026-12-01', symbol: 'AAA.US', trade_type: 'BUY', price: '10', quantity: '10' }];
    const rowsB = [{ trade_date: '2026-12-02', symbol: 'BBB.US', trade_type: 'BUY', price: '20', quantity: '5' }];

    apiMocks.parseTradeImport
      .mockResolvedValueOnce({
        headers: ['trade_date', 'symbol', 'trade_type', 'price', 'quantity'],
        suggested_mapping: { trade_date: 'trade_date', symbol: 'symbol', trade_type: 'trade_type', price: 'price', quantity: 'quantity' },
        total_rows: 1,
        rows: rowsA,
      })
      .mockResolvedValueOnce({
        headers: ['trade_date', 'symbol', 'trade_type', 'price', 'quantity'],
        suggested_mapping: { trade_date: 'trade_date', symbol: 'symbol', trade_type: 'trade_type', price: 'price', quantity: 'quantity' },
        total_rows: 1,
        rows: rowsB,
      });

    apiMocks.previewTradeImport.mockResolvedValue({
      account_id: 'acc-b',
      preview_revision: 'prev-b-001',
      total_rows: 1,
      committed: false,
      imported_count: 0,
      valid_count: 1,
      duplicate_count: 0,
      error_count: 0,
      replay_ok: true,
      replay_error: null,
      projected_cash: '49900.00',
      projected_positions: 1,
      rows: [{ row_index: 1, status: 'valid', trade: { symbol: 'BBB.US', trade_type: 'BUY', quantity: '5', price: '20' } }],
    });

    const commitDeferred = createDeferred<Record<string, unknown>>();
    apiMocks.commitTradeImport.mockImplementationOnce(() => commitDeferred.promise);

    // 1. Initial render -> paste A -> parse A.
    let tree = renderTradeImport(props);
    (findByTestId(tree, 'trade-import-textarea').props.onChange as (e: unknown) => void)({
      target: { value: 'trade_date,symbol\n2026-12-01,AAA.US' },
    });
    tree = renderTradeImport(props);
    await (findByTestId(tree, 'trade-import-parse-btn').props.onClick as () => Promise<void>)();
    tree = renderTradeImport(props);
    expect(tree.props['data-import-phase']).toBe('parsed');

    // 2. Edit text to B WITHOUT re-parsing -> preview button must not even exist / 0 preview requests.
    (findByTestId(tree, 'trade-import-textarea').props.onChange as (e: unknown) => void)({
      target: { value: 'trade_date,symbol\n2026-12-02,BBB.US' },
    });
    tree = renderTradeImport(props);
    expect(tree.props['data-import-phase']).toBe('input_dirty');
    expect(findElements(tree, (el) => el.props['data-testid'] === 'trade-import-dirty-notice')).toHaveLength(1);
    expect(findElements(tree, (el) => el.props['data-testid'] === 'trade-import-preview-btn')).toHaveLength(0);
    expect(apiMocks.previewTradeImport).toHaveBeenCalledTimes(0);

    // 3. Parse B -> preview B -> verify preview request contains ONLY B rows.
    await (findByTestId(tree, 'trade-import-parse-btn').props.onClick as () => Promise<void>)();
    tree = renderTradeImport(props);
    await (findByTestId(tree, 'trade-import-preview-btn').props.onClick as () => Promise<void>)();
    tree = renderTradeImport(props);
    expect(apiMocks.previewTradeImport).toHaveBeenCalledTimes(1);
    expect(apiMocks.previewTradeImport.mock.calls[0][0].rows).toEqual(rowsB);
    expect(tree.props['data-import-phase']).toBe('ready');

    // 4. Rapid double-click commit -> sends ONLY 1 commit request with B rows & allow_partial: false.
    const commitBtn = findByTestId(tree, 'trade-import-commit-btn');
    const click1 = (commitBtn.props.onClick as () => Promise<void>)();
    const click2 = (commitBtn.props.onClick as () => Promise<void>)();
    expect(apiMocks.commitTradeImport).toHaveBeenCalledTimes(1);
    const commitBody = apiMocks.commitTradeImport.mock.calls[0][0];
    expect(commitBody.account_id).toBe('acc-b');
    expect(commitBody.rows).toEqual(rowsB);
    expect(commitBody.expected_preview_revision).toBe('prev-b-001');
    expect(commitBody.allow_partial).toBe(false);

    // 5. Simulate ambiguous 503 receipt failure -> enters unknown_result lock with ack button.
    commitDeferred.reject({ status: 503, message: 'Gateway Timeout' });
    await Promise.all([click1, click2]);
    tree = renderTradeImport(props);
    expect(tree.props['data-import-phase']).toBe('unknown_result');
    expect(findElements(tree, (el) => el.props['data-testid'] === 'trade-import-ack-unknown-btn')).toHaveLength(1);
    expect(onImported).not.toHaveBeenCalled();

    // 6. Verify subsequent clean commit produces receipt and calls onImported with account ID.
    (findByTestId(tree, 'trade-import-ack-unknown-btn').props.onClick as () => void)();
    tree = renderTradeImport(props);
    await (findByTestId(tree, 'trade-import-preview-btn').props.onClick as () => Promise<void>)();
    tree = renderTradeImport(props);
    apiMocks.commitTradeImport.mockResolvedValueOnce({
      account_id: 'acc-b',
      preview_revision: 'prev-b-001',
      total_rows: 1,
      committed: true,
      imported_count: 1,
      valid_count: 1,
      duplicate_count: 0,
      error_count: 0,
      replay_ok: true,
      replay_error: null,
      projected_cash: '49900.00',
      projected_positions: 1,
      rows: [],
    });
    await (findByTestId(tree, 'trade-import-commit-btn').props.onClick as () => Promise<void>)();
    tree = renderTradeImport(props);
    expect(tree.props['data-import-phase']).toBe('done');
    expect(findElements(tree, (el) => el.props['data-testid'] === 'trade-import-receipt')).toHaveLength(1);
    expect(onImported).toHaveBeenCalledTimes(1);
    expect(onImported.mock.calls[0][0]).toBe('acc-b');
  });

  it('U02: stale in-flight preview response is discarded after user edits input', async () => {
    const props = {
      isOpen: true,
      accountId: 'acc-b',
      accountLabel: 'US Account (USD)',
      onClose: vi.fn(),
      onImported: vi.fn(),
    };
    apiMocks.parseTradeImport.mockResolvedValueOnce({
      headers: ['symbol'],
      suggested_mapping: { symbol: 'symbol' },
      total_rows: 1,
      rows: [{ symbol: 'AAA.US' }],
    });
    const stalePreview = createDeferred<Record<string, unknown>>();
    apiMocks.previewTradeImport.mockImplementationOnce(() => stalePreview.promise);

    let tree = renderTradeImport(props);
    (findByTestId(tree, 'trade-import-textarea').props.onChange as (e: unknown) => void)({
      target: { value: 'symbol\nAAA.US' },
    });
    tree = renderTradeImport(props);
    await (findByTestId(tree, 'trade-import-parse-btn').props.onClick as () => Promise<void>)();
    tree = renderTradeImport(props);
    const previewPromise = (findByTestId(tree, 'trade-import-preview-btn').props.onClick as () => Promise<void>)();
    tree = renderTradeImport(props);
    expect(tree.props['data-import-phase']).toBe('previewing');

    // User edits input while preview is still in flight.
    (findByTestId(tree, 'trade-import-textarea').props.onChange as (e: unknown) => void)({
      target: { value: 'symbol\nBBB.US' },
    });
    tree = renderTradeImport(props);
    expect(tree.props['data-import-phase']).toBe('input_dirty');

    // Stale preview finishes late — must NOT re-enable commit or switch phase to ready.
    stalePreview.resolve({
      account_id: 'acc-b',
      preview_revision: 'stale-rev',
      total_rows: 1,
      committed: false,
      imported_count: 0,
      valid_count: 1,
      duplicate_count: 0,
      error_count: 0,
      replay_ok: true,
      replay_error: null,
      projected_cash: '1000',
      projected_positions: 1,
      rows: [{ row_index: 1, status: 'valid', trade: { symbol: 'AAA.US' } }],
    });
    await previewPromise;
    tree = renderTradeImport(props);
    expect(tree.props['data-import-phase']).toBe('input_dirty');
    expect(findElements(tree, (el) => el.props['data-testid'] === 'trade-import-commit-btn')).toHaveLength(0);
  });

  it('U01 & U03: aggregate mode disables cost/import/rebalance mutators; A slow B fast never overwrites B', async () => {
    const fx = createTwoAccountFixture();
    const pageProps = {
      colorScheme: 'INTL' as const,
      securities: [],
      onSelectMarketSymbol: vi.fn(),
    };

    const sumAllD = createDeferred<typeof fx.summaryA>();
    const trAllD = createDeferred<typeof fx.tradesA>();
    const sumAD = createDeferred<typeof fx.summaryA>();
    const trAD = createDeferred<typeof fx.tradesA>();
    const sumBD = createDeferred<typeof fx.summaryB>();
    const trBD = createDeferred<typeof fx.tradesB>();

    apiMocks.fetchPortfolioAccounts.mockResolvedValue([fx.accountA, fx.accountB]);
    apiMocks.fetchPortfolioSummary
      .mockImplementationOnce(() => sumAllD.promise)
      .mockImplementationOnce(() => sumAD.promise)
      .mockImplementationOnce(() => sumBD.promise);
    apiMocks.fetchPortfolioTrades
      .mockImplementationOnce(() => trAllD.promise)
      .mockImplementationOnce(() => trAD.promise)
      .mockImplementationOnce(() => trBD.promise);

    // 1. Initial aggregate load -> no cost-method toggle, import & rebalance disabled, scope banner shown.
    let tree = renderPortfolioPage(pageProps);
    await flushMicrotasks();
    sumAllD.resolve(fx.summaryA);
    trAllD.resolve(fx.tradesA);
    await flushMicrotasks();
    tree = renderPortfolioPage(pageProps);

    expect(findElements(tree, (el) => el.props['data-testid'] === 'portfolio-scope-banner')).toHaveLength(1);
    expect(findElements(tree, (el) => el.props['data-testid'] === 'portfolio-cost-method-toggle')).toHaveLength(0);
    expect(findByTestId(tree, 'portfolio-import-csv-btn').props.disabled).toBe(true);
    expect(findByTestId(tree, 'portfolio-rebalance-btn').props.disabled).toBe(true);
    expect(apiMocks.updatePortfolioCostMethod).not.toHaveBeenCalled();

    // 2. Select A (slow), then immediately select B (fast).
    (findByTestId(tree, 'portfolio-account-select').props.onChange as (e: unknown) => void)({
      target: { value: 'acc-a' },
    });
    tree = renderPortfolioPage(pageProps);
    await flushMicrotasks();

    (findByTestId(tree, 'portfolio-account-select').props.onChange as (e: unknown) => void)({
      target: { value: 'acc-b' },
    });
    tree = renderPortfolioPage(pageProps);
    await flushMicrotasks();

    // Resolve B first, then reject A last (must be completely ignored!).
    sumBD.resolve(fx.summaryB);
    trBD.resolve(fx.tradesB);
    await flushMicrotasks();
    tree = renderPortfolioPage(pageProps);

    sumAD.reject(new Error('late A failure'));
    trAD.resolve(fx.tradesA);
    await flushMicrotasks();
    tree = renderPortfolioPage(pageProps);

    // Page must remain showing B cleanly with NO error banner from A!
    expect(findElements(tree, (el) => el.props['data-testid'] === 'portfolio-page-error')).toHaveLength(0);
    expect(findByTestId(tree, 'portfolio-account-select').props.value).toBe('acc-b');
    expect(findByTestId(tree, 'portfolio-import-csv-btn').props.disabled).toBe(false);
    expect(findByTestId(tree, 'portfolio-rebalance-btn').props.disabled).toBe(false);
    expect(findElements(tree, (el) => el.props['data-testid'] === 'portfolio-cost-method-toggle')).toHaveLength(1);
    expect(findElements(tree, (el) => el.props['data-testid'] === 'portfolio-holding-row-AAPL.US')).toHaveLength(1);
    expect(findElements(tree, (el) => el.props['data-testid'] === 'portfolio-holding-row-600519.SH')).toHaveLength(0);
  });
});
