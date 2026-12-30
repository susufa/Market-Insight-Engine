import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import type { Security } from '../../types';

interface HookRuntime {
  states: unknown[];
  callbacks: Array<{ deps?: unknown[]; fn: unknown }>;
  memos: Array<{ deps?: unknown[]; value: unknown }>;
  refs: Array<{ current: unknown }>;
  pendingEffects: Array<{ index: number; deps?: unknown[]; create: () => void | (() => void) }>;
  cleanups: Array<(() => void) | undefined>;
  prevDeps: Array<unknown[] | undefined>;
  cursorState: number;
  cursorCallback: number;
  cursorMemo: number;
  cursorRef: number;
  cursorEffect: number;
}

const runtime: HookRuntime = {
  states: [],
  callbacks: [],
  memos: [],
  refs: [],
  pendingEffects: [],
  cleanups: [],
  prevDeps: [],
  cursorState: 0,
  cursorCallback: 0,
  cursorMemo: 0,
  cursorRef: 0,
  cursorEffect: 0,
};

function depsChanged(prev?: unknown[], next?: unknown[]): boolean {
  if (prev === undefined || next === undefined) return true;
  if (prev.length !== next.length) return true;
  return next.some((d, i) => !Object.is(d, prev[i]));
}

function resetRuntime() {
  for (const fn of runtime.cleanups) fn?.();
  runtime.states = [];
  runtime.callbacks = [];
  runtime.memos = [];
  runtime.refs = [];
  runtime.pendingEffects = [];
  runtime.cleanups = [];
  runtime.prevDeps = [];
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorRef = 0;
  runtime.cursorEffect = 0;
}

function flushEffects() {
  const queue = runtime.pendingEffects.splice(0);
  for (const eff of queue) {
    runtime.cleanups[eff.index]?.();
    runtime.prevDeps[eff.index] = eff.deps;
    const cleanup = eff.create();
    runtime.cleanups[eff.index] = typeof cleanup === 'function' ? cleanup : undefined;
  }
}

const apiSpies = vi.hoisted(() => ({
  fetchSecurities: vi.fn(),
  fetchMarketBreadth: vi.fn(),
  fetchSectors: vi.fn(),
  fetchFxRates: vi.fn(),
  fetchSystemOverview: vi.fn(),
  fetchQuote: vi.fn(),
  fetchIndicators: vi.fn(),
  fetchRelativePerformance: vi.fn(),
  fetchBars: vi.fn(),
}));

vi.mock('../../api', () => ({
  fetchSecurities: apiSpies.fetchSecurities,
  fetchMarketBreadth: apiSpies.fetchMarketBreadth,
  fetchSectors: apiSpies.fetchSectors,
  fetchFxRates: apiSpies.fetchFxRates,
  fetchSystemOverview: apiSpies.fetchSystemOverview,
  fetchQuote: apiSpies.fetchQuote,
  fetchIndicators: apiSpies.fetchIndicators,
  fetchRelativePerformance: apiSpies.fetchRelativePerformance,
  fetchBars: apiSpies.fetchBars,
  fetchIntradayBars: vi.fn(async () => ({})),
  resolveOnlineSecurities: vi.fn(async () => ({ items: [] })),
  registerOnlineSecurity: vi.fn(async () => ({})),
  subscribeMarketStream: vi.fn(() => () => {}),
}));

vi.mock('../../i18n/I18nContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../i18n/I18nContext')>();
  return {
    ...actual,
    useI18n: () => ({
      locale: 'zh-CN' as const,
      setLocale: vi.fn(),
      t: (key: keyof typeof import('../../i18n/zhCN').zhCN, vars?: Record<string, string | number>) =>
        actual.translate('zh-CN', key, vars),
    }),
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
      const setter = (val: T | ((prev: T) => T)) => {
        runtime.states[idx] =
          typeof val === 'function' ? (val as (prev: T) => T)(runtime.states[idx] as T) : val;
      };
      return [runtime.states[idx] as T, setter] as const;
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
    useRef: <T,>(initial: T) => {
      const idx = runtime.cursorRef++;
      if (!(idx in runtime.refs)) {
        runtime.refs[idx] = { current: initial };
      }
      return runtime.refs[idx] as { current: T };
    },
    useEffect: (create: () => void | (() => void), deps?: unknown[]) => {
      const idx = runtime.cursorEffect++;
      if (!(idx in runtime.prevDeps) || depsChanged(runtime.prevDeps[idx], deps)) {
        runtime.pendingEffects.push({ index: idx, deps, create });
      }
    },
  };
});

import { TopBar } from '../../components/TopBar';
import { useMarketWorkspace } from '../useMarketWorkspace';

function renderWorkspaceHook() {
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorRef = 0;
  runtime.cursorEffect = 0;
  const res = useMarketWorkspace({ locale: 'zh-CN' });
  flushEffects();
  return res;
}

function renderTopBarTree(overrides: Partial<React.ComponentProps<typeof TopBar>> = {}) {
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorRef = 0;
  runtime.cursorEffect = 0;
  const props: React.ComponentProps<typeof TopBar> = {
    indices: [],
    indexCandidates: [],
    securities: [],
    catalogTotal: 5400,
    selectedSymbol: '600519.SH',
    colorScheme: 'CN',
    onColorSchemeChange: vi.fn(),
    isRefreshing: false,
    onRefresh: vi.fn(),
    onSelectSymbol: vi.fn(),
    onOpenMonitor: vi.fn(),
    onOpenUpdate: vi.fn(),
    watchlistSymbols: ['000858.SZ'],
    ...overrides,
  };
  const tree = TopBar(props) as React.ReactElement<Record<string, unknown>>;
  flushEffects();
  return tree;
}

function findNodes(node: unknown, pred: (el: React.ReactElement<Record<string, unknown>>) => boolean): Array<React.ReactElement<Record<string, unknown>>> {
  const out: Array<React.ReactElement<Record<string, unknown>>> = [];
  if (!node || typeof node !== 'object') return out;
  if (Array.isArray(node)) {
    for (const item of node) out.push(...findNodes(item, pred));
    return out;
  }
  const el = node as React.ReactElement<Record<string, unknown>>;
  if (el.props) {
    if (pred(el)) out.push(el);
    if ('children' in el.props) out.push(...findNodes(el.props.children, pred));
  }
  return out;
}

describe('v0.9.2 FE-1 boot diet & FE-2 debounced backend FTS5 search', () => {
  beforeEach(() => {
    resetRuntime();
    vi.clearAllMocks();
    vi.useFakeTimers();

    apiSpies.fetchSecurities.mockResolvedValue({ total: 5400, items: [] });
    apiSpies.fetchFxRates.mockResolvedValue({ base: 'USD', rates: { CNY: 7.2 } });
    apiSpies.fetchSystemOverview.mockResolvedValue({
      cached_securities_count: 5400,
      covered_symbols_count: 1,
    });
    apiSpies.fetchMarketBreadth.mockResolvedValue({ market: 'CN_A', advance_count: 10 });
    apiSpies.fetchSectors.mockResolvedValue([{ sector_name: '白酒', avg_change_pct: 1.2 }]);
    apiSpies.fetchQuote.mockResolvedValue(null);
    apiSpies.fetchIndicators.mockResolvedValue(null);
    apiSpies.fetchRelativePerformance.mockResolvedValue(null);
    apiSpies.fetchBars.mockResolvedValue({
      symbol: '600519.SH',
      timeframe: '1d',
      adj_type: 'none',
      count: 0,
      data_quality_status: 'NO_DATA',
      is_cached: false,
      bars: [],
    });

    vi.stubGlobal('window', {
      localStorage: { getItem: vi.fn(() => '["600519.SH"]'), setItem: vi.fn() },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
  });

  afterEach(() => {
    resetRuntime();
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it('FE-1: omits cold-start breadth, sectors, and limit=10000 calls, and caches lazy dock fetches', async () => {
    const ws = renderWorkspaceHook();
    await vi.runAllTimersAsync();

    expect(apiSpies.fetchMarketBreadth).not.toHaveBeenCalled();
    expect(apiSpies.fetchSectors).not.toHaveBeenCalled();
    const secLimits = apiSpies.fetchSecurities.mock.calls.map((c) => c[2]);
    expect(secLimits.every((lim) => typeof lim === 'number' && lim <= 20)).toBe(true);

    // Switching to non-breadth tab does not fetch breadth/sectors
    await ws.loadDockData('overview');
    expect(apiSpies.fetchMarketBreadth).not.toHaveBeenCalled();
    expect(apiSpies.fetchSectors).not.toHaveBeenCalled();

    // Expanding breadth fetches once, then uses cache unless force=true
    await ws.loadDockData('breadth');
    expect(apiSpies.fetchMarketBreadth).toHaveBeenCalledTimes(1);
    expect(apiSpies.fetchSectors).toHaveBeenCalledTimes(1);

    await ws.loadDockData('breadth');
    expect(apiSpies.fetchMarketBreadth).toHaveBeenCalledTimes(1);
    expect(apiSpies.fetchSectors).toHaveBeenCalledTimes(1);

    await ws.loadDockData('breadth', { force: true });
    expect(apiSpies.fetchMarketBreadth).toHaveBeenCalledTimes(2);
    expect(apiSpies.fetchSectors).toHaveBeenCalledTimes(2);
  });

  it('FE-2: debounces typed TopBar search to 150ms with AbortController and caps DOM rows <= 60', async () => {
    const sixtyItems: Security[] = Array.from({ length: 60 }, (_, idx) => ({
      symbol: `60${String(idx).padStart(4, '0')}.SH`,
      name: `测试股票${idx}`,
      market: 'CN_A',
      currency: 'CNY',
      asset_type: 'stock',
      listing_status: 'listed',
    }));
    apiSpies.fetchSecurities.mockResolvedValue({ total: 120, items: sixtyItems });

    let tree = renderTopBarTree();
    // Empty input does not fire search query
    expect(apiSpies.fetchSecurities).not.toHaveBeenCalled();

    const inputs = findNodes(tree, (el) => el.type === 'input' && el.props.className === 'search__input');
    expect(inputs.length).toBe(1);
    const input = inputs[0];

    // Focus + type first query '600'
    (input.props.onChange as (ev: { target: { value: string } }) => void)({ target: { value: '600' } });
    tree = renderTopBarTree();
    vi.advanceTimersByTime(150);
    await Promise.resolve();
    await Promise.resolve();

    expect(apiSpies.fetchSecurities).toHaveBeenCalledTimes(1);
    const firstCall = apiSpies.fetchSecurities.mock.calls[0];
    expect(firstCall[1]).toBe('600');
    expect(firstCall[2]).toBe(50);
    const firstSignal = firstCall[4] as AbortSignal;
    expect(firstSignal).toBeDefined();
    expect(firstSignal.aborted).toBe(false);

    // Type next query '6000' -> aborts prior request signal and issues debounced FTS5 call
    const inputs2 = findNodes(tree, (el) => el.type === 'input' && el.props.className === 'search__input');
    (inputs2[0].props.onChange as (ev: { target: { value: string } }) => void)({
      target: { value: '6000' },
    });
    tree = renderTopBarTree();
    expect(firstSignal.aborted).toBe(true);

    vi.advanceTimersByTime(150);
    await Promise.resolve();
    await Promise.resolve();

    expect(apiSpies.fetchSecurities).toHaveBeenCalledTimes(2);
    expect(apiSpies.fetchSecurities.mock.calls[1][1]).toBe('6000');
    expect(apiSpies.fetchSecurities.mock.calls[1][2]).toBe(50);

    // Re-render with resolved remoteResults and verify <= 60 .search__item nodes
    tree = renderTopBarTree();
    const searchItems = findNodes(
      tree,
      (el) =>
        typeof el.props.className === 'string' &&
        el.props.className.split(/\s+/).includes('search__item'),
    );
    expect(searchItems.length).toBeLessThanOrEqual(60);
    expect(searchItems.length).toBe(50);
  });
});
