import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createDeferred } from '../../test-utils/asyncFixture';
import type { EventStudyResponse } from '../../types';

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
  fetchNewsEventStudy: vi.fn(),
  fetchNewsEventStudySamples: vi.fn(),
}));

const chunkMocks = vi.hoisted(() => ({
  loadEn: null as null | (() => Promise<{ enUS: Record<string, string> }>),
  loadTw: null as null | (() => Promise<{ zhTW: Record<string, string> }>),
}));

vi.mock('../../api', () => apiMocks);
vi.mock('../../hooks/useDisplay', () => ({
  useModalBehavior: vi.fn(),
}));
vi.mock('../../i18n/enUS', async (importOriginal) => {
  if (chunkMocks.loadEn) return await chunkMocks.loadEn();
  return await importOriginal<typeof import('../../i18n/enUS')>();
});
vi.mock('../../i18n/zhTW', async (importOriginal) => {
  if (chunkMocks.loadTw) return await chunkMocks.loadTw();
  return await importOriginal<typeof import('../../i18n/zhTW')>();
});

vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useContext: (ctx: { _currentValue?: unknown }) => ctx._currentValue,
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

import { NewsEventStudyView } from '../../components/NewsEventStudyView';
import { DICTIONARIES } from '../../i18n/I18nContext';
import { zhCN } from '../../i18n/zhCN';

function flushEffects() {
  const pending = runtime.pendingEffects.splice(0, runtime.pendingEffects.length);
  for (const eff of pending) {
    runtime.effectCleanups[eff.index]?.();
    const cleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof cleanup === 'function' ? cleanup : undefined;
  }
}

async function flushMicrotasks(ticks = 8) {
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
  if (found.length === 0) throw new Error(`Missing data-testid="${testId}"`);
  return found[0];
}

function maybeFindByTestId(tree: unknown, testId: string): AnyElement | undefined {
  return findElements(tree, (el) => el.props['data-testid'] === testId)[0];
}

function makeStudy(overrides: Partial<EventStudyResponse> = {}): EventStudyResponse {
  return {
    benchmark: '000300.SH',
    matrix_mode: 'sector_mcap',
    matrix_window: 't_plus_1',
    total_candidate_events: 20,
    valid_sample_count: 15,
    excluded_suspended_count: 2,
    insufficient_bars_count: 3,
    overview_windows: [
      {
        window: 't_plus_1',
        sample_count: 15,
        mean_car_pct: 1.5,
        median_car_pct: 1.2,
        mean_raw_return_pct: 1.8,
        win_rate_pct: 60,
        t_stat: 2.3,
        sig_level: 'p<0.05',
      },
    ],
    by_event_type: [],
    by_sentiment: [],
    by_sector: [],
    by_mcap_bucket: [],
    heatmap_rows: ['Consumer'],
    heatmap_cols: ['Large'],
    heatmap_cells: [
      {
        row_key: 'Consumer',
        col_key: 'Large',
        sample_count: 15,
        mean_car_pct: 1.5,
        win_rate_pct: 60,
        t_stat: 2.3,
        sig_level: 'p<0.05',
      },
    ],
    ...overrides,
  };
}

function renderStudy(initialData: EventStudyResponse | null = null): AnyElement {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  const tree = (NewsEventStudyView as unknown as (p: {
    onSelectMarketSymbol: (s: string) => void;
    initialData?: EventStudyResponse | null;
  }) => AnyElement)({ onSelectMarketSymbol: vi.fn(), initialData });
  flushEffects();
  return tree;
}

describe('v0.12.2 U07: event study race, debounce/IME, missing window & drilldown guard', () => {
  beforeEach(() => {
    resetHookRuntime();
    vi.clearAllMocks();
    vi.useFakeTimers();
    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
  });

  afterEach(() => {
    resetHookRuntime();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('U07-1: benchmark A -> B out-of-order keeps B snapshot badge & KPIs (ignores late A success/error)', async () => {
    const defA = createDeferred<EventStudyResponse>();
    const defB = createDeferred<EventStudyResponse>();
    apiMocks.fetchNewsEventStudy
      .mockReturnValueOnce(defA.promise)
      .mockReturnValueOnce(defB.promise);

    let tree = renderStudy(null); // starts benchmark 000300.SH (A)
    const benchSelect = findByTestId(tree, 'event-study-benchmark');
    (benchSelect.props.onChange as (e: { target: { value: string } }) => void)({
      target: { value: 'SPX.US' },
    });
    tree = renderStudy(null); // starts benchmark SPX.US (B)

    defB.resolve(makeStudy({ benchmark: 'SPX.US', valid_sample_count: 88 }));
    await flushMicrotasks();
    tree = renderStudy(null);
    expect(findByTestId(tree, 'event-study-valid-count').props.children).toContain(88);
    expect(String(findByTestId(tree, 'event-study-applied-benchmark').props.children)).toContain('SPX.US');

    // Late A arrives with 7 samples — must NOT overwrite B!
    defA.resolve(makeStudy({ benchmark: '000300.SH', valid_sample_count: 7 }));
    await flushMicrotasks();
    tree = renderStudy(null);
    expect(findByTestId(tree, 'event-study-valid-count').props.children).toContain(88);
    expect(String(findByTestId(tree, 'event-study-applied-benchmark').props.children)).toContain('SPX.US');
  });

  it('U07-2: symbol input debounces 250ms, pauses during IME composition, and Enter commits immediately', async () => {
    apiMocks.fetchNewsEventStudy.mockResolvedValue(makeStudy());

    let tree = renderStudy(null);
    await flushMicrotasks();
    tree = renderStudy(null);
    const initialCalls = apiMocks.fetchNewsEventStudy.mock.calls.length;

    const input = findByTestId(tree, 'event-study-symbol-input');
    // IME composition should NOT schedule fetch.
    (input.props.onCompositionStart as () => void)();
    (input.props.onChange as (e: { target: { value: string } }) => void)({ target: { value: '600' } });
    vi.advanceTimersByTime(500);
    await flushMicrotasks();
    tree = renderStudy(null);
    expect(apiMocks.fetchNewsEventStudy.mock.calls.length).toBe(initialCalls);

    // End IME -> triggers 250ms debounce.
    (input.props.onCompositionEnd as (e: { currentTarget: { value: string } }) => void)({
      currentTarget: { value: '600519.SH' },
    });
    vi.advanceTimersByTime(100);
    expect(apiMocks.fetchNewsEventStudy.mock.calls.length).toBe(initialCalls);
    vi.advanceTimersByTime(200);
    await flushMicrotasks();
    tree = renderStudy(null);
    expect(apiMocks.fetchNewsEventStudy.mock.calls.length).toBe(initialCalls + 1);
    const callsAfterIme = apiMocks.fetchNewsEventStudy.mock.calls;
    expect(callsAfterIme[callsAfterIme.length - 1]?.[0].symbol).toBe('600519.SH');

    // Enter commits immediately without waiting 250ms.
    const input2 = findByTestId(tree, 'event-study-symbol-input');
    (input2.props.onChange as (e: { target: { value: string } }) => void)({ target: { value: 'AAPL.US' } });
    tree = renderStudy(null);
    (findByTestId(tree, 'event-study-symbol-input').props.onKeyDown as (e: {
      key: string;
      preventDefault: () => void;
    }) => void)({ key: 'Enter', preventDefault: vi.fn() });
    await flushMicrotasks();
    tree = renderStudy(null);
    const callsAfterEnter = apiMocks.fetchNewsEventStudy.mock.calls;
    expect(callsAfterEnter[callsAfterEnter.length - 1]?.[0].symbol).toBe('AAPL.US');
  });

  it('U07-3: missing target window renders window-missing state (never falls back to overview_windows[0])', () => {
    const missingWin = makeStudy({
      matrix_window: 't_plus_5',
      overview_windows: [
        {
          window: 't_plus_1',
          sample_count: 15,
          mean_car_pct: 9.9,
          median_car_pct: 9.9,
          mean_raw_return_pct: 9.9,
          win_rate_pct: 90,
          t_stat: 4.1,
          sig_level: 'p<0.01',
        },
      ],
    });
    const tree = renderStudy(missingWin);
    expect(maybeFindByTestId(tree, 'event-study-window-missing')).toBeDefined();
    expect(maybeFindByTestId(tree, 'event-study-heatmap-table')).toBeUndefined();
  });

  it('U07-4: stale drilldown samples never backfill after switching cell or closing drawer; refresh error labels stale snapshot', async () => {
    const defSamples1 = createDeferred<{ total: number; window: 't_plus_1'; samples: unknown[] }>();
    const defSamples2 = createDeferred<{ total: number; window: 't_plus_1'; samples: unknown[] }>();
    apiMocks.fetchNewsEventStudy.mockRejectedValueOnce(new Error('network down'));
    apiMocks.fetchNewsEventStudySamples
      .mockReturnValueOnce(defSamples1.promise)
      .mockReturnValueOnce(defSamples2.promise);

    let tree = renderStudy(makeStudy({ benchmark: '000300.SH' }));
    const cell = findByTestId(tree, 'event-study-cell-Consumer-Large');
    (cell.props.onClick as () => void)();
    tree = renderStudy(makeStudy({ benchmark: '000300.SH' }));

    // Trigger close while first drilldown request is pending.
    const drawer = findElements(
      tree,
      (el) => typeof el.props.onClose === 'function' && 'samples' in el.props,
    )[0];
    expect(drawer).toBeDefined();
    (drawer.props.onClose as () => void)();
    tree = renderStudy(makeStudy({ benchmark: '000300.SH' }));

    // Late samples resolve — must NOT backfill closed drawer.
    defSamples1.resolve({
      total: 120,
      window: 't_plus_1',
      samples: [{ news_id: 'old', symbol: '600519.SH', security_name: 'Moutai', title: 'Old', published_at: '', t0_date: '2026-12-01', sector: 'Consumer', mcap_bucket: 'Large', event_type: 'earnings', sentiment: 'bullish', benchmark: '000300.SH', car_by_window: {}, raw_by_window: {}, ohlcv_window: [] }],
    });
    await flushMicrotasks();
    tree = renderStudy(makeStudy({ benchmark: '000300.SH' }));
    const drawerAfter = findElements(
      tree,
      (el) => typeof el.props.onClose === 'function' && 'samples' in el.props,
    )[0];
    expect(drawerAfter.props.isOpen).toBe(false);
    expect(drawerAfter.props.samples).toEqual([]);

    // Refresh error with existing snapshot shows explicit stale-snapshot warning.
    const refreshBtn = findByTestId(tree, 'event-study-refresh-btn');
    (refreshBtn.props.onClick as () => void)();
    await flushMicrotasks();
    tree = renderStudy(makeStudy({ benchmark: '000300.SH' }));
    expect(maybeFindByTestId(tree, 'event-study-stale-warning')).toBeDefined();
  });
});

describe('v0.12.2 U08: I18nProvider slow chunk vs cached switch & failure recovery', () => {
  const storage = new Map<string, string>();
  const docStub = { documentElement: { lang: 'zh-CN' }, title: '' };

  beforeEach(() => {
    resetHookRuntime();
    storage.clear();
    docStub.documentElement.lang = 'zh-CN';
    docStub.title = '';
    delete DICTIONARIES['en-US'];
    delete DICTIONARIES['zh-TW'];
    chunkMocks.loadEn = null;
    chunkMocks.loadTw = null;
    vi.stubGlobal('document', docStub);
    vi.stubGlobal('window', {
      localStorage: {
        getItem: (k: string) => storage.get(k) ?? null,
        setItem: (k: string, v: string) => {
          storage.set(k, v);
        },
      },
    });
  });

  afterEach(() => {
    resetHookRuntime();
    chunkMocks.loadEn = null;
    chunkMocks.loadTw = null;
    vi.unstubAllGlobals();
  });

  it('U08: slow en-US load followed by cached zh-CN switch caches en-US without hijacking active UI', async () => {
    const enDef = createDeferred<{ enUS: Record<string, string> }>();
    chunkMocks.loadEn = () => enDef.promise;
    vi.useRealTimers();
    vi.resetModules();
    const { DICTIONARIES: freshDicts, I18nProvider: FreshProvider, LANG_STORAGE_KEY: freshKey } =
      await import('../../i18n/I18nContext');

    const renderFresh = () => {
      runtime.cursorState = 0;
      runtime.cursorRef = 0;
      runtime.cursorCallback = 0;
      runtime.cursorMemo = 0;
      runtime.cursorEffect = 0;
      const tree = (FreshProvider as unknown as (p: { children: null }) => AnyElement)({ children: null });
      flushEffects();
      return tree.props.value as {
        locale: string;
        setLocale: (l: 'zh-CN' | 'zh-TW' | 'en-US') => void;
        localeError?: { failedLocale: string; message: string } | null;
        retryLocale?: () => void;
      };
    };

    let ctx = renderFresh();
    expect(ctx.locale).toBe('zh-CN');

    ctx.setLocale('en-US'); // slow async chunk
    ctx.setLocale('zh-CN'); // cached switch immediately wins
    ctx = renderFresh();
    expect(ctx.locale).toBe('zh-CN');
    expect(docStub.documentElement.lang).toBe('zh-CN');
    expect(storage.get(freshKey)).toBe('zh-CN');

    // Late en-US resolves -> may populate cache, must NOT hijack locale/lang/title/storage!
    enDef.resolve({ enUS: { ...zhCN, 'app.documentTitle': 'EN Title' } });
    await new Promise((r) => setTimeout(r, 30));
    ctx = renderFresh();
    expect(freshDicts['en-US']).toBeDefined();
    expect(ctx.locale).toBe('zh-CN');
    expect(docStub.documentElement.lang).toBe('zh-CN');
    expect(docStub.title).not.toBe('EN Title');
    expect(storage.get(freshKey)).toBe('zh-CN');
  });

  it('U08: failed zh-TW load retains active locale and exposes retryLocale error state', async () => {
    const twDef = createDeferred<{ zhTW: Record<string, string> }>();
    chunkMocks.loadTw = () => twDef.promise;
    vi.useRealTimers();
    vi.resetModules();
    const { I18nProvider: FreshProvider } = await import('../../i18n/I18nContext');

    const renderFresh = () => {
      runtime.cursorState = 0;
      runtime.cursorRef = 0;
      runtime.cursorCallback = 0;
      runtime.cursorMemo = 0;
      runtime.cursorEffect = 0;
      const tree = (FreshProvider as unknown as (p: { children: null }) => AnyElement)({ children: null });
      flushEffects();
      return tree.props.value as {
        locale: string;
        setLocale: (l: 'zh-CN' | 'zh-TW' | 'en-US') => void;
        localeError?: { failedLocale: string; message: string } | null;
        retryLocale?: () => void;
      };
    };

    let ctx = renderFresh();
    ctx.setLocale('zh-TW');
    twDef.reject(new Error('chunk 404'));
    await new Promise((r) => setTimeout(r, 30));
    ctx = renderFresh();
    expect(ctx.locale).toBe('zh-CN');
    expect(ctx.localeError?.failedLocale).toBe('zh-TW');
    expect(ctx.localeError?.message.length).toBeGreaterThan(0);

    // Retry succeeds and clears localeError.
    chunkMocks.loadTw = async () => ({ zhTW: { ...zhCN, 'app.documentTitle': 'TW Title' } });
    ctx.retryLocale?.();
    await new Promise((r) => setTimeout(r, 30));
    ctx = renderFresh();
    expect(ctx.locale).toBe('zh-TW');
    expect(ctx.localeError).toBeNull();
    expect(docStub.documentElement.lang).toBe('zh-TW');
  });
});
