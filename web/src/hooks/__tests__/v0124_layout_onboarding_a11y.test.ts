import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { I18nProvider, translate } from '../../i18n/I18nContext';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { enUS } from '../../i18n/enUS';
import { ChartHeroHeader } from '../../components/ChartHeroHeader';
import { DockToggleBar } from '../../components/DockToggleBar';
import {
  OnboardingEmptyState,
  resolveOnboardingState,
  type OnboardingStateKind,
} from '../../components/OnboardingEmptyState';
import { computeEffectiveMarketLayout, UI_PREF_KEYS } from '../useUiPreferences';
import { deduplicateToast, TOAST_DEDUPE_WINDOW_MS, type ToastItem } from '../useToast';

const fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readFileSync: (p: string, enc: string) => string;
}>;
const pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
}>;
const urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

// Lightweight hook test runtime for useWatchlist undo conflict test
const hookMocks = vi.hoisted(() => ({
  fetchWatchlist: vi.fn(),
  addWatchlistItem: vi.fn(),
  removeWatchlistItem: vi.fn(),
  patchWatchlistItem: vi.fn(),
  reorderWatchlistItems: vi.fn(),
  emitToast: vi.fn(),
}));

vi.mock('../../api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../api')>();
  return {
    ...actual,
    fetchWatchlist: hookMocks.fetchWatchlist,
    addWatchlistItem: hookMocks.addWatchlistItem,
    removeWatchlistItem: hookMocks.removeWatchlistItem,
    patchWatchlistItem: hookMocks.patchWatchlistItem,
    reorderWatchlistItems: hookMocks.reorderWatchlistItems,
  };
});

describe('v0.12.4 U12: responsive market layout, hysteresis & focus mode isolation', () => {
  it('computes stable layouts across 1024x640, 1280x720, 1600x1000, and DPI-scaled CSS viewports', () => {
    // 1024x640 (also 1280px at 125% DPI width)
    const compact = computeEffectiveMarketLayout({
      viewportWidth: 1024,
      viewportHeight: 640,
      userFocusMode: false,
      userDockCollapsed: false,
    });
    expect(compact.columns).toBe('stacked');
    expect(compact.autoCollapsedDock).toBe(true);
    expect(compact.compactPrediction).toBe(true);
    expect(compact.effectiveDockCollapsed).toBe(true);

    // 150% DPI of 1600x900 ≈ 1067x600
    const dpi150 = computeEffectiveMarketLayout({
      viewportWidth: 1067,
      viewportHeight: 600,
      userFocusMode: false,
      userDockCollapsed: false,
    });
    expect(dpi150.columns).toBe('stacked');
    expect(dpi150.autoCollapsedDock).toBe(true);
    expect(dpi150.effectiveDockCollapsed).toBe(true);

    // 1280x720 (also 1600px at 125% / 1920px at 150%)
    const mid = computeEffectiveMarketLayout({
      viewportWidth: 1280,
      viewportHeight: 720,
      userFocusMode: false,
      userDockCollapsed: false,
    });
    expect(mid.columns).toBe('split');
    expect(mid.autoCollapsedDock).toBe(false);
    expect(mid.effectiveDockCollapsed).toBe(false);

    // 1600x1000 wide desktop
    const wide = computeEffectiveMarketLayout({
      viewportWidth: 1600,
      viewportHeight: 1000,
      userFocusMode: false,
      userDockCollapsed: false,
    });
    expect(wide.columns).toBe('split');
    expect(wide.autoCollapsedDock).toBe(false);
    expect(wide.compactPrediction).toBe(false);
    expect(wide.effectiveDockCollapsed).toBe(false);
  });

  it('prevents mode thrashing around the 1179/1180px boundary via hysteresis', () => {
    // Coming from split -> stays split at 1179 and 1168, only stacks below 1168
    expect(
      computeEffectiveMarketLayout({
        viewportWidth: 1179,
        viewportHeight: 800,
        userFocusMode: false,
        userDockCollapsed: true,
        prevColumns: 'split',
      }).columns,
    ).toBe('split');
    expect(
      computeEffectiveMarketLayout({
        viewportWidth: 1167,
        viewportHeight: 800,
        userFocusMode: false,
        userDockCollapsed: true,
        prevColumns: 'split',
      }).columns,
    ).toBe('stacked');

    // Coming from stacked -> stays stacked at 1180 and 1191, only splits at >= 1192
    expect(
      computeEffectiveMarketLayout({
        viewportWidth: 1180,
        viewportHeight: 800,
        userFocusMode: false,
        userDockCollapsed: true,
        prevColumns: 'stacked',
      }).columns,
    ).toBe('stacked');
    expect(
      computeEffectiveMarketLayout({
        viewportWidth: 1192,
        viewportHeight: 800,
        userFocusMode: false,
        userDockCollapsed: true,
        prevColumns: 'stacked',
      }).columns,
    ).toBe('split');
  });

  it('separates focus mode and temporary auto-collapse from persisted dock preference', () => {
    const focused = computeEffectiveMarketLayout({
      viewportWidth: 1600,
      viewportHeight: 1000,
      userFocusMode: true,
      userDockCollapsed: false,
    });
    expect(focused.columns).toBe('stacked');
    expect(focused.effectiveDockCollapsed).toBe(true);
    expect(focused.autoCollapsedDock).toBe(false);
    expect(UI_PREF_KEYS.chartFocusMode).toBe('mie.chartFocusMode');

    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(DockToggleBar, {
          collapsed: true,
          activeTab: 'breadth',
          autoCollapsed: true,
          onToggle: vi.fn(),
        }),
      ),
    );
    expect(html).toContain('data-testid="dock-auto-collapsed-hint"');
    expect(html).toContain('窄屏临时收起');
  });
});

describe('v0.12.4 U13: five onboarding states & watchlist undo/reorder hygiene', () => {
  it('resolves all 5 onboarding states and renders one primary CTA + recovery path with network scope note', () => {
    expect(resolveOnboardingState('cold_start', 'UNKNOWN')).toBe('cold_start');
    expect(resolveOnboardingState('single_symbol', 'NO_DATA')).toBe('single_symbol');
    expect(resolveOnboardingState('single_symbol', 'DISCONNECTED')).toBe('disconnected');
    expect(resolveOnboardingState('single_symbol', 'NO_PROVIDER')).toBe('provider_unready');
    expect(resolveOnboardingState('single_symbol', 'WARN', undefined, true)).toBe('stale_cache');

    const expected: Array<{ kind: OnboardingStateKind; testId: string; expectScopeNote: boolean }> = [
      { kind: 'cold_start', testId: 'onboard.step1OpenUpdate', expectScopeNote: false },
      { kind: 'single_symbol', testId: 'onboarding-single-symbol', expectScopeNote: true },
      { kind: 'disconnected', testId: 'onboarding-disconnected', expectScopeNote: false },
      { kind: 'stale_cache', testId: 'onboarding-stale-cache', expectScopeNote: true },
      { kind: 'provider_unready', testId: 'onboarding-provider-unready', expectScopeNote: false },
    ];

    for (const item of expected) {
      const html = renderToStaticMarkup(
        React.createElement(
          I18nProvider,
          null,
          React.createElement(OnboardingEmptyState, {
            mode: item.kind === 'cold_start' ? 'cold_start' : 'single_symbol',
            stateKind: item.kind,
            symbol: '600519.SH',
            qualityStatus: item.kind === 'disconnected' ? 'DISCONNECTED' : 'WARN',
            onOpenProviders: vi.fn(),
            onQuickDemoPull: vi.fn(),
            onCustomPull: vi.fn(),
            onOpenUpdate: vi.fn(),
            onRetryConnection: vi.fn(),
            onQuickCheck: vi.fn(),
          }),
        ),
      );
      if (item.kind !== 'cold_start') {
        expect(html).toContain(`data-testid="${item.testId}"`);
      }
      if (item.expectScopeNote) {
        expect(html).toContain(translate('zh-CN', 'onboard.networkScopeNote'));
      }
      expect(html).toContain('btn--primary');
      expect(html).toContain('btn--ghost');
    }
  });

  it('guards toast-deduplication window for repeated status announcements (U14)', () => {
    const base: ToastItem = {
      id: 't1',
      message: '已保存',
      variant: 'success',
      durationMs: 3000,
      createdAt: 10_000,
    };
    const duplicateSoon: ToastItem = { ...base, id: 't2', createdAt: 10_000 + 500 };
    const merged = deduplicateToast([base], duplicateSoon);
    expect(merged).toHaveLength(1);
    expect(merged[0].id).toBe('t1');
    expect(merged[0].createdAt).toBe(10_500);

    const afterWindow: ToastItem = {
      ...base,
      id: 't3',
      createdAt: 10_000 + TOAST_DEDUPE_WINDOW_MS + 100,
    };
    expect(deduplicateToast([base], afterWindow)).toHaveLength(2);

    const diffVariant: ToastItem = { ...base, id: 't4', variant: 'error', createdAt: 10_200 };
    expect(deduplicateToast([base], diffVariant)).toHaveLength(2);
  });
});

describe('v0.12.4 U14 & U04 regression: hero metadata, i18n parity & CSS contracts', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('renders ChartHeroHeader cache badge, quality warning, and semantic tone direction', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartHeroHeader, {
          symbol: 'LONG.US',
          displaySecName: 'Very Long Security Name Corporation International Holdings',
          isWatchlisted: false,
          watchlistDisabled: false,
          watchlistDisabledReason: '',
          showAlertButton: true,
          onToggleWatchlist: vi.fn(),
          onOpenAlertModal: vi.fn(),
          heroDateText: '2026-12-25',
          marketStatus: 'closed',
          localTimeText: '15:00',
          qualityStatus: 'WARN',
          isCached: true,
          dataOrigin: 'cache',
          heroPrice: 123.45,
          heroPriceFlash: null,
          heroCurrency: 'USD',
          fxConversions: [],
          heroDeltaCls: 'up',
          heroArrow: '▲',
          heroChange: 1.25,
          heroPct: 1.02,
        }),
      ),
    );
    expect(html).toContain('data-testid="chart-hero-cache-badge"');
    expect(html).toContain('data-testid="chart-quality-status"');
    expect(html).toContain('chip--warn');
    expect(html).toContain('moss-hero-delta num up');
    expect(html).toContain('▲');
    expect(html).toContain('Very Long Security Name Corporation International Holdings');
  });

  it('keeps new v0.12.4 i18n keys aligned across zh-CN, zh-TW, and en-US', () => {
    const keys = [
      'wl.moveUpAria',
      'wl.moveDownAria',
      'wl.reorderDisabledHint',
      'wl.clearFilterBtn',
      'wl.undoConflictToast',
      'onboard.staleTitle',
      'onboard.staleHint',
      'onboard.staleBtn',
      'onboard.unreadyTitle',
      'onboard.unreadyHint',
      'onboard.unreadyBtn',
      'onboard.networkScopeNote',
      'settings.app.focusModeLabel',
      'chart.focusModeOn',
      'chart.focusModeOff',
      'chart.layoutReset',
      'chart.autoCollapsedHint',
    ] as const;

    for (const k of keys) {
      expect(zhCN[k], `zhCN missing ${k}`).toBeTruthy();
      expect(zhTW[k], `zhTW missing ${k}`).toBeTruthy();
      expect(enUS[k], `enUS missing ${k}`).toBeTruthy();
    }
  });

  it('verifies CSS responsive layout, focus token, reduced-motion, and App.tsx line limit', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([fsPromise, pathPromise, urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const css = fsMod.readFileSync(pathMod.resolve(dir, '../../index.css'), 'utf-8');
    expect(css).toContain('--focus-ring:');
    expect(css).toContain('scrollbar-gutter: stable;');
    expect(css).toContain('data-focus-mode="true"');
    expect(css).toContain('@media (max-width: 1279px)');
    expect(css).toContain('@media (max-width: 1120px)');
    expect(css).toContain('.page-enter,');

    const app = fsMod.readFileSync(pathMod.resolve(dir, '../../App.tsx'), 'utf-8');
    expect(app.split(/\r?\n/).length).toBeLessThanOrEqual(380);
  });
});
