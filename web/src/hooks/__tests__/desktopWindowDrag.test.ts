import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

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

import { TOPBAR_NO_DRAG_SELECTOR, TopBar, isTopbarNoDragTarget } from '../../components/TopBar';
import { useDesktopWindow } from '../useDesktopWindow';

function flushEffects() {
  const queue = runtime.pendingEffects.splice(0);
  for (const eff of queue) {
    runtime.cleanups[eff.index]?.();
    runtime.prevDeps[eff.index] = eff.deps;
    const cleanup = eff.create();
    runtime.cleanups[eff.index] = typeof cleanup === 'function' ? cleanup : undefined;
  }
}

function renderTopBar(overrides: Partial<React.ComponentProps<typeof TopBar>> = {}) {
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorRef = 0;
  runtime.cursorEffect = 0;
  const props: React.ComponentProps<typeof TopBar> = {
    indices: [],
    indexCandidates: [],
    securities: [],
    selectedSymbol: '600519.SH',
    colorScheme: 'CN',
    onColorSchemeChange: vi.fn(),
    isRefreshing: false,
    onRefresh: vi.fn(),
    onSelectSymbol: vi.fn(),
    onOpenMonitor: vi.fn(),
    onOpenUpdate: vi.fn(),
    isDesktop: true,
    onToggleMaximize: vi.fn(),
    onStartWindowDrag: vi.fn(),
    ...overrides,
  };
  return { tree: TopBar(props) as React.ReactElement<Record<string, unknown>>, props };
}

function renderDesktopHook() {
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorRef = 0;
  runtime.cursorEffect = 0;
  const res = useDesktopWindow();
  flushEffects();
  return res;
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
    if (typeof el.type === 'function' && (el.type as { name?: string }).name === 'TopbarTaskMenu') {
      const rendered = (el.type as (p: Record<string, unknown>) => React.ReactNode)(el.props);
      findElements(rendered, predicate, acc);
    }
    if (el.props?.children) findElements(el.props.children as React.ReactNode, predicate, acc);
  }
  return acc;
}

function makeFakeTarget(matchedSelector: boolean): EventTarget {
  return {
    closest: (selector: string) => (matchedSelector && selector === TOPBAR_NO_DRAG_SELECTOR ? {} : null),
  } as unknown as EventTarget;
}

describe('TopBar native window drag & useDesktopWindow sync (v0.8.7)', () => {
  const originalWindow = globalThis.window;

  beforeEach(() => {
    resetRuntime();
    vi.useFakeTimers();
  });

  afterEach(() => {
    resetRuntime();
    vi.useRealTimers();
    if (originalWindow === undefined) {
      delete (globalThis as Record<string, unknown>).window;
    } else {
      vi.stubGlobal('window', originalWindow);
    }
    vi.unstubAllGlobals();
  });

  it('starts native window drag only after 3px pointer threshold on left mousedown over blank space', () => {
    const winListeners = new Map<string, Set<EventListener>>();
    vi.stubGlobal('window', {
      innerWidth: 1600,
      addEventListener: (ev: string, fn: EventListener) => {
        if (!winListeners.has(ev)) winListeners.set(ev, new Set());
        winListeners.get(ev)!.add(fn);
      },
      removeEventListener: (ev: string, fn: EventListener) => winListeners.get(ev)?.delete(fn),
    });
    const onStartWindowDrag = vi.fn();
    const { tree } = renderTopBar({ onStartWindowDrag });
    const header = findElements(tree, (el) => el.type === 'header')[0];
    const onMouseDown = header.props.onMouseDown as (e: unknown) => void;

    // Right click & middle click ignored
    onMouseDown({ button: 2, detail: 1, clientX: 600, clientY: 18, target: makeFakeTarget(false) });
    onMouseDown({ button: 1, detail: 1, clientX: 600, clientY: 18, target: makeFakeTarget(false) });
    expect(onStartWindowDrag).not.toHaveBeenCalled();

    // Double-click's 2nd mousedown (detail >= 2) must not trigger drag
    onMouseDown({ button: 0, detail: 2, clientX: 600, clientY: 18, target: makeFakeTarget(false) });
    expect(onStartWindowDrag).not.toHaveBeenCalled();

    // Left click on blank header waits for 3px threshold before starting native drag
    onMouseDown({ button: 0, detail: 1, clientX: 640, clientY: 22, target: makeFakeTarget(false) });
    expect(onStartWindowDrag).not.toHaveBeenCalled();
    for (const fn of winListeners.get('mousemove') ?? []) {
      fn({ clientX: 641, clientY: 23, buttons: 1 } as unknown as Event);
    }
    expect(onStartWindowDrag).not.toHaveBeenCalled();

    for (const fn of winListeners.get('mousemove') ?? []) {
      fn({ clientX: 645, clientY: 22, buttons: 1 } as unknown as Event);
    }
    expect(onStartWindowDrag).toHaveBeenCalledTimes(1);
    expect(onStartWindowDrag).toHaveBeenCalledWith(0.4, 22);
    expect(winListeners.get('mousemove')?.size ?? 0).toBe(0);

    // Non-desktop mode without pywebview drag bridge ignores mousedown
    const { tree: webTree } = renderTopBar({ isDesktop: false, onStartWindowDrag });
    const webHeader = findElements(webTree, (el) => el.type === 'header')[0];
    (webHeader.props.onMouseDown as (e: unknown) => void)({
      button: 0,
      detail: 1,
      clientX: 640,
      clientY: 22,
      target: makeFakeTarget(false),
    });
    for (const fn of winListeners.get('mousemove') ?? []) {
      fn({ clientX: 650, clientY: 22, buttons: 1 } as unknown as Event);
    }
    expect(onStartWindowDrag).toHaveBeenCalledTimes(1);

    // Dynamic window.pywebview.api.start_window_drag works even before React isDesktop state flips
    vi.stubGlobal('window', {
      innerWidth: 1600,
      pywebview: { api: { start_window_drag: vi.fn() } },
      addEventListener: (ev: string, fn: EventListener) => {
        if (!winListeners.has(ev)) winListeners.set(ev, new Set());
        winListeners.get(ev)!.add(fn);
      },
      removeEventListener: (ev: string, fn: EventListener) => winListeners.get(ev)?.delete(fn),
    });
    const { tree: lateTree } = renderTopBar({ isDesktop: false, onStartWindowDrag });
    const lateHeader = findElements(lateTree, (el) => el.type === 'header')[0];
    (lateHeader.props.onMouseDown as (e: unknown) => void)({
      button: 0,
      detail: 1,
      clientX: 640,
      clientY: 22,
      target: makeFakeTarget(false),
    });
    for (const fn of winListeners.get('mousemove') ?? []) {
      fn({ clientX: 645, clientY: 22, buttons: 1 } as unknown as Event);
    }
    expect(onStartWindowDrag).toHaveBeenCalledTimes(2);
  });

  it('blocks window drag and maximize double-click on interactive / data-no-drag targets', () => {
    vi.stubGlobal('window', {
      innerWidth: 1600,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    });
    const onStartWindowDrag = vi.fn();
    const onToggleMaximize = vi.fn();
    const { tree } = renderTopBar({
      onStartWindowDrag,
      onToggleMaximize,
      activeTask: {
        task_id: 't1',
        status: 'RUNNING',
        progress_percent: 40,
        total_symbols: 2,
        completed_symbols: 1,
        failed_symbols: 0,
        message: 'sync',
      } as never,
    });

    // Verify all explicit topbar interactive controls carry data-no-drag="true"
    const noDragNodes = findElements(tree, (el) => el.props['data-no-drag'] === 'true');
    const classes = noDragNodes.map((el) => String(el.props.className || el.props['data-testid'] || ''));
    expect(classes.some((c) => c.includes('traffic-lights'))).toBe(true);
    expect(classes.some((c) => c.includes('lang-seg'))).toBe(true);
    expect(classes.some((c) => c.includes('moss-top-pill'))).toBe(true);
    expect(classes.some((c) => c.includes('search'))).toBe(true);
    expect(classes.some((c) => c.includes('mini-progress'))).toBe(true);
    expect(classes.some((c) => c.includes('btn--icon'))).toBe(true);
    expect(classes.some((c) => c.includes('btn--primary'))).toBe(true);

    // Also render full HTML to confirm TopbarIndexStrip & WatchlistPopover carry data-no-drag="true"
    const html = renderToStaticMarkup(tree);
    expect(html).toContain('class="moss-index-strip" data-no-drag="true" data-testid="topbar-index-strip"');
    expect(html).toContain('data-testid="topbar-watchlist-btn" data-no-drag="true"');
    expect(html).not.toContain('pywebview-' + 'drag-region');
    expect(html).not.toContain('moss-topbar_' + '_drag');

    // Interactive targets block both mousedown drag and dblclick maximize
    const header = findElements(tree, (el) => el.type === 'header')[0];
    const noDragTarget = makeFakeTarget(true);
    expect(isTopbarNoDragTarget(noDragTarget)).toBe(true);

    (header.props.onMouseDown as (e: unknown) => void)({
      button: 0,
      detail: 1,
      clientX: 120,
      clientY: 20,
      target: noDragTarget,
    });
    (header.props.onDoubleClick as (e: unknown) => void)({ target: noDragTarget });
    expect(onStartWindowDrag).not.toHaveBeenCalled();
    expect(onToggleMaximize).not.toHaveBeenCalled();

    // Double-click on blank space triggers toggleMaximize
    (header.props.onDoubleClick as (e: unknown) => void)({ target: makeFakeTarget(false) });
    expect(onToggleMaximize).toHaveBeenCalledTimes(1);
  });

  it('syncs isWindowMaximized from start_window_drag and debounced resize / focus events', async () => {
    const listeners = new Map<string, Set<EventListener>>();
    const docListeners = new Map<string, Set<EventListener>>();
    const startWindowDragApi = vi.fn().mockResolvedValue({ ok: true, is_maximized: false });
    const syncWindowStateApi = vi
      .fn()
      .mockResolvedValueOnce({ ok: true, is_maximized: true })
      .mockResolvedValueOnce({ ok: true, is_maximized: false });
    const getDesktopContextApi = vi.fn().mockResolvedValue({
      is_desktop: true,
      api_token: 'tok',
      is_maximized: true,
      logs_dir: 'logs',
    });

    vi.stubGlobal('document', {
      hidden: false,
      addEventListener: (ev: string, fn: EventListener) => {
        if (!docListeners.has(ev)) docListeners.set(ev, new Set());
        docListeners.get(ev)!.add(fn);
      },
      removeEventListener: (ev: string, fn: EventListener) => docListeners.get(ev)?.delete(fn),
    });

    vi.stubGlobal('window', {
      location: { search: '?desktop=1' },
      pywebview: {
        api: {
          get_desktop_context: getDesktopContextApi,
          start_window_drag: startWindowDragApi,
          sync_window_state: syncWindowStateApi,
        },
      },
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
      addEventListener: (ev: string, fn: EventListener) => {
        if (!listeners.has(ev)) listeners.set(ev, new Set());
        listeners.get(ev)!.add(fn);
      },
      removeEventListener: (ev: string, fn: EventListener) => listeners.get(ev)?.delete(fn),
    });

    let state = renderDesktopHook();
    await Promise.resolve();
    await Promise.resolve();
    state = renderDesktopHook();
    expect(state.isDesktop).toBe(true);
    expect(state.isWindowMaximized).toBe(true);

    // Dragging un-maximizes and syncs boolean response immediately
    state.handleStartWindowDrag(0.5, 24);
    await Promise.resolve();
    await Promise.resolve();
    expect(startWindowDragApi).toHaveBeenCalledWith(0.5, 24);
    state = renderDesktopHook();
    expect(state.isWindowMaximized).toBe(false);

    // Resize debounces 150ms before calling sync_window_state()
    for (const fn of listeners.get('resize') ?? []) fn(new Event('resize'));
    expect(syncWindowStateApi).toHaveBeenCalledTimes(0);
    vi.advanceTimersByTime(149);
    expect(syncWindowStateApi).toHaveBeenCalledTimes(0);
    vi.advanceTimersByTime(1);
    await Promise.resolve();
    await Promise.resolve();
    expect(syncWindowStateApi).toHaveBeenCalledTimes(1);
    state = renderDesktopHook();
    expect(state.isWindowMaximized).toBe(true);

    // Focus also reconciles state
    for (const fn of listeners.get('focus') ?? []) fn(new Event('focus'));
    await Promise.resolve();
    await Promise.resolve();
    expect(syncWindowStateApi).toHaveBeenCalledTimes(2);
    state = renderDesktopHook();
    expect(state.isWindowMaximized).toBe(false);

    // Cleanup removes listeners and clears pending resize timer
    for (const fn of listeners.get('resize') ?? []) fn(new Event('resize'));
    resetRuntime();
    vi.advanceTimersByTime(200);
    expect(syncWindowStateApi).toHaveBeenCalledTimes(2);
    expect((listeners.get('resize')?.size ?? 0)).toBe(0);
    expect((listeners.get('focus')?.size ?? 0)).toBe(0);
  });
});
