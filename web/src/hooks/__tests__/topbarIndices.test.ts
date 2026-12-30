import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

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
  fetchTopbarIndicesConfig: vi.fn(),
  updateTopbarIndicesConfig: vi.fn(),
  fetchIndicesSummary: vi.fn(),
  fetchQuote: vi.fn(),
}));

vi.mock('../../api', () => apiMocks);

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

import {
  DEFAULT_INDEX_SYMBOLS,
  MAX_TOPBAR_INDICES,
  useTopbarIndices,
  type UseTopbarIndicesResult,
} from '../useTopbarIndices';
import {
  applyHorizontalWheelScroll,
  filterIndexCandidates,
  TopbarIndexStrip,
} from '../../components/TopbarIndexStrip';
import type { TopbarIndexCandidate } from '../../types';

const SAMPLE_CANDIDATES: TopbarIndexCandidate[] = [
  { symbol: '000001.SH', name_zh_cn: '上证指数', name_zh_tw: '上證指數', name_en: 'SSE Comp', region: 'CN' },
  { symbol: 'SPX.US', name_zh_cn: '标普500', name_zh_tw: '標普500', name_en: 'S&P 500', region: 'US' },
  { symbol: 'HSI.HK', name_zh_cn: '恒生指数', name_zh_tw: '恆生指數', name_en: 'Hang Seng', region: 'HK' },
  { symbol: 'NDX.US', name_zh_cn: '纳斯达克100', name_zh_tw: '納斯達克100', name_en: 'Nasdaq 100', region: 'US' },
];

function renderHook(onError = vi.fn()): UseTopbarIndicesResult {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  runtime.pendingEffects = [];
  const res = useTopbarIndices({ securities: [], onError });
  for (const eff of runtime.pendingEffects) {
    const oldCleanup = runtime.effectCleanups[eff.index];
    if (oldCleanup) oldCleanup();
    const nextCleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof nextCleanup === 'function' ? nextCleanup : undefined;
  }
  return res;
}

async function flushPromises() {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

function findElements(
  node: React.ReactNode,
  predicate: (el: React.ReactElement<Record<string, unknown>>) => boolean,
): Array<React.ReactElement<Record<string, unknown>>> {
  const out: Array<React.ReactElement<Record<string, unknown>>> = [];
  const visit = (cur: React.ReactNode) => {
    if (Array.isArray(cur)) {
      cur.forEach(visit);
      return;
    }
    if (React.isValidElement<Record<string, unknown>>(cur)) {
      if (predicate(cur)) out.push(cur);
      if (cur.props?.children !== undefined) {
        visit(cur.props.children as React.ReactNode);
      }
    }
  };
  visit(node);
  return out;
}

describe('useTopbarIndices & TopbarIndexStrip (v0.8.3)', () => {
  beforeEach(() => {
    resetHookRuntime();
    vi.clearAllMocks();
    apiMocks.fetchTopbarIndicesConfig.mockResolvedValue({
      symbols: ['000001.SH', 'SPX.US'],
      default_symbols: ['000001.SH', 'SPX.US'],
      candidates: SAMPLE_CANDIDATES,
    });
    apiMocks.fetchIndicesSummary.mockResolvedValue({
      total: 2,
      items: [
        { symbol: '000001.SH', has_data: true, last_price: 3320.5, pct_change: 0.85, currency: 'CNY' },
        { symbol: 'SPX.US', has_data: true, last_price: 5980.2, pct_change: -0.24, currency: 'USD' },
      ],
    });
  });

  afterEach(() => {
    resetHookRuntime();
  });

  it('loads default 2 indices (000001.SH + SPX.US) on cold start', async () => {
    expect(DEFAULT_INDEX_SYMBOLS).toEqual(['000001.SH', 'SPX.US']);
    let hook = renderHook();
    await flushPromises();
    hook = renderHook();

    expect(apiMocks.fetchTopbarIndicesConfig).toHaveBeenCalledTimes(1);
    expect(apiMocks.fetchIndicesSummary).toHaveBeenCalledWith(['000001.SH', 'SPX.US']);
    expect(hook.indices.map((i) => i.symbol)).toEqual(['000001.SH', 'SPX.US']);
    expect(hook.localizedIndices[0].label).toBe('上证指数');
    expect(hook.localizedIndices[1].label).toBe('标普500');
    expect(hook.candidates).toHaveLength(4);
  });

  it('performs optimistic add/remove/reset and rolls back cleanly on API failure', async () => {
    const onError = vi.fn();
    renderHook(onError);
    await flushPromises();
    let hook = renderHook(onError);

    // Add HSI.HK successfully
    apiMocks.updateTopbarIndicesConfig.mockResolvedValueOnce({
      symbols: ['000001.SH', 'SPX.US', 'HSI.HK'],
      default_symbols: ['000001.SH', 'SPX.US'],
      candidates: SAMPLE_CANDIDATES,
    });
    apiMocks.fetchIndicesSummary.mockResolvedValueOnce({
      total: 3,
      items: [
        { symbol: '000001.SH', has_data: true, last_price: 3320.5, pct_change: 0.85 },
        { symbol: 'SPX.US', has_data: true, last_price: 5980.2, pct_change: -0.24 },
        { symbol: 'HSI.HK', has_data: true, last_price: 20100.0, pct_change: 1.12 },
      ],
    });

    const addPromise = hook.addIndex('hsi.hk');
    hook = renderHook(onError);
    expect(hook.indices.map((i) => i.symbol)).toEqual(['000001.SH', 'SPX.US', 'HSI.HK']);
    await addPromise;
    hook = renderHook(onError);
    expect(hook.indices[2].price).toBe(20100.0);

    // Attempt failing remove -> must rollback and report error
    apiMocks.updateTopbarIndicesConfig.mockRejectedValueOnce(new Error('Network error'));
    await hook.removeIndex('HSI.HK');
    hook = renderHook(onError);
    expect(hook.indices.map((i) => i.symbol)).toEqual(['000001.SH', 'SPX.US', 'HSI.HK']);
    expect(onError).toHaveBeenCalledTimes(3); // add(null), remove(null), remove(error)
    expect(onError).toHaveBeenLastCalledWith(expect.objectContaining({ message: expect.any(String) }));

    // Remove all items -> empty state allowed without invalid summary fetch
    apiMocks.updateTopbarIndicesConfig.mockResolvedValue({
      symbols: [],
      default_symbols: ['000001.SH', 'SPX.US'],
      candidates: SAMPLE_CANDIDATES,
    });
    const summaryCallsBefore = apiMocks.fetchIndicesSummary.mock.calls.length;
    await hook.removeIndex('000001.SH');
    hook = renderHook(onError);
    await hook.removeIndex('SPX.US');
    hook = renderHook(onError);
    await hook.removeIndex('HSI.HK');
    hook = renderHook(onError);
    expect(hook.indices).toEqual([]);
    expect(apiMocks.fetchIndicesSummary.mock.calls.length).toBe(summaryCallsBefore);

    // Reset default restores 2 indices
    apiMocks.updateTopbarIndicesConfig.mockResolvedValueOnce({
      symbols: ['000001.SH', 'SPX.US'],
      default_symbols: ['000001.SH', 'SPX.US'],
      candidates: SAMPLE_CANDIDATES,
    });
    apiMocks.fetchIndicesSummary.mockResolvedValueOnce({
      total: 2,
      items: [
        { symbol: '000001.SH', has_data: true, last_price: 3320.5, pct_change: 0.85 },
        { symbol: 'SPX.US', has_data: true, last_price: 5980.2, pct_change: -0.24 },
      ],
    });
    await hook.resetDefaultIndices();
    hook = renderHook(onError);
    expect(hook.indices.map((i) => i.symbol)).toEqual(['000001.SH', 'SPX.US']);
  });

  it('prevents duplicate additions and enforces MAX_TOPBAR_INDICES (20)', async () => {
    const twenty = Array.from({ length: MAX_TOPBAR_INDICES }, (_, i) => `600${String(i).padStart(3, '0')}.SH`);
    apiMocks.fetchTopbarIndicesConfig.mockResolvedValueOnce({
      symbols: twenty,
      default_symbols: ['000001.SH', 'SPX.US'],
      candidates: SAMPLE_CANDIDATES,
    });
    apiMocks.fetchIndicesSummary.mockResolvedValueOnce({
      total: 20,
      items: twenty.map((symbol) => ({ symbol, has_data: false })),
    });

    renderHook();
    await flushPromises();
    const hook = renderHook();
    expect(hook.indices).toHaveLength(20);

    await hook.addIndex('600000.SH'); // duplicate
    await hook.addIndex('SPX.US'); // exceeds 20
    expect(apiMocks.updateTopbarIndicesConfig).not.toHaveBeenCalled();
  });

  it('filters candidates by Chinese/TW/EN name, symbol, and region', () => {
    expect(filterIndexCandidates(SAMPLE_CANDIDATES, '')).toHaveLength(4);
    expect(filterIndexCandidates(SAMPLE_CANDIDATES, '恒生').map((c) => c.symbol)).toEqual(['HSI.HK']);
    expect(filterIndexCandidates(SAMPLE_CANDIDATES, 'nasdaq').map((c) => c.symbol)).toEqual(['NDX.US']);
    expect(filterIndexCandidates(SAMPLE_CANDIDATES, 'us').map((c) => c.symbol)).toEqual(['SPX.US', 'NDX.US']);
    expect(filterIndexCandidates(SAMPLE_CANDIDATES, '000001').map((c) => c.symbol)).toEqual(['000001.SH']);
  });

  it('stops propagation on close button click and renders empty state with reset CTA', () => {
    const onSelect = vi.fn();
    const onRemove = vi.fn();
    const onReset = vi.fn();

    const tree = TopbarIndexStrip({
      indices: [
        { symbol: '000001.SH', label: '上证指数', price: 3320.5, pct: 0.85 },
        { symbol: 'SPX.US', label: '标普500', price: 5980.2, pct: -0.24 },
      ],
      candidates: SAMPLE_CANDIDATES,
      selectedSymbol: '000001.SH',
      colorScheme: 'CN',
      onSelectSymbol: onSelect,
      onAddIndex: vi.fn(),
      onRemoveIndex: onRemove,
      onResetDefaultIndices: onReset,
    }) as React.ReactNode;

    const closeBtns = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-index-close',
    );
    expect(closeBtns).toHaveLength(2);

    const stopPropagation = vi.fn();
    const clickHandler = closeBtns[1].props.onClick as (e: { stopPropagation: () => void }) => void;
    clickHandler({ stopPropagation });
    expect(stopPropagation).toHaveBeenCalledTimes(1);
    expect(onRemove).toHaveBeenCalledWith('SPX.US');
    expect(onSelect).not.toHaveBeenCalled();

    const emptyHtml = renderToStaticMarkup(
      React.createElement(TopbarIndexStrip, {
        indices: [],
        candidates: SAMPLE_CANDIDATES,
        selectedSymbol: '600519.SH',
        colorScheme: 'CN',
        onSelectSymbol: onSelect,
        onAddIndex: vi.fn(),
        onRemoveIndex: onRemove,
        onResetDefaultIndices: onReset,
      }),
    );
    expect(emptyHtml).toContain('topbar-indices-empty');
    expect(emptyHtml).toContain('topbar-index-add-btn');
    expect(emptyHtml).toContain('恢复默认');
  });

  it('converts vertical wheel deltaY to horizontal scrollLeft when overflowing', () => {
    const overflowing = { scrollWidth: 1200, clientWidth: 600, scrollLeft: 10 };
    expect(applyHorizontalWheelScroll(overflowing, 0, 100)).toBe(true);
    expect(overflowing.scrollLeft).toBe(100);

    const nonOverflowing = { scrollWidth: 400, clientWidth: 600, scrollLeft: 0 };
    expect(applyHorizontalWheelScroll(nonOverflowing, 0, 100)).toBe(false);
    expect(nonOverflowing.scrollLeft).toBe(0);
  });

  it('toggles an already-pinned candidate off when clicked inside the + picker (v0.8.9 #14)', () => {
    const onAdd = vi.fn();
    const onRemove = vi.fn();
    vi.stubGlobal('document', {
      body: { nodeType: 1 },
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    const collectAll = (
      node: unknown,
      out: Array<React.ReactElement<Record<string, unknown>>> = [],
    ) => {
      if (!node || typeof node !== 'object') return out;
      if (Array.isArray(node)) {
        node.forEach((n) => collectAll(n, out));
        return out;
      }
      const obj = node as { props?: Record<string, unknown>; children?: unknown };
      if (React.isValidElement<Record<string, unknown>>(obj)) {
        out.push(obj);
        if (obj.props?.children !== undefined) collectAll(obj.props.children, out);
      } else if (obj.children !== undefined) {
        collectAll(obj.children, out);
      }
      return out;
    };

    const props = {
      indices: [{ symbol: '000001.SH', label: '上证指数', price: 3320.5, pct: 0.85 }],
      candidates: SAMPLE_CANDIDATES,
      selectedSymbol: '000001.SH',
      colorScheme: 'CN' as const,
      onSelectSymbol: vi.fn(),
      onAddIndex: onAdd,
      onRemoveIndex: onRemove,
      onResetDefaultIndices: vi.fn(),
    };

    // Closed initially -> click + button to open picker
    runtime.cursorState = 0;
    runtime.cursorRef = 0;
    runtime.cursorCallback = 0;
    runtime.cursorMemo = 0;
    runtime.cursorEffect = 0;
    const closedTree = TopbarIndexStrip(props);
    const addBtn = collectAll(closedTree).find((el) => el.props['data-testid'] === 'topbar-index-add-btn');
    (addBtn!.props.onClick as () => void)();

    // Open picker render
    runtime.cursorState = 0;
    runtime.cursorRef = 0;
    runtime.cursorCallback = 0;
    runtime.cursorMemo = 0;
    runtime.cursorEffect = 0;
    const openTree = TopbarIndexStrip(props);
    const els = collectAll(openTree);
    const pinnedBtn = els.find((el) => el.props['data-testid'] === 'topbar-index-cand-000001.SH');
    const unpinnedBtn = els.find((el) => el.props['data-testid'] === 'topbar-index-cand-HSI.HK');
    expect(pinnedBtn?.props['data-added']).toBe(true);
    expect(pinnedBtn?.props.disabled).toBe(false);
    (pinnedBtn!.props.onClick as () => void)();
    expect(onRemove).toHaveBeenCalledWith('000001.SH');
    expect(onAdd).not.toHaveBeenCalled();

    (unpinnedBtn!.props.onClick as () => void)();
    expect(onAdd).toHaveBeenCalledWith('HSI.HK');
    vi.unstubAllGlobals();
  });
});
