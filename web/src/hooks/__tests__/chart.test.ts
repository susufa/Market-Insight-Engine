// Consolidated domain test suite: chart.test.ts
// Sources: v096WatchlistChartAndPages.test.ts, v0981HitTargetAndTooltip.test.ts

import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ChartWorkspace, clearChartViewportCache, readChartViewport, saveChartViewport } from '../../components/ChartWorkspace';
import { NewsLlmConfigForm } from '../../components/NewsLlmConfigForm';
import { I18nProvider } from '../../i18n/I18nContext';
import { formatNewsRelativeTime, groupNewsByDate, markNewsIdAsRead, readStoredNewsReadIds } from '../../lib/newsUtils';
import { formatPortfolioQty, sortPortfolioPositions } from '../../lib/portfolioUtils';
import type { PortfolioPosition, WatchlistItem } from '../../types';
import { UI_PREF_KEYS, dismissChartGestureHint, readChartGestureHintDismissed, readStoredChartOverlay, readStoredChartSub, writeStoredChartOverlay, writeStoredChartSub } from '../useUiPreferences';
import { cycleWatchlistSymbol, isInputLikeTarget, sortWatchlistItems } from '../useWatchlistShortcuts';
import { PredictionPanelCard } from '../../components/PredictionPanelCard';

// --- Merged from v096WatchlistChartAndPages.test.ts ---
function createMemoryStorage(): Storage {
  const store = new Map<string, string>();
  return {
    get length() {
      return store.size;
    },
    clear: () => store.clear(),
    getItem: (key: string) => store.get(key) ?? null,
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    removeItem: (key: string) => {
      store.delete(key);
    },
    setItem: (key: string, value: string) => {
      store.set(key, value);
    },
  };
}

describe('v0.9.6 Watchlist Shortcuts, Chart Keyboard/State, Settings Dirty, Portfolio & News Polish', () => {
  afterEach(() => {
    clearChartViewportCache();
    vi.unstubAllGlobals();
  });

  it('FE-7 (C4): Watchlist cycling, input guards & pct_change sorting work deterministically', () => {
    expect(cycleWatchlistSymbol([], '600519.SH', 1)).toBeNull();
    expect(cycleWatchlistSymbol(['A', 'B', 'C'], 'A', 1)).toEqual({
      nextSymbol: 'B',
      index: 2,
      total: 3,
    });
    expect(cycleWatchlistSymbol(['A', 'B', 'C'], 'A', -1)).toEqual({
      nextSymbol: 'C',
      index: 3,
      total: 3,
    });
    expect(cycleWatchlistSymbol(['A', 'B', 'C'], 'UNKNOWN', 1)).toEqual({
      nextSymbol: 'A',
      index: 1,
      total: 3,
    });

    expect(isInputLikeTarget({ tagName: 'INPUT' } as unknown as EventTarget)).toBe(true);
    expect(isInputLikeTarget({ tagName: 'TEXTAREA' } as unknown as EventTarget)).toBe(true);
    expect(isInputLikeTarget({ isContentEditable: true } as unknown as EventTarget)).toBe(true);
    expect(isInputLikeTarget({ tagName: 'DIV' } as unknown as EventTarget)).toBe(false);

    const wl: WatchlistItem[] = [
      {
        symbol: 'A.SH',
        name: 'Alpha',
        market: 'CN_A',
        note: '',
        sort_order: 0,
        created_at: '2026-01-01',
        updated_at: '2026-01-01',
        pct_change: 1.5,
        has_data: true,
      },
      {
        symbol: 'B.US',
        name: 'Beta',
        market: 'US',
        note: '',
        sort_order: 1,
        created_at: '2026-01-01',
        updated_at: '2026-01-01',
        pct_change: null,
        has_data: false,
      },
      {
        symbol: 'C.HK',
        name: 'Gamma',
        market: 'CN_HK',
        note: '',
        sort_order: 2,
        created_at: '2026-01-01',
        updated_at: '2026-01-01',
        pct_change: 4.2,
        has_data: true,
      },
    ];
    expect(sortWatchlistItems(wl, 'default').map((i) => i.symbol)).toEqual(['A.SH', 'B.US', 'C.HK']);
    expect(sortWatchlistItems(wl, 'pct_desc').map((i) => i.symbol)).toEqual(['C.HK', 'A.SH', 'B.US']);
    expect(sortWatchlistItems(wl, 'pct_asc').map((i) => i.symbol)).toEqual(['A.SH', 'C.HK', 'B.US']);
  });

  it('FE-8 (C7/C8/D3): Chart preferences, gesture hint dismissal, viewport cache & role="img" Canvas work', () => {
    const mem = createMemoryStorage();
    vi.stubGlobal('window', { localStorage: mem });

    expect(readStoredChartOverlay()).toBe('MA');
    writeStoredChartOverlay('BOLL');
    expect(mem.getItem(UI_PREF_KEYS.chartOverlay)).toBe('BOLL');
    expect(readStoredChartOverlay()).toBe('BOLL');

    expect(readStoredChartSub()).toBe('VOL');
    writeStoredChartSub('MACD');
    expect(mem.getItem(UI_PREF_KEYS.chartSub)).toBe('MACD');
    expect(readStoredChartSub()).toBe('MACD');

    expect(readChartGestureHintDismissed()).toBe(false);
    dismissChartGestureHint();
    expect(readChartGestureHintDismissed()).toBe(true);
    vi.unstubAllGlobals();

    saveChartViewport('600519.SH:1d:qfq', { visibleCount: 120, offset: 18, zoomed: true });
    expect(readChartViewport('600519.SH:1d:qfq')).toEqual({
      visibleCount: 120,
      offset: 18,
      zoomed: true,
    });

    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          bars: [
            {
              ts: '2026-12-16',
              open: 100,
              high: 105,
              low: 98,
              close: 103,
              volume: 10000,
              amount: 1030000,
            },
          ],
          timeframe: '1d',
          adjType: 'qfq',
          colorScheme: 'CN',
          theme: 'dark',
          symbol: '600519.SH',
          qualityStatus: 'PASS',
          isLoading: false,
          viewKey: '600519.SH:1d:qfq',
          hasLocalMarketData: true,
          isWatchlisted: true,
          onToggleWatchlist: () => undefined,
          prediction: null,
          quote: {
            symbol: '600519.SH',
            ts: '2026-12-16',
            timeframe: '1d',
            open: 100,
            high: 105,
            low: 98,
            prev_close: 99,
            last_price: 103,
            change: 4,
            pct_change: 4.04,
            volume: 10000,
            amount: 1030000,
            currency: 'CNY',
          },
          security: {
            symbol: '600519.SH',
            name: '贵州茅台',
            market: 'CN_A',
            asset_type: 'stock',
            listing_status: 'active',
            currency: 'CNY',
          },
          onTimeframeChange: () => undefined,
          onAdjTypeChange: () => undefined,
          onColorSchemeChange: () => undefined,
          onOpenProviders: () => undefined,
          onQuickDemoPull: () => undefined,
          onCustomPull: () => undefined,
          onOpenUpdate: () => undefined,
        }),
      ),
    );
    expect(html).toContain('role="img"');
    expect(html).toContain('tabindex="0"');
    expect(html).toContain('600519.SH');
    expect(html).toContain('moss-hero-footer selectable');
  });

  it('FE-10 (B13): Portfolio holdings sort & quantity formatting operate accurately', () => {
    const samplePositions = [
      { symbol: 'AAPL.US', quantity: '10', weight_pct: '25.5', unrealized_pnl_base: '320.5', unrealized_pnl_pct: '4.2' },
      { symbol: '600519.SH', quantity: '100', weight_pct: '55.0', unrealized_pnl_base: '-120.0', unrealized_pnl_pct: '-1.5' },
      { symbol: '7203.T', quantity: '50', weight_pct: '19.5', unrealized_pnl_base: '810.0', unrealized_pnl_pct: '8.4' },
    ] as PortfolioPosition[];

    expect(sortPortfolioPositions(samplePositions, 'weight', 'desc').map((p) => p.symbol)).toEqual([
      '600519.SH',
      'AAPL.US',
      '7203.T',
    ]);
    expect(sortPortfolioPositions(samplePositions, 'pnl', 'desc').map((p) => p.symbol)).toEqual([
      '7203.T',
      'AAPL.US',
      '600519.SH',
    ]);
    expect(sortPortfolioPositions(samplePositions, 'qty', 'asc').map((p) => p.symbol)).toEqual([
      'AAPL.US',
      '7203.T',
      '600519.SH',
    ]);
    expect(formatPortfolioQty('1200.0000')).toBe('1,200');
    expect(formatPortfolioQty('12.345')).toBe('12.345');
  });

  it('FE-11 (B14/C11): News date grouping, relative time, read tracking & streamlined onboarding render cleanly', () => {
    const mem = createMemoryStorage();
    vi.stubGlobal('window', { localStorage: mem });

    const nowMs = new Date(2026, 11, 17, 15, 0, 0).getTime();
    const todayIso = new Date(2026, 11, 17, 14, 48, 0).toISOString();
    const yesterdayIso = new Date(2026, 11, 16, 10, 0, 0).toISOString();
    const earlierIso = new Date(2026, 11, 10, 9, 0, 0).toISOString();

    const buckets = groupNewsByDate(
      [
        { id: '1', published_at: todayIso },
        { id: '2', published_at: yesterdayIso },
        { id: '3', published_at: earlierIso },
      ],
      nowMs,
    );
    expect(buckets.map((b) => b.group)).toEqual(['today', 'yesterday', 'earlier']);
    expect(formatNewsRelativeTime(todayIso, 'zh-CN', nowMs)).toBe('12 分钟前');
    expect(formatNewsRelativeTime(todayIso, 'en-US', nowMs)).toBe('12m ago');

    let readIds = readStoredNewsReadIds();
    expect(readIds).toEqual([]);
    readIds = markNewsIdAsRead(readIds, 'n-1');
    readIds = markNewsIdAsRead(readIds, 'n-2');
    readIds = markNewsIdAsRead(readIds, 'n-1');
    expect(readIds).toEqual(['n-2', 'n-1']);
    expect(readStoredNewsReadIds()).toEqual(['n-2', 'n-1']);
    vi.unstubAllGlobals();

    const onboardingHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(NewsLlmConfigForm, {
          mode: 'onboarding',
          newsConfig: {
            providers: [
              {
                provider_id: 'cls',
                display_name: '财联社',
                description: '直连电报',
                requires_api_key: false,
                enabled: false,
                has_api_key: false,
                key_source: 'none',
                supported_categories: ['finance'],
                source_tiers: ['tier1_wire'],
                enabled_subfeeds: [],
              },
            ],
            retention_days: 90,
            has_authoritative_news_ready: false,
            has_keyed_news_ready: false,
            has_cloud_llm_ready: false,
            onboarding_required: true,
            llm_gateway: {
              provider_type: 'cloud',
              local_mode_supported: false,
              local_mode_notice: '',
              provider_preset: 'deepseek',
              base_url: 'https://api.deepseek.com/v1',
              model_name: 'deepseek-chat',
              timeout_seconds: 30,
              max_concurrency: 2,
              min_interval_seconds: 0.5,
              enabled: false,
              has_api_key: false,
              key_source: 'none',
            },
          },
          llmConfig: null,
          onConfigUpdated: () => undefined,
        }),
      ),
    );
    expect(onboardingHtml).toContain('data-testid="news-onb-quick-start-btn"');
    expect(onboardingHtml).toContain('data-testid="news-onb-advanced-toggle"');
  });
});

// --- Merged from v0981HitTargetAndTooltip.test.ts ---
const fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readdirSync: (
    p: string,
    opts: { withFileTypes: boolean },
  ) => Array<{ name: string; isFile: () => boolean }>;
  readFileSync: (p: string, enc: string) => string;
}>;
const pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
  join: (...args: string[]) => string;
  dirname: (p: string) => string;
  basename: (p: string) => string;
}>;
const urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

describe('v0.9.8.1 CSS Positioning Context & Tooltip Cleanliness Guards', () => {
  it('ensures every ::before/::after rule with position:absolute has a non-static host selector (including .star-btn)', async () => {
    const fs = await fsPromise;
    const path = await pathPromise;
    const { fileURLToPath } = await urlPromise;
    const webSrcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
    const css = fs.readFileSync(path.join(webSrcDir, 'index.css'), 'utf-8');

    const rules: Array<{ selector: string; body: string }> = [];
    const stripped = css.replace(/\/\*[\s\S]*?\*\//g, '');
    const blockRe = /([^{}]+)\{([^{}]*)\}/g;
    let m: RegExpExecArray | null;
    while ((m = blockRe.exec(stripped)) !== null) {
      const sel = m[1].trim();
      const body = m[2].trim();
      if (!sel.startsWith('@')) {
        rules.push({ selector: sel, body });
      }
    }

    const hostPositionMap = new Map<string, Set<string>>();
    for (const rule of rules) {
      const posMatch = /position\s*:\s*(relative|absolute|fixed|sticky)\s*;/i.exec(rule.body);
      if (!posMatch) continue;
      for (const rawPart of rule.selector.split(',')) {
        const cleanSel = rawPart.trim();
        if (!cleanSel) continue;
        if (!hostPositionMap.has(cleanSel)) hostPositionMap.set(cleanSel, new Set());
        hostPositionMap.get(cleanSel)!.add(posMatch[1].toLowerCase());
      }
    }

    expect(hostPositionMap.get('.star-btn')?.has('relative')).toBe(true);
    expect(hostPositionMap.get('.moss-hero-star')?.has('relative')).toBe(true);

    const offenders: string[] = [];
    for (const rule of rules) {
      if (!/::(?:before|after)/.test(rule.selector)) continue;
      if (!/position\s*:\s*absolute\b/i.test(rule.body)) continue;

      for (const rawSel of rule.selector.split(',')) {
        const s = rawSel.trim();
        if (s === '*::before' || s === '*::after') continue;

        const withoutPseudo = s.replace(/::(?:before|after).*$/, '').trim();
        const rightMostSegment = withoutPseudo.split(/[>+~\s]+/).filter(Boolean).pop() ?? '';
        const baseSelector = rightMostSegment
          .replace(/\[[^\]]*\]/g, '')
          .replace(/:[a-z-]+(\([^)]*\))?/gi, '');

        const hasPos =
          (hostPositionMap.get(withoutPseudo)?.size ?? 0) > 0 ||
          (hostPositionMap.get(baseSelector)?.size ?? 0) > 0;
        if (!hasPos) {
          offenders.push(`${s} -> host "${baseSelector}" missing non-static position`);
        }
      }
    }

    expect(offenders).toEqual([]);
  });

  it('forbids native title= attributes on direct children wrapped inside <Tooltip>', async () => {
    const fs = await fsPromise;
    const path = await pathPromise;
    const { fileURLToPath } = await urlPromise;
    const webSrcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
    const componentsDir = path.join(webSrcDir, 'components');

    const files = fs
      .readdirSync(componentsDir, { withFileTypes: true })
      .filter((entry) => entry.isFile() && entry.name.endsWith('.tsx'))
      .map((entry) => path.join(componentsDir, entry.name));

    const doubleHints: string[] = [];
    const tooltipRe = /<Tooltip\b[\s\S]*?>\s*(<[A-Za-z0-9_.-]+(?:\s+[^>]*?)?>)/g;
    for (const file of files) {
      const src = fs.readFileSync(file, 'utf-8');
      let match: RegExpExecArray | null;
      while ((match = tooltipRe.exec(src)) !== null) {
        const childOpeningTag = match[1];
        if (/\btitle\s*=/.test(childOpeningTag)) {
          doubleHints.push(`${path.basename(file)}: ${childOpeningTag.slice(0, 90)}`);
        }
      }
    }

    expect(doubleHints).toEqual([]);
  });

  it('renders chart star & prediction arena buttons without native title= and with distinct accessible roles', () => {
    const noop = vi.fn();
    const chartHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          bars: [
            {
              ts: '2026-12-16',
              open: 100,
              high: 105,
              low: 98,
              close: 103,
              volume: 10000,
              amount: 1030000,
            },
          ],
          timeframe: '1d',
          adjType: 'qfq',
          colorScheme: 'CN',
          theme: 'dark',
          symbol: '600519.SH',
          qualityStatus: 'PASS',
          isLoading: false,
          viewKey: '600519.SH:1d:qfq',
          hasLocalMarketData: true,
          isWatchlisted: false,
          onToggleWatchlist: noop,
          prediction: null,
          quote: null,
          security: {
            symbol: '600519.SH',
            name: '贵州茅台',
            market: 'CN_A',
            asset_type: 'stock',
            listing_status: 'active',
            currency: 'CNY',
          },
          onTimeframeChange: noop,
          onAdjTypeChange: noop,
          onColorSchemeChange: noop,
          onOpenProviders: noop,
          onQuickDemoPull: noop,
          onCustomPull: noop,
          onOpenUpdate: noop,
        }),
      ),
    );

    const starBtnMatch = /<button[^>]*data-testid="chart-watchlist-star"[^>]*>/.exec(chartHtml);
    expect(starBtnMatch).not.toBeNull();
    expect(starBtnMatch![0]).not.toMatch(/\btitle="/);
    expect(starBtnMatch![0]).toContain('aria-label=');

    const predHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PredictionPanelCard, {
          activeSymbol: '600519.SH',
          totalBars: 200,
          quote: null,
          prediction: null,
          walkForward: null,
          evaluationRun: null,
          evalHorizon: 5,
          evalModel: 'lightgbm_quant_model',
          isComparingModels: false,
          onEvalHorizonChange: noop,
          onEvalModelChange: noop,
          onRunCompare: noop,
          predRunMode: 'recommended',
          predDevicePref: 'auto',
          predForceRetrain: false,
          isRunningPrediction: false,
          predCooldownSeconds: 0,
          predRunTask: null,
          predRunResult: null,
          predRunError: null,
          onPredRunModeChange: noop,
          onPredDevicePrefChange: noop,
          onPredForceRetrainChange: noop,
          onRunOneClickPrediction: noop,
          onCancelOneClickPrediction: noop,
          onHandlePredictionErrorAction: noop,
          onOpenUpdate: noop,
          colorScheme: 'CN',
          onRunArena: noop,
        }),
      ),
    );

    const arenaBtnMatch = /<button[^>]*data-testid="run-arena-btn"[^>]*>/.exec(predHtml);
    expect(arenaBtnMatch).not.toBeNull();
    expect(arenaBtnMatch![0]).not.toMatch(/\btitle="/);
    expect(arenaBtnMatch![0]).toContain('aria-label=');
  });
});
