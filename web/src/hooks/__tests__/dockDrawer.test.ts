import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

interface HookRuntime {
  states: unknown[];
  callbacks: Array<{ deps?: unknown[]; fn: unknown }>;
  pendingEffects: Array<{ index: number; deps?: unknown[]; create: () => void | (() => void) }>;
  prevDeps: Array<unknown[] | undefined>;
  cursorState: number;
  cursorCallback: number;
  cursorEffect: number;
}

const runtime: HookRuntime = {
  states: [],
  callbacks: [],
  pendingEffects: [],
  prevDeps: [],
  cursorState: 0,
  cursorCallback: 0,
  cursorEffect: 0,
};

function depsChanged(prev?: unknown[], next?: unknown[]): boolean {
  if (prev === undefined || next === undefined) return true;
  if (prev.length !== next.length) return true;
  return next.some((d, i) => !Object.is(d, prev[i]));
}

function resetRuntime() {
  runtime.states = [];
  runtime.callbacks = [];
  runtime.pendingEffects = [];
  runtime.prevDeps = [];
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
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
    useEffect: (create: () => void | (() => void), deps?: unknown[]) => {
      const idx = runtime.cursorEffect++;
      if (!(idx in runtime.prevDeps) || depsChanged(runtime.prevDeps[idx], deps)) {
        runtime.pendingEffects.push({ index: idx, deps, create });
      }
    },
  };
});

import { UI_PREF_KEYS, useUiPreferences } from '../useUiPreferences';
import {
  DockToggleBar,
  isEditableShortcutTarget,
  shouldToggleDockOnKeydown,
} from '../../components/DockToggleBar';
import type { DockTabId } from '../../components/InsightDock';

function renderPrefs() {
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
  runtime.cursorEffect = 0;
  const res = useUiPreferences();
  const queue = runtime.pendingEffects.splice(0);
  for (const eff of queue) {
    runtime.prevDeps[eff.index] = eff.deps;
    eff.create();
  }
  return res;
}

function createMemoryStorage(initial: Record<string, string> = {}) {
  const map = new Map<string, string>(Object.entries(initial));
  return {
    getItem: (key: string) => (map.has(key) ? map.get(key)! : null),
    setItem: (key: string, val: string) => {
      map.set(key, String(val));
    },
    removeItem: (key: string) => {
      map.delete(key);
    },
    clear: () => map.clear(),
    key: (i: number) => Array.from(map.keys())[i] ?? null,
    get length() {
      return map.size;
    },
  } as Storage;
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

describe('DockToggleBar & dockCollapsed drawer integration', () => {
  beforeEach(() => {
    resetRuntime();
    vi.stubGlobal('document', { documentElement: { dataset: {} } });
    vi.stubGlobal('window', { localStorage: createMemoryStorage() });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('defaults dockCollapsed to true and persists toggled state across remounts', () => {
    const storage = createMemoryStorage();
    vi.stubGlobal('window', { localStorage: storage });

    let prefs = renderPrefs();
    expect(prefs.dockCollapsed).toBe(true);

    prefs.toggleDockCollapsed();
    prefs = renderPrefs();
    expect(prefs.dockCollapsed).toBe(false);
    expect(storage.getItem(UI_PREF_KEYS.dockCollapsed)).toBe('false');

    // Simulate page reload / component remount
    resetRuntime();
    const remounted = renderPrefs();
    expect(remounted.dockCollapsed).toBe(false);

    remounted.toggleDockCollapsed();
    const restored = renderPrefs();
    expect(restored.dockCollapsed).toBe(true);
    expect(storage.getItem(UI_PREF_KEYS.dockCollapsed)).toBe('true');
  });

  it('renders expanded vs collapsed copy and active-tab summary badge across all 4 tabs', () => {
    const expandedHtml = renderToStaticMarkup(
      React.createElement(DockToggleBar, {
        collapsed: false,
        activeTab: 'breadth',
        onToggle: vi.fn(),
      }),
    );
    expect(expandedHtml).toContain('aria-expanded="true"');
    expect(expandedHtml).toContain('收起分析面板');
    expect(expandedHtml).not.toContain('dock-toggle-active-badge');

    const tabExpectations: Array<[DockTabId, string]> = [
      ['breadth', '01 广度与轮动'],
      ['overview', '02 盘口与指标'],
      ['relative', '03 相对表现'],
      ['governance', '04 数据质量'],
    ];

    for (const [tabId, expectedBadge] of tabExpectations) {
      const collapsedHtml = renderToStaticMarkup(
        React.createElement(DockToggleBar, {
          collapsed: true,
          activeTab: tabId,
          onToggle: vi.fn(),
        }),
      );
      expect(collapsedHtml).toContain('aria-expanded="false"');
      expect(collapsedHtml).toContain('展开分析面板（宽度 / 指标 / 相对 / 质量）');
      expect(collapsedHtml).toContain('dock-toggle-active-badge');
      expect(collapsedHtml).toContain(expectedBadge);
    }
  });

  it('supports single click toggle, empty-bar double click, and prevents triple toggle on button dblclick', () => {
    const onToggle = vi.fn();
    const tree = DockToggleBar({
      collapsed: false,
      activeTab: 'overview',
      onToggle,
    }) as React.ReactNode;

    const bar = findElements(
      tree,
      (el) => el.props['data-testid'] === 'dock-toggle-bar',
    )[0];
    const btn = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'dock-drawer-toggle',
    )[0];

    (btn.props.onClick as () => void)();
    expect(onToggle).toHaveBeenCalledTimes(1);

    const stopPropagation = vi.fn();
    (btn.props.onDoubleClick as (ev: { stopPropagation: () => void }) => void)({ stopPropagation });
    expect(stopPropagation).toHaveBeenCalledTimes(1);
    expect(onToggle).toHaveBeenCalledTimes(1);

    (bar.props.onDoubleClick as () => void)();
    expect(onToggle).toHaveBeenCalledTimes(2);
  });

  it('handles Ctrl+J / Meta+J shortcut only on market page outside editable inputs', () => {
    const baseEvent = {
      key: 'j',
      ctrlKey: true,
      metaKey: false,
      altKey: false,
      shiftKey: false,
      target: { tagName: 'DIV', isContentEditable: false },
    };
    expect(shouldToggleDockOnKeydown(baseEvent, 'market')).toBe(true);
    expect(shouldToggleDockOnKeydown({ ...baseEvent, key: 'J', ctrlKey: false, metaKey: true }, 'market')).toBe(true);

    // Ignored on non-market pages
    expect(shouldToggleDockOnKeydown(baseEvent, 'news')).toBe(false);
    expect(shouldToggleDockOnKeydown(baseEvent, 'portfolio')).toBe(false);
    expect(shouldToggleDockOnKeydown(baseEvent, 'logs')).toBe(false);

    // Ignored when modifiers don't match
    expect(shouldToggleDockOnKeydown({ ...baseEvent, shiftKey: true }, 'market')).toBe(false);
    expect(shouldToggleDockOnKeydown({ ...baseEvent, altKey: true }, 'market')).toBe(false);
    expect(shouldToggleDockOnKeydown({ ...baseEvent, ctrlKey: false, metaKey: false }, 'market')).toBe(false);

    // Ignored inside inputs/textareas/selects/contentEditable
    expect(isEditableShortcutTarget({ tagName: 'INPUT' })).toBe(true);
    expect(isEditableShortcutTarget({ tagName: 'TEXTAREA' })).toBe(true);
    expect(isEditableShortcutTarget({ tagName: 'SELECT' })).toBe(true);
    expect(isEditableShortcutTarget({ tagName: 'DIV', isContentEditable: true })).toBe(true);
    expect(
      shouldToggleDockOnKeydown({ ...baseEvent, target: { tagName: 'INPUT' } as unknown as EventTarget }, 'market'),
    ).toBe(false);
  });

  it('binds toggle handler accurately with UI state lifecycle', () => {
    const toggleFn = vi.fn(() => {
      const cur = renderPrefs();
      cur.toggleDockCollapsed();
    });
    const tree = DockToggleBar({
      collapsed: renderPrefs().dockCollapsed,
      activeTab: 'relative',
      onToggle: toggleFn,
    }) as React.ReactNode;
    const btn = findElements(
      tree,
      (el) => el.type === 'button' && el.props['data-testid'] === 'dock-drawer-toggle',
    )[0];
    (btn.props.onClick as () => void)();
    expect(toggleFn).toHaveBeenCalledTimes(1);
    expect(renderPrefs().dockCollapsed).toBe(false);
  });
});
