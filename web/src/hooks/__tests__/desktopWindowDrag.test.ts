import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  findElements as findHookElements,
  type HookRuntimeInstance,
} from '../../test-utils/hookRuntime';

const rt = vi.hoisted(() => ({ current: undefined as unknown as HookRuntimeInstance }));
const resetRuntime = () => rt.current.reset();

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
  const { createHookRuntime } = await vi.importActual<typeof import('../../test-utils/hookRuntime')>(
    '../../test-utils/hookRuntime',
  );
  rt.current = createHookRuntime({ effectTiming: 'deferred' });
  return { ...actual, ...rt.current.hooks };
});

import { TOPBAR_NO_DRAG_SELECTOR, TopBar, isTopbarNoDragTarget } from '../../components/TopBar';
import { useDesktopWindow } from '../useDesktopWindow';

function renderTopBar(overrides: Partial<React.ComponentProps<typeof TopBar>> = {}) {
  rt.current.beginRender();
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
  return rt.current.render(() => useDesktopWindow());
}

function findElements(
  node: React.ReactNode,
  predicate: (el: React.ReactElement<Record<string, unknown>>) => boolean,
): Array<React.ReactElement<Record<string, unknown>>> {
  return findHookElements<React.ReactElement<Record<string, unknown>>>(
    node,
    (el) => React.isValidElement(el) && predicate(el),
    (el) =>
      React.isValidElement(el) &&
      typeof el.type === 'function' &&
      (el.type as { name?: string }).name === 'TopbarTaskMenu'
        ? (el.type as (p: Record<string, unknown>) => React.ReactNode)(el.props)
        : undefined,
  );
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

    // Also render full HTML to confirm interactive controls inside TopbarIndexStrip & WatchlistPopover carry data-no-drag="true"
    // while the outer strip container remains draggable across empty header space.
    const html = renderToStaticMarkup(tree);
    expect(html).toContain('class="moss-index-strip" data-testid="topbar-index-strip"');
    expect(html).toContain('data-no-drag="true" data-testid="topbar-index-add-btn"');
    expect(html).toContain('data-no-drag="true" data-testid="topbar-indices-empty"');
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
