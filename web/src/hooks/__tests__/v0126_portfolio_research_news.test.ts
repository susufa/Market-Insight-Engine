import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { beforeEach, describe, expect, it } from 'vitest';
import { ChartEventPopover } from '../../components/ChartEventPopover';
import { EventStudyDrilldownDrawer } from '../../components/EventStudyDrilldownDrawer';
import { PortfolioHeroBento } from '../../components/PortfolioHeroBento';
import { PredictionPanelCard } from '../../components/PredictionPanelCard';
import { I18nProvider } from '../../i18n/I18nContext';
import {
  BACKTEST_BLOTTER_DISPLAY_LIMIT,
  diffBacktestFormState,
  formatBacktestModelSummary,
  summarizeBacktestBlotter,
  type BacktestFormStateSnapshot,
} from '../../lib/backtestDiff';
import {
  formatEventSigLabel,
  formatMcapBucketLabel,
  formatSentimentLabel,
} from '../../lib/labels';
import {
  getNewsSessionState,
  patchEventStudySessionState,
  patchNewsSessionState,
  resetNewsSessionState,
} from '../../lib/newsSessionState';
import {
  MASKED_AMOUNT_PLACEHOLDER,
  buildImportSessionReceiptView,
  filterPortfolioTrades,
  formatMaskedValue,
} from '../../lib/portfolioMask';
import type {
  BacktestTradeRecord,
  EventStudySampleItem,
  PortfolioSummary,
  PortfolioTrade,
  PredictionResult,
} from '../../types';

async function loadSource(relPath: string): Promise<string> {
  const fsMod = (await import(/* @vite-ignore */ 'node:' + 'fs')) as {
    readFileSync: (p: string, enc: string) => string;
  };
  const pathMod = (await import(/* @vite-ignore */ 'node:' + 'path')) as {
    dirname: (p: string) => string;
    resolve: (...parts: string[]) => string;
  };
  const urlMod = (await import(/* @vite-ignore */ 'node:' + 'url')) as {
    fileURLToPath: (u: string) => string;
  };
  return fsMod.readFileSync(
    pathMod.resolve(pathMod.dirname(urlMod.fileURLToPath(import.meta.url)), relPath),
    'utf8',
  );
}

function makeSummary(overrides?: Partial<PortfolioSummary>): PortfolioSummary {
  return {
    scope: 'account',
    account_id: 'acc-b',
    base_currency: 'USD',
    accounts_count: 1,
    positions_count: 1,
    trades_count: 3,
    total_assets: '12345.67',
    total_market_value: '10000.00',
    available_cash: '2345.67',
    position_ratio_pct: '81.0',
    today_estimated_pnl: '123.45',
    today_estimated_pnl_pct: '1.01',
    total_unrealized_pnl: '456.78',
    total_unrealized_pnl_pct: '4.78',
    total_realized_pnl: '200.00',
    total_dividend_income: '50.00',
    positions: [],
    market_allocation: [],
    currency_allocation: [],
    sector_allocation: [],
    accounts: [],
    risk_config: {
      max_single_weight_pct: '30.00',
      max_sector_weight_pct: '50.00',
      updated_at: '2026-12-30T00:00:00Z',
    },
    price_alerts: [],
    risk_alerts: [],
    fx_as_of: '2026-12-30',
    fx_source: 'ecb_reference',
    fx_rates_per_usd: { USD: '1', CNY: '7.20' },
    ...overrides,
  };
}

function makeTrades(): PortfolioTrade[] {
  return [
    {
      trade_id: 't1',
      account_id: 'acc-a',
      symbol: '600519.SH',
      trade_type: 'BUY',
      trade_date: '2026-12-01',
      price: '1500.00',
      quantity: '100',
      fee: '15.00',
      currency: 'CNY',
      notes: '',
      created_at: '2026-12-01T10:00:00Z',
      updated_at: '2026-12-01T10:00:00Z',
    },
    {
      trade_id: 't2',
      account_id: 'acc-b',
      symbol: 'AAPL.US',
      trade_type: 'BUY',
      trade_date: '2026-12-10',
      price: '200.00',
      quantity: '10',
      fee: '1.00',
      currency: 'USD',
      notes: '',
      created_at: '2026-12-10T15:00:00Z',
      updated_at: '2026-12-10T15:00:00Z',
    },
    {
      trade_id: 't3',
      account_id: 'acc-b',
      symbol: 'AAPL.US',
      trade_type: 'SELL',
      trade_date: '2026-12-20',
      price: '210.00',
      quantity: '5',
      fee: '1.00',
      currency: 'USD',
      notes: '',
      created_at: '2026-12-20T15:00:00Z',
      updated_at: '2026-12-20T15:00:00Z',
    },
  ];
}

describe('v0.12.6 U18: Portfolio reconciliation, drilldown, receipt & amount masking', () => {
  it('U18-1: filters trades accurately by symbol and NAV date drilldown', () => {
    const trades = makeTrades();
    expect(filterPortfolioTrades(trades, { symbol: 'aapl.us' }).map((t) => t.trade_id)).toEqual([
      't2',
      't3',
    ]);
    expect(
      filterPortfolioTrades(trades, { date: '2026-12-10', dateMode: 'on_or_before' }).map(
        (t) => t.trade_id,
      ),
    ).toEqual(['t1', 't2']);
    expect(
      filterPortfolioTrades(trades, { symbol: 'AAPL.US', date: '2026-12-10', dateMode: 'exact' }).map(
        (t) => t.trade_id,
      ),
    ).toEqual(['t2']);
  });

  it('U18-2: masks money amounts on PortfolioHeroBento while exposing FX basis & cash-flow note', () => {
    const summary = makeSummary();
    const unmaskedHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PortfolioHeroBento, {
          summary,
          displayCur: 'USD',
          colorScheme: 'CN',
          donutRadius: 38,
          donutFill: 100,
          donutCirc: 238,
          posLevelLabel: '81.0% Invested',
          maskAmounts: false,
        }),
      ),
    );
    expect(unmaskedHtml).toContain('$12,345.67');
    expect(unmaskedHtml).toContain('2026-12-30');
    expect(unmaskedHtml).toContain('ecb_reference');

    const maskedHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PortfolioHeroBento, {
          summary,
          displayCur: 'USD',
          colorScheme: 'CN',
          donutRadius: 38,
          donutFill: 100,
          donutCirc: 238,
          posLevelLabel: '81.0% Invested',
          maskAmounts: true,
        }),
      ),
    );
    expect(maskedHtml).not.toContain('$12,345.67');
    expect(maskedHtml).not.toContain('$10,000.00');
    expect(maskedHtml).not.toContain('$2,345.67');
    expect(maskedHtml).toContain(MASKED_AMOUNT_PLACEHOLDER);
    expect(formatMaskedValue('$1,234.56', true)).toBe(MASKED_AMOUNT_PLACEHOLDER);
    expect(formatMaskedValue('$1,234.56', false)).toBe('$1,234.56');
  });

  it('U18-3: builds explicit session-only import receipt without fabricating persistent batch ID', () => {
    const view = buildImportSessionReceiptView({
      accountId: 'acc-b',
      accountLabel: 'US Account (USD)',
      sourceLabel: 'broker.csv',
      sortOrder: 'desc',
      importedCount: 4,
      validCount: 4,
      duplicateCount: 1,
      errorCount: 0,
      projectedCash: '1500.00',
      previewRevision: 'rev-42',
    });
    expect(view.scopeType).toBe('session_only');
    expect(view.hasServerBatchId).toBe(false);
    expect(view.sortOrder).toBe('desc');
    expect(view.importedCount).toBe(4);
    expect(view.duplicateCount).toBe(1);
  });

  it('U18-4: keeps portfolio export/tooltip mask warnings and NAV drilldown wired', async () => {
    const pageSrc = await loadSource('../../components/PortfolioPage.tsx');
    const navSrc = await loadSource('../../components/PortfolioNavCard.tsx');
    expect(pageSrc).toContain('portfolio-mask-amounts-btn');
    expect(pageSrc).toContain('portfolio-last-import-receipt');
    expect(pageSrc).toContain('portfolio-trades-filter-bar');
    expect(pageSrc).toContain('holding-trades-');
    expect(navSrc).toContain('portfolio-nav-tooltip');
    expect(navSrc).toContain('portfolio-nav-basis-note');
    expect(navSrc).toContain('onSelectTradeDate');
  });
});

describe('v0.12.6 U19: Prediction provenance & backtest frozen export diff', () => {
  it('U19-1: detects parameter diffs and preserves explicit 0 thresholds verbatim', () => {
    const base: BacktestFormStateSnapshot = {
      templateId: 'ai_signal',
      paramValues: { buy_threshold_pct: '0', sell_threshold_pct: '-0.5', model_id: 'm1' },
      basket: [
        { symbol: '600519.SH', weight: 1 },
        { symbol: '000858.SZ', weight: 2 },
      ],
      rebalanceFreq: 'daily',
      benchmark: '000300.SH',
      initialCapital: '100000',
      commissionBps: '3',
      stampDutyBps: '5',
      slippageBps: '0',
      aShareConstraints: true,
    };
    const edited: BacktestFormStateSnapshot = {
      ...base,
      templateId: 'dual_ma',
      paramValues: { buy_threshold_pct: '0.5', sell_threshold_pct: '-0.5', model_id: 'm2' },
      benchmark: 'NONE',
      slippageBps: '5',
    };
    const diffs = diffBacktestFormState(base, edited);
    expect(diffs.find((d) => d.field === 'template')).toEqual({
      field: 'template',
      previous: 'ai_signal',
      current: 'dual_ma',
    });
    expect(diffs.find((d) => d.field === 'params')?.previous).toContain('buy_threshold_pct=0');
    expect(diffs.find((d) => d.field === 'slippageBps')).toEqual({
      field: 'slippageBps',
      previous: '0',
      current: '5',
    });
    expect(diffs.find((d) => d.field === 'benchmark')).toEqual({
      field: 'benchmark',
      previous: '000300.SH',
      current: 'NONE',
    });
  });

  it('U19-2: reports exact blotter displayed vs total count (101 & 150 trades) and blocked count', () => {
    const mkTrade = (i: number): BacktestTradeRecord => ({
      trade_date: '2026-06-01',
      symbol: `SYM_${String(i).padStart(2, '0')}.SH`,
      side: i % 2 === 0 ? 'BUY' : 'SELL',
      quantity: 100,
      price: 10,
      gross_amount: 1000,
      fee: 1,
      slippage_cost: 0,
      status: i % 10 === 0 ? 'BLOCKED_LIMIT_UP' : 'FILLED',
      reason: i % 10 === 0 ? 'limit_up' : '',
    });
    const list101 = Array.from({ length: 101 }, (_, i) => mkTrade(i));
    expect(summarizeBacktestBlotter(list101)).toEqual({
      totalTrades: 101,
      displayedTrades: 101,
      isTruncated: false,
      filledCount: 90,
      blockedCount: 11,
    });
    const list150 = Array.from({ length: 150 }, (_, i) => mkTrade(i));
    const sum150 = summarizeBacktestBlotter(list150);
    expect(sum150.displayedTrades).toBe(BACKTEST_BLOTTER_DISPLAY_LIMIT);
    expect(sum150.totalTrades).toBe(150);
    expect(sum150.isTruncated).toBe(true);
    expect(
      formatBacktestModelSummary({
        model_provenance: [{ model_family: 'lightgbm', sha256: 'abcdef1234567890' }],
      }),
    ).toBe('lightgbm #abcdef12');
  });

  it('U19-3: surfaces synthetic origin, fallback model & distinct eval-only scope on PredictionPanelCard', () => {
    const pred: PredictionResult = {
      symbol: '600519.SH',
      as_of: '2026-12-30T09:30:00Z',
      horizon: 5,
      timeframe: '1d',
      model_name: 'Naive',
      model_version: '1.0',
      model_family: 'naive_drift_baseline',
      effective_family: 'naive_drift_baseline',
      fallback_used: true,
      fallback_reason: 'insufficient_history',
      is_synthetic: true,
      point_estimate: 0,
      lower_bound: -0.02,
      upper_bound: 0.02,
      confidence: 0.5,
      probabilities: { up: 0, down: 0.4, flat: 0.6 },
      feature_importance: {},
      train_date_range: ['2025-01-01', '2026-12-01'],
      test_evaluation: {},
      disclaimer: 'test',
    };
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PredictionPanelCard, {
          activeSymbol: '600519.SH',
          totalBars: 120,
          quote: null,
          prediction: pred,
          walkForward: {
            symbol: '600519.SH',
            horizon: 5,
            model_name: 'Naive',
            fold_count: 3,
            sample_count: 60,
            win_rate: 0.52,
            mae: 0.01,
            rmse: 0.02,
            picp_80: 0.8,
            outperformed_baseline: false,
          } as unknown as PredictionResult & Parameters<typeof PredictionPanelCard>[0]['walkForward'],
          evaluationRun: null,
          evalHorizon: 5,
          evalModel: 'lightgbm_quant_model',
          isComparingModels: false,
          onEvalHorizonChange: () => {},
          onEvalModelChange: () => {},
          onRunCompare: () => {},
          predRunMode: 'recommended',
          predDevicePref: 'auto',
          predForceRetrain: false,
          isRunningPrediction: false,
          predCooldownSeconds: 0,
          predRunTask: null,
          predRunResult: null,
          predRunError: null,
          onPredRunModeChange: () => {},
          onPredDevicePrefChange: () => {},
          onPredForceRetrainChange: () => {},
          onRunOneClickPrediction: () => {},
          onCancelOneClickPrediction: () => {},
          onHandlePredictionErrorAction: () => {},
          onOpenUpdate: () => {},
          colorScheme: 'CN',
        }),
      ),
    );
    expect(html).toContain('data-testid="pred-provenance-row"');
    expect(html).toContain('data-testid="pred-fallback-notice"');
    expect(html).toContain('insufficient_history');
    expect(html).toContain('data-testid="pred-eval-scope-note"');
    expect(html).toContain('2025-01-01 ~ 2026-12-01');
  });

  it('U19-4: keeps BacktestLabModal exports frozen to run result and displays diff & reason column', async () => {
    const src = await loadSource('../../components/BacktestLabModal.tsx');
    expect(src).toContain('backtest-param-diff');
    expect(src).toContain('backtest-run-provenance');
    expect(src).toContain('backtest-blotter-count');
    expect(src).toContain('run_id: result.run_id');
    expect(src).toContain('basket: frozenSymbols');
    expect(src).toContain('tr.reason');
  });
});

describe('v0.12.6 U20: News/event-study round-trip, trilingual enums & 50-sample cap honesty', () => {
  beforeEach(() => {
    resetNewsSessionState();
  });

  it('U20-1: preserves filters, selected article, scroll anchor, and event study state across navigation', () => {
    patchNewsSessionState({
      activeTab: 'finance',
      newsSubView: 'event_study',
      symbolFilter: '600519.SH',
      searchInput: '茅台',
      selectedId: 'news-123',
      listScrollTop: 480,
      enteredFromChart: true,
    });
    patchEventStudySessionState({
      benchmark: 'SPX.US',
      matrixWindow: 't_plus_3',
      matrixMode: 'event_sentiment',
      symbolInput: 'AAPL.US',
      appliedSymbol: 'AAPL.US',
    });
    const restored = getNewsSessionState();
    expect(restored.activeTab).toBe('finance');
    expect(restored.newsSubView).toBe('event_study');
    expect(restored.symbolFilter).toBe('600519.SH');
    expect(restored.selectedId).toBe('news-123');
    expect(restored.listScrollTop).toBe(480);
    expect(restored.enteredFromChart).toBe(true);
    expect(restored.eventStudy.benchmark).toBe('SPX.US');
    expect(restored.eventStudy.matrixWindow).toBe('t_plus_3');
    expect(restored.eventStudy.matrixMode).toBe('event_sentiment');
  });

  it('U20-2: maps mcap_bucket, sig_level, and sentiment cleanly in all three locales', () => {
    expect(formatMcapBucketLabel('large_cap', 'zh-CN')).toBe('大盘');
    expect(formatMcapBucketLabel('small_cap', 'zh-TW')).toBe('小型股');
    expect(formatMcapBucketLabel('unknown', 'en-US')).toBe('Unknown Cap');
    expect(formatEventSigLabel('p<0.05', 'zh-CN')).toContain('p<0.05');
    expect(formatEventSigLabel('ns', 'en-US')).toBe('Not significant');
    expect(formatSentimentLabel('bullish', 'zh-CN')).toBe('偏多');
    expect(formatSentimentLabel('bearish', 'en-US')).toBe('Bearish');
    expect(formatSentimentLabel('neutral', 'zh-TW')).toBe('中性');
  });

  it('U20-3: discloses 50-sample cap honesty and preserves null vs 0 CAR in drilldown drawer', () => {
    const sample: EventStudySampleItem = {
      news_id: 'n1',
      title: 'Earnings Release',
      published_at: '2026-12-01T08:00:00Z',
      t0_date: '2026-12-01',
      symbol: '600519.SH',
      security_name: 'Moutai',
      sector: 'Consumer',
      mcap_bucket: 'large_cap',
      event_type: 'earnings',
      sentiment: 'bullish',
      benchmark: '000300.SH',
      car_by_window: { t_plus_1: null },
      raw_by_window: { t_plus_1: 0 },
      ohlcv_window: [],
    };
    const samples = Array.from({ length: 50 }, (_, idx) => ({
      ...sample,
      news_id: `n-${idx}`,
    }));
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(EventStudyDrilldownDrawer, {
          isOpen: true,
          groupLabel: 'Consumer × Large Cap',
          windowKey: 't_plus_1',
          samples,
          totalCount: 83,
          loading: false,
          error: null,
          onClose: () => {},
          onJumpToChart: () => {},
        }),
      ),
    );
    expect(html).toContain('50');
    expect(html).toContain('83');
    expect(html).toContain('title="large_cap"');
    expect(html).toContain('title="bullish"');
    expect(html).toContain('0.00%');
    expect(html).toContain('—');
  });

  it('U20-4: shows news event timestamp inside ChartEventPopover for chart-to-news traceability', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartEventPopover, {
          pinnedEvent: {
            day: {
              trade_date: '2026-12-18',
              event_count: 1,
              primary_sentiment: 'bullish',
              events: [
                {
                  news_id: 'ev-1',
                  title: 'Major Policy',
                  source_name: 'Wire',
                  published_at: '2026-12-18T09:15:00Z',
                  importance_level: 'P0',
                  credibility_score: 92,
                  sentiment: 'bullish',
                },
              ],
            } as unknown as Parameters<typeof ChartEventPopover>[0]['pinnedEvent']['day'],
            x: 200,
            y: 160,
          },
          containerWidth: 800,
          containerHeight: 400,
          onClose: () => {},
          onOpenNewsEvent: () => {},
        }),
      ),
    );
    expect(html).toContain('2026-12-18 09:15');
    expect(html).toContain('chart-event-jump-ev-1');
  });
});
