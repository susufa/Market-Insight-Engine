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
  fetchWatchlist: vi.fn(),
  addWatchlistItem: vi.fn(),
  removeWatchlistItem: vi.fn(),
}));

vi.mock('../../api', () => apiMocks);

vi.mock('react-dom', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react-dom')>();
  return {
    ...actual,
    createPortal: (node: React.ReactNode) => node,
  };
});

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
    useMemo: <T,>(fn: () => T, deps?: unknown[]) => {
      const idx = runtime.cursorMemo++;
      const prev = runtime.memos[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        runtime.memos[idx] = { deps, value: fn() };
      }
      return runtime.memos[idx].value as T;
    },
    useEffect: (create: () => void | CleanupFn, deps?: unknown[]) => {
      const idx = runtime.cursorEffect++;
      if (!(idx in runtime.prevDeps) || depsChanged(runtime.prevDeps[idx], deps)) {
        runtime.pendingEffects.push({ index: idx, deps, create });
      }
    },
  };
});

import { useWatchlist } from '../useWatchlist';
import * as toastMod from '../useToast';
import {
  WatchlistPopover,
  filterWatchlistItems,
  type WatchlistPopoverProps,
} from '../../components/WatchlistPopover';
import type { Security, WatchlistItem } from '../../types';

function flushEffects() {
  const queue = runtime.pendingEffects.splice(0);
  for (const eff of queue) {
    const prevCleanup = runtime.effectCleanups[eff.index];
    if (prevCleanup) prevCleanup();
    runtime.prevDeps[eff.index] = eff.deps;
    const cleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof cleanup === 'function' ? cleanup : undefined;
  }
}

async function flushPromises() {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
}

function renderWatchlistHook(onError = vi.fn()) {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  const res = useWatchlist({ locale: 'zh-CN', onError });
  flushEffects();
  return res;
}

function renderPopoverTree(props: WatchlistPopoverProps): React.ReactNode {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  const tree = WatchlistPopover(props) as React.ReactNode;
  flushEffects();
  return tree;
}

function findElements(
  node: React.ReactNode,
  predicate: (el: React.ReactElement<Record<string, unknown>>) => boolean,
  acc: Array<React.ReactElement<Record<string, unknown>>> = [],
): Array<React.ReactElement<Record<string, unknown>>> {
  if (!node || typeof node === 'string' || typeof node === 'number' || typeof node === 'boolean') {
    return acc;
  }
  if (Array.isArray(node)) {
    for (const child of node) findElements(child, predicate, acc);
    return acc;
  }
  if (React.isValidElement(node)) {
    const el = node as React.ReactElement<Record<string, unknown>>;
    if (predicate(el)) acc.push(el);
    if (el.props?.children) {
      findElements(el.props.children as React.ReactNode, predicate, acc);
    }
  }
  return acc;
}

const SAMPLE_SECURITIES: Security[] = [
  {
    symbol: '600519.SH',
    name: '贵州茅台',
    en_name: 'Kweichow Moutai',
    pinyin_initials: 'gzmt',
    market: 'CN_A',
    asset_type: 'stock',
    listing_status: 'listed',
    currency: 'CNY',
  },
  {
    symbol: 'SPX.US',
    name: '标普500',
    en_name: 'S&P 500',
    pinyin_initials: 'bp500',
    market: 'US',
    asset_type: 'index',
    listing_status: 'listed',
    currency: 'USD',
  },
  {
    symbol: '00700.HK',
    name: '腾讯控股',
    en_name: 'Tencent Holdings',
    pinyin_initials: 'txkg',
    market: 'CN_HK',
    asset_type: 'stock',
    listing_status: 'listed',
    currency: 'HKD',
  },
];

const SAMPLE_ITEMS: WatchlistItem[] = [
  {
    symbol: '600519.SH',
    name: '贵州茅台',
    market: 'CN_A',
    note: 'Core白酒',
    sort_order: 0,
    created_at: '2026-07-01T00:00:00Z',
    updated_at: '2026-07-01T00:00:00Z',
    region: 'CN',
    currency: 'CNY',
    last_price: 1530.5,
    pct_change: 2.15,
    last_trade_date: '2026-07-15',
    has_data: true,
  },
  {
    symbol: 'SPX.US',
    name: '标普500',
    market: 'US',
    note: 'Index hedge',
    sort_order: 1,
    created_at: '2026-07-02T00:00:00Z',
    updated_at: '2026-07-02T00:00:00Z',
    region: 'US',
    currency: 'USD',
    last_price: 5940.0,
    pct_change: -0.84,
    last_trade_date: '2026-07-15',
    has_data: true,
  },
  {
    symbol: '00700.HK',
    name: '腾讯控股',
    market: 'HK',
    note: '',
    sort_order: 2,
    created_at: '2026-07-03T00:00:00Z',
    updated_at: '2026-07-03T00:00:00Z',
    region: 'HK',
    currency: 'HKD',
    last_price: null,
    pct_change: null,
    last_trade_date: null,
    has_data: false,
  },
];

describe('WatchlistPopover & useWatchlist snapshot integration', () => {
  let listeners: Map<string, Set<(ev: unknown) => void>>;

  beforeEach(() => {
    resetHookRuntime();
    vi.clearAllMocks();
    listeners = new Map();

    vi.stubGlobal('document', { body: { nodeName: 'BODY' } });
    vi.stubGlobal('window', {
      innerWidth: 1920,
      innerHeight: 1080,
      requestAnimationFrame: (cb: () => void) => {
        cb();
        return 1;
      },
      cancelAnimationFrame: vi.fn(),
      addEventListener: (type: string, handler: (ev: unknown) => void) => {
        if (!listeners.has(type)) listeners.set(type, new Set());
        listeners.get(type)?.add(handler);
      },
      removeEventListener: (type: string, handler: (ev: unknown) => void) => {
        listeners.get(type)?.delete(handler);
      },
    });
  });

  afterEach(() => {
    resetHookRuntime();
    vi.unstubAllGlobals();
  });

  it('fetches include_quotes=true snapshots on demand and during mutations', async () => {
    apiMocks.fetchWatchlist
      .mockResolvedValueOnce({ total: 1, items: [SAMPLE_ITEMS[0]] })
      .mockResolvedValueOnce({ total: 2, items: [SAMPLE_ITEMS[0], SAMPLE_ITEMS[1]] })
      .mockResolvedValueOnce({ total: 1, items: [SAMPLE_ITEMS[1]] });
    apiMocks.removeWatchlistItem.mockResolvedValueOnce({ deleted: true, symbol: '600519.SH' });

    renderWatchlistHook();
    await flushPromises();
    expect(apiMocks.fetchWatchlist).toHaveBeenCalledTimes(1);
    expect(apiMocks.fetchWatchlist.mock.calls[0]).toEqual([]);

    let hook = renderWatchlistHook();
    await hook.loadWatchlist(true);
    expect(apiMocks.fetchWatchlist).toHaveBeenNthCalledWith(2, true);

    hook = renderWatchlistHook();
    await hook.handleRemoveWatchlist('600519.SH');
    expect(apiMocks.removeWatchlistItem).toHaveBeenCalledWith('600519.SH');
    expect(apiMocks.fetchWatchlist).toHaveBeenNthCalledWith(3, true);
  });

  it('filters watchlist items by symbol, localized name, pinyin initials, and note', () => {
    expect(filterWatchlistItems(SAMPLE_ITEMS, SAMPLE_SECURITIES, '')).toHaveLength(3);
    expect(filterWatchlistItems(SAMPLE_ITEMS, SAMPLE_SECURITIES, '茅台').map((i) => i.symbol)).toEqual(['600519.SH']);
    expect(filterWatchlistItems(SAMPLE_ITEMS, SAMPLE_SECURITIES, 'txkg').map((i) => i.symbol)).toEqual(['00700.HK']);
    expect(filterWatchlistItems(SAMPLE_ITEMS, SAMPLE_SECURITIES, 'hedge').map((i) => i.symbol)).toEqual(['SPX.US']);
    expect(filterWatchlistItems(SAMPLE_ITEMS, SAMPLE_SECURITIES, 'NONEXISTENT')).toEqual([]);
  });

  it('renders trigger badge, highlights active star, opens popover to refresh quotes, and handles selection/removal', () => {
    const onOpenPopover = vi.fn();
    const onSelectSymbol = vi.fn();
    const onRemoveWatchlistItem = vi.fn();
    const onUpdateWatchlistBatch = vi.fn();

    const baseProps: WatchlistPopoverProps = {
      watchlistItems: SAMPLE_ITEMS,
      securities: SAMPLE_SECURITIES,
      selectedSymbol: '600519.SH',
      colorScheme: 'CN',
      onOpenPopover,
      onSelectSymbol,
      onRemoveWatchlistItem,
      onUpdateWatchlistBatch,
    };

    // Closed state: verify trigger badge & active highlight
    let tree = renderPopoverTree(baseProps);
    const triggerBtns = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-watchlist-btn',
    );
    expect(triggerBtns).toHaveLength(1);
    expect(triggerBtns[0].props['data-active']).toBe(true);
    const closedHtml = renderToStaticMarkup(tree as React.ReactElement);
    expect(closedHtml).toContain('>3<');
    expect(closedHtml).toContain('var(--accent)');

    // Click trigger -> opens popover and calls onOpenPopover
    (triggerBtns[0].props.onClick as () => void)();
    expect(onOpenPopover).toHaveBeenCalledTimes(1);

    tree = renderPopoverTree(baseProps);
    const openHtml = renderToStaticMarkup(tree as React.ReactElement);
    expect(openHtml).toContain('topbar-watchlist-popover');
    expect(openHtml).toContain('CN · CNY');
    expect(openHtml).toContain('US · USD');
    expect(openHtml).toContain('1,530.50');
    expect(openHtml).toContain('+2.15%');
    expect(openHtml).toContain('--');

    // Clicking '×' must stopPropagation and NOT select symbol
    const removeBtns = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'watchlist-remove-SPX.US',
    );
    expect(removeBtns).toHaveLength(1);
    const stopPropagation = vi.fn();
    (removeBtns[0].props.onClick as (ev: { stopPropagation: () => void }) => void)({ stopPropagation });
    expect(stopPropagation).toHaveBeenCalledTimes(1);
    expect(onRemoveWatchlistItem).toHaveBeenCalledWith('SPX.US');
    expect(onSelectSymbol).not.toHaveBeenCalled();

    // Filter input changes to no-match state
    const filterInputs = findElements(
      tree,
      (el) => el.type === 'input' && el.props['data-testid'] === 'watchlist-filter-input',
    );
    expect(filterInputs).toHaveLength(1);
    (filterInputs[0].props.onChange as (ev: { target: { value: string } }) => void)({
      target: { value: 'ZZZ_MISSING' },
    });
    tree = renderPopoverTree(baseProps);
    expect(renderToStaticMarkup(tree as React.ReactElement)).toContain('watchlist-no-match');

    // Clear filter and click a watchlist item -> selects symbol and closes popover
    const filterInputs2 = findElements(
      tree,
      (el) => el.type === 'input' && el.props['data-testid'] === 'watchlist-filter-input',
    );
    (filterInputs2[0].props.onChange as (ev: { target: { value: string } }) => void)({
      target: { value: '' },
    });
    tree = renderPopoverTree(baseProps);
    const itemMains = findElements(
      tree,
      (el) => el.type === 'button' && el.props.className === 'moss-wl-item__main',
    );
    expect(itemMains).toHaveLength(3);
    (itemMains[1].props.onClick as () => void)();
    expect(onSelectSymbol).toHaveBeenCalledWith('SPX.US');

    tree = renderPopoverTree(baseProps);
    expect(renderToStaticMarkup(tree as React.ReactElement)).not.toContain('topbar-watchlist-popover');
  });

  it('closes on Escape and outside pointerdown, triggers batch update, and renders empty guide', () => {
    const onUpdateWatchlistBatch = vi.fn();
    const props: WatchlistPopoverProps = {
      watchlistItems: SAMPLE_ITEMS,
      securities: SAMPLE_SECURITIES,
      selectedSymbol: '600519.SH',
      colorScheme: 'INTL',
      onSelectSymbol: vi.fn(),
      onRemoveWatchlistItem: vi.fn(),
      onUpdateWatchlistBatch,
    };

    // Open popover
    let tree = renderPopoverTree(props);
    const trigger = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-watchlist-btn',
    )[0];
    (trigger.props.onClick as () => void)();
    tree = renderPopoverTree(props);

    // Trigger batch update
    const batchBtn = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'watchlist-batch-update-btn',
    )[0];
    expect(batchBtn.props.disabled).toBe(false);
    (batchBtn.props.onClick as () => void)();
    expect(onUpdateWatchlistBatch).toHaveBeenCalledTimes(1);

    // Re-open & press Escape
    tree = renderPopoverTree(props);
    (findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-watchlist-btn',
    )[0].props.onClick as () => void)();
    renderPopoverTree(props);
    for (const h of listeners.get('keydown') ?? []) {
      h({ key: 'Escape' });
    }
    tree = renderPopoverTree(props);
    expect(renderToStaticMarkup(tree as React.ReactElement)).not.toContain('topbar-watchlist-popover');

    // Re-open & click outside
    (findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-watchlist-btn',
    )[0].props.onClick as () => void)();
    renderPopoverTree(props);
    for (const h of listeners.get('pointerdown') ?? []) {
      h({ target: { nodeName: 'DIV' } });
    }
    tree = renderPopoverTree(props);
    expect(renderToStaticMarkup(tree as React.ReactElement)).not.toContain('topbar-watchlist-popover');

    // Empty watchlist disables batch button & renders empty hint
    resetHookRuntime();
    const emptyProps: WatchlistPopoverProps = {
      ...props,
      watchlistItems: [],
    };
    let emptyTree = renderPopoverTree(emptyProps);
    (findElements(
      emptyTree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-watchlist-btn',
    )[0].props.onClick as () => void)();
    emptyTree = renderPopoverTree(emptyProps);
    const emptyHtml = renderToStaticMarkup(emptyTree as React.ReactElement);
    expect(emptyHtml).toContain('watchlist-empty-state');
    const emptyBatch = findElements(
      emptyTree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'watchlist-batch-update-btn',
    )[0];
    expect(emptyBatch.props.disabled).toBe(true);
  });

  it('supports keyboard move up/down reordering, preserves filter on reopen, and explains disabled reorder', () => {
    const onReorderWatchlist = vi.fn();
    const props: WatchlistPopoverProps = {
      watchlistItems: SAMPLE_ITEMS,
      securities: SAMPLE_SECURITIES,
      selectedSymbol: '600519.SH',
      colorScheme: 'CN',
      onSelectSymbol: vi.fn(),
      onRemoveWatchlistItem: vi.fn(),
      onUpdateWatchlistBatch: vi.fn(),
      onReorderWatchlist,
    };

    let tree = renderPopoverTree(props);
    (findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-watchlist-btn',
    )[0].props.onClick as () => void)();
    tree = renderPopoverTree(props);

    const moveDownFirst = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'watchlist-move-down-600519.SH',
    )[0];
    expect(moveDownFirst).toBeDefined();
    expect(moveDownFirst.props.disabled).toBe(false);
    (moveDownFirst.props.onClick as (ev: { stopPropagation: () => void }) => void)({ stopPropagation: vi.fn() });
    expect(onReorderWatchlist).toHaveBeenCalledTimes(1);
    const reordered = onReorderWatchlist.mock.calls[0][0] as Array<{ symbol: string; sort_order: number }>;
    expect(reordered.map((x) => x.symbol)).toEqual(['SPX.US', '600519.SH', '00700.HK']);

    // Filter -> shows reorder hint, hides move buttons, and preserves filter after close/reopen
    const filterInput = findElements(
      tree,
      (el) => el.type === 'input' && el.props['data-testid'] === 'watchlist-filter-input',
    )[0];
    (filterInput.props.onChange as (ev: { target: { value: string } }) => void)({
      target: { value: 'SPX' },
    });
    tree = renderPopoverTree(props);
    const filteredHtml = renderToStaticMarkup(tree as React.ReactElement);
    expect(filteredHtml).toContain('watchlist-reorder-hint');
    expect(filteredHtml).toContain('watchlist-clear-filter-btn');
    expect(filteredHtml).not.toContain('watchlist-move-down-SPX.US');

    // Close and reopen -> filter query persists
    for (const h of listeners.get('keydown') ?? []) {
      h({ key: 'Escape' });
    }
    tree = renderPopoverTree(props);
    (findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'topbar-watchlist-btn',
    )[0].props.onClick as () => void)();
    tree = renderPopoverTree(props);
    const reopenedInput = findElements(
      tree,
      (el) => el.type === 'input' && el.props['data-testid'] === 'watchlist-filter-input',
    )[0];
    expect(reopenedInput.props.value).toBe('SPX');

    // Clear filter restores reorder buttons
    const clearBtn = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'watchlist-clear-filter-btn',
    )[0];
    (clearBtn.props.onClick as () => void)();
    tree = renderPopoverTree(props);
    expect(renderToStaticMarkup(tree as React.ReactElement)).toContain('watchlist-move-down-600519.SH');
  });

  it('skips undo overwrite when the removed symbol was re-added with newer changes (U13)', async () => {
    const emitSpy = vi.spyOn(toastMod, 'emitToast');
    apiMocks.fetchWatchlist
      .mockResolvedValueOnce({ total: 1, items: [SAMPLE_ITEMS[0]] })
      .mockResolvedValueOnce({ total: 0, items: [] })
      .mockResolvedValueOnce({
        total: 1,
        items: [{ ...SAMPLE_ITEMS[0], note: 'User newer note' }],
      });
    apiMocks.removeWatchlistItem.mockResolvedValueOnce({ deleted: true, symbol: '600519.SH' });

    renderWatchlistHook();
    await flushPromises();
    let hook = renderWatchlistHook();
    await hook.handleRemoveWatchlist('600519.SH');
    expect(emitSpy).toHaveBeenCalledTimes(1);
    const undoCb = emitSpy.mock.calls[0][0].onAction as () => Promise<void>;

    // Simulate user re-adding 600519.SH with a newer note before clicking Undo
    await hook.loadWatchlist(true);
    hook = renderWatchlistHook();
    apiMocks.addWatchlistItem.mockClear();

    await undoCb();
    expect(apiMocks.addWatchlistItem).not.toHaveBeenCalled();
    expect(emitSpy).toHaveBeenCalledTimes(2);
    expect(emitSpy.mock.calls[1][0].message).toContain('600519.SH');
    emitSpy.mockRestore();
  });
});
