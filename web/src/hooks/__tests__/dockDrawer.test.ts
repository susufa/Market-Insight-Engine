import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import {
  createMemoryStorage,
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

import { UI_PREF_KEYS, useUiPreferences } from '../useUiPreferences';
import {
  DockToggleBar,
  isEditableShortcutTarget,
  shouldToggleDockOnKeydown,
} from '../../components/DockToggleBar';
import type { DockTabId } from '../../components/InsightDock';

function renderPrefs() {
  return rt.current.render(() => useUiPreferences());
}

function findElements(
  node: React.ReactNode,
  predicate: (el: React.ReactElement<Record<string, unknown>>) => boolean,
): Array<React.ReactElement<Record<string, unknown>>> {
  return findHookElements<React.ReactElement<Record<string, unknown>>>(node, (el) =>
    React.isValidElement(el) && predicate(el),
  );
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
