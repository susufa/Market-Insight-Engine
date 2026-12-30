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

const apiMocks = vi.hoisted(() => ({
  fetchSystemInfo: vi.fn(),
  fetchSystemOverview: vi.fn(),
  fetchStorageStats: vi.fn(),
  compactStorage: vi.fn(),
  pruneIntradayStorage: vi.fn(),
  fetchPortfolioRiskConfig: vi.fn(),
  updatePortfolioRiskConfig: vi.fn(),
  fetchNewsConfig: vi.fn(),
  fetchLlmConfig: vi.fn(),
  fetchProviderConfig: vi.fn(),
  updateProviderConfig: vi.fn(),
  testProviderConnection: vi.fn(),
  fetchHealth: vi.fn(),
  clearSystemCache: vi.fn(),
  exportSystemLogs: vi.fn(),
  updateNewsConfig: vi.fn(),
  updateLlmConfig: vi.fn(),
  testNewsSource: vi.fn(),
  testLlmConnection: vi.fn(),
  clearLlmConfig: vi.fn(),
}));

vi.mock('../../api', () => apiMocks);

const setLocaleMock = vi.fn();

vi.mock('../../i18n/I18nContext', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../i18n/I18nContext')>();
  return {
    ...actual,
    useI18n: () => ({
      locale: 'zh-CN' as const,
      setLocale: setLocaleMock,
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

import {
  SETTINGS_TABS,
  SettingsPage,
  refreshCustomThemeStylesheet,
  type SettingsPageProps,
} from '../../components/SettingsPage';
import type { SettingsTabId } from '../../types';

function renderSettings(props: SettingsPageProps): React.ReactNode {
  runtime.cursorState = 0;
  runtime.cursorCallback = 0;
  runtime.cursorEffect = 0;
  const tree = SettingsPage(props) as React.ReactNode;
  const queue = runtime.pendingEffects.splice(0);
  for (const eff of queue) {
    runtime.prevDeps[eff.index] = eff.deps;
    eff.create();
  }
  return tree;
}

async function flushPromises() {
  await Promise.resolve();
  await Promise.resolve();
  await Promise.resolve();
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
    if (
      typeof el.type === 'function' &&
      (el.type as { name?: string }).name === 'SettingsAppearanceTab'
    ) {
      const rendered = (el.type as (p: Record<string, unknown>) => React.ReactNode)(el.props);
      findElements(rendered, predicate, acc);
    }
    if (el.props?.children) {
      findElements(el.props.children as React.ReactNode, predicate, acc);
    }
  }
  return acc;
}

function makeBaseProps(overrides: Partial<SettingsPageProps> = {}): SettingsPageProps {
  return {
    activeTab: 'appearance',
    onTabChange: vi.fn(),
    onBackToMarket: vi.fn(),
    theme: 'dark',
    onToggleTheme: vi.fn(),
    colorScheme: 'CN',
    onColorSchemeChange: vi.fn(),
    fontScale: 'standard',
    onFontScaleChange: vi.fn(),
    dockCollapsed: true,
    onDockCollapsedChange: vi.fn(),
    health: 'live',
    onHealthUpdate: vi.fn(),
    isDesktop: false,
    onResetDefaultIndices: vi.fn().mockResolvedValue(undefined),
    ...overrides,
  };
}

describe('SettingsPage unified 5-tab settings center (v0.8.6)', () => {
  beforeEach(() => {
    resetRuntime();
    vi.clearAllMocks();
    vi.stubGlobal('__APP_VERSION__', '0.8.6');
    vi.stubGlobal('window', { pywebview: undefined });
    vi.stubGlobal('document', {
      head: { appendChild: vi.fn() },
      querySelectorAll: vi.fn(() => []),
      createElement: vi.fn(() => ({ rel: '', href: '' })),
    });

    apiMocks.fetchSystemInfo.mockResolvedValue({
      version: '0.8.6',
      step: '0.8.6',
      env: 'development',
      python_version: '3.11.9',
      platform: 'Windows',
      data_root: 'data',
      gpu_enabled: false,
      max_worker_threads: 4,
      custom_theme_active: true,
      custom_theme_path: 'config/custom_theme.css',
      effective_io_profile: 'hdd',
      em_cooldown_seconds: 300,
      proxy_configured: true,
    });
    apiMocks.fetchSystemOverview.mockResolvedValue({
      cached_securities_count: 5755,
      covered_symbols_count: 12,
      latest_bar_date: '2026-07-15',
      watchlist_count: 3,
      providers: { akshare: { enabled: true, configured: true } },
    });
    apiMocks.fetchStorageStats.mockResolvedValue({
      io_profile: 'auto',
      effective_io_profile: 'hdd',
      hot_files: 4,
      hot_size_mb: 1.5,
      cold_files: 64,
      cold_size_mb: 18.2,
      legacy_files: 0,
      legacy_size_mb: 0,
      sqlite_size_mb: 2.1,
      total_parquet_files: 68,
      total_size_mb: 19.7,
      total_size_gb: 0.02,
      disk_quota_gb: 20,
      quota_usage_pct: 0.1,
      quota_exceeded: false,
      hot_retention_days: 30,
      cold_bucket_count: 64,
      compression: 'zstd',
      queue_depth: 0,
      write_queue_running: true,
      intraday: {
        file_count: 2,
        symbol_count: 2,
        symbols: ['600519.SH', '000001.SH'],
        size_mb: 0.4,
        retention_days: 30,
        retention_1m_days: 5,
        max_symbols: 50,
        max_total_mb: 256,
        on_demand_only: true,
      },
    });
    apiMocks.fetchPortfolioRiskConfig.mockResolvedValue({
      max_single_weight_pct: '30.00',
      max_sector_weight_pct: '50.00',
      updated_at: '2026-07-15T00:00:00Z',
    });
    apiMocks.fetchNewsConfig.mockResolvedValue({
      providers: [],
      retention_days: 90,
      has_cloud_llm_ready: false,
    });
    apiMocks.fetchLlmConfig.mockResolvedValue({
      enabled: false,
      preset_id: 'deepseek',
      base_url: 'https://api.deepseek.com/v1',
      model_name: 'deepseek-chat',
      has_api_key: false,
      presets: [],
    });
    apiMocks.fetchProviderConfig.mockResolvedValue({
      akshare: { enabled: true },
      yahoo: { enabled: true, proxy_url: '' },
      tushare: { enabled: false, token_configured: false, token_masked: null },
      custom: { enabled: false, base_url: '', token_configured: false, token_masked: null },
      network: { http_proxy: '', https_proxy: '', ca_bundle_path: '' },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders all 5 category tabs and supports deep-link switching via activeTab & onTabChange', () => {
    expect(SETTINGS_TABS.map((tab) => tab.id)).toEqual([
      'appearance',
      'providers',
      'news_llm',
      'storage_risk',
      'schedules',
      'quality',
      'security',
      'system',
    ]);

    const onTabChange = vi.fn();
    const tree = renderSettings(makeBaseProps({ activeTab: 'appearance', onTabChange }));
    for (const tab of SETTINGS_TABS) {
      const btns = findElements(
        tree,
        (el) => el.type === 'button' && el.props['data-testid'] === `settings-tab-${tab.id}`,
      );
      expect(btns).toHaveLength(1);
    }

    const provTabBtn = findElements(
      tree,
      (el) => el.props['data-testid'] === 'settings-tab-providers',
    )[0];
    (provTabBtn.props.onClick as () => void)();
    expect(onTabChange).toHaveBeenCalledWith('providers');

    const tabsToCheck: SettingsTabId[] = [
      'providers',
      'news_llm',
      'storage_risk',
      'schedules',
      'quality',
      'security',
      'system',
    ];
    for (const tabId of tabsToCheck) {
      resetRuntime();
      const html = renderToStaticMarkup(
        React.createElement(SettingsPage, makeBaseProps({ activeTab: tabId })),
      );
      expect(html).toContain(`settings-panel-${tabId}`);
    }
  });

  it('toggles theme, color scheme, locale, fontScale, dockCollapsed, and reloads custom CSS', async () => {
    const props = makeBaseProps({ activeTab: 'appearance' });
    renderSettings(props);
    await flushPromises();
    const tree = renderSettings(props);

    (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-theme-light')[0].props
        .onClick as () => void
    )();
    expect(props.onToggleTheme).toHaveBeenCalledTimes(1);

    (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-color-intl')[0].props
        .onClick as () => void
    )();
    expect(props.onColorSchemeChange).toHaveBeenCalledWith('INTL');

    (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-locale-en-US')[0].props
        .onClick as () => void
    )();
    expect(setLocaleMock).toHaveBeenCalledWith('en-US');

    (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-font-comfortable')[0].props
        .onClick as () => void
    )();
    expect(props.onFontScaleChange).toHaveBeenCalledWith('comfortable');

    const appHtml = renderToStaticMarkup(tree as React.ReactElement);
    expect(appHtml).not.toContain('settings-back-market-btn');

    (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-dock-toggle')[0].props
        .onClick as () => void
    )();
    expect(props.onDockCollapsedChange).toHaveBeenCalledWith(false);

    resetRuntime();
    const expandedProps = makeBaseProps({ activeTab: 'appearance', dockCollapsed: false });
    renderSettings(expandedProps);
    await flushPromises();
    const expandedTree = renderSettings(expandedProps);
    (
      findElements(expandedTree, (el) => el.props['data-testid'] === 'settings-dock-reset')[0].props
        .onClick as () => void
    )();
    expect(expandedProps.onDockCollapsedChange).toHaveBeenCalledWith(true);

    const existingLink = { href: '/ui/custom-theme.css', getAttribute: () => '/ui/custom-theme.css' };
    vi.stubGlobal('document', {
      head: { appendChild: vi.fn() },
      querySelectorAll: vi.fn(() => [existingLink]),
    });
    const nextHref = refreshCustomThemeStylesheet();
    expect(nextHref).toContain('custom-theme.css?t=');
    expect(existingLink.href).toBe(nextHref);
  });

  it('renders embedded DRY forms under providers & news_llm tabs', async () => {
    const provProps = makeBaseProps({ activeTab: 'providers' });
    renderSettings(provProps);
    await flushPromises();
    const provHtml = renderToStaticMarkup(
      React.createElement(SettingsPage, provProps),
    );
    expect(provHtml).toContain('provider-settings-form-page');
    expect(provHtml).toContain('300s');

    resetRuntime();
    const newsProps = makeBaseProps({ activeTab: 'news_llm' });
    renderSettings(newsProps);
    await flushPromises();
    const newsHtml = renderToStaticMarkup(
      React.createElement(SettingsPage, newsProps),
    );
    expect(newsHtml).toContain('news-llm-settings-page-form');
  });

  it('renders storage metrics, compacts/prunes storage, and saves/resets risk thresholds', async () => {
    apiMocks.compactStorage.mockResolvedValueOnce({
      status: 'completed',
      compacted_hot_files: 4,
      migrated_legacy_files: 0,
      cold_buckets_written: 4,
      rows_compacted: 120,
      remaining_hot_files: 0,
      before_files: 68,
      after_files: 64,
      duration_ms: 42,
      compacted_at: '2026-07-15T01:00:00Z',
    });
    apiMocks.updatePortfolioRiskConfig.mockResolvedValueOnce({
      max_single_weight_pct: '30.00',
      max_sector_weight_pct: '50.00',
      updated_at: '2026-07-15T01:05:00Z',
    });

    const props = makeBaseProps({ activeTab: 'storage_risk' });
    renderSettings(props);
    await flushPromises();
    const tree = renderSettings(props);

    const html = renderToStaticMarkup(tree as React.ReactElement);
    expect(html).toContain('HDD');
    expect(html).toContain('settings-compact-storage-btn');

    await (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-compact-storage-btn')[0]
        .props.onClick as () => Promise<void>
    )();
    expect(apiMocks.compactStorage).toHaveBeenCalledWith(false);

    await (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-reset-risk-btn')[0].props
        .onClick as () => Promise<void>
    )();
    expect(apiMocks.updatePortfolioRiskConfig).toHaveBeenCalledWith({
      max_single_weight_pct: '30.00',
      max_sector_weight_pct: '50.00',
    });
  });

  it('clears backend memory caches, resets topbar indices, and probes health in system tab', async () => {
    apiMocks.clearSystemCache.mockResolvedValueOnce({
      status: 'completed',
      bars_cache_cleared: 2,
      analytics_cache_cleared: 3,
      sqlite_read_cache_cleared: 1,
      cleared_entries: 6,
      cleared_at: '2026-07-15T02:00:00Z',
    });
    apiMocks.fetchHealth.mockResolvedValueOnce({
      status: 'ok',
      timestamp: '2026-07-15T02:00:01Z',
      version: '0.8.6',
      step: '0.8.6',
    });

    const props = makeBaseProps({ activeTab: 'system' });
    renderSettings(props);
    await flushPromises();
    let tree = renderSettings(props);

    await (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-clear-cache-btn')[0].props
        .onClick as () => Promise<void>
    )();
    expect(apiMocks.clearSystemCache).toHaveBeenCalledTimes(1);

    tree = renderSettings(props);
    const afterCacheHtml = renderToStaticMarkup(tree as React.ReactElement);
    expect(afterCacheHtml).toContain('settings-cache-clear-summary');

    await (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-reset-indices-btn')[0].props
        .onClick as () => Promise<void>
    )();
    expect(props.onResetDefaultIndices).toHaveBeenCalledTimes(1);

    await (
      findElements(tree, (el) => el.props['data-testid'] === 'settings-probe-health-btn')[0].props
        .onClick as () => Promise<void>
    )();
    expect(props.onHealthUpdate).toHaveBeenCalledWith('live');
  });
});
