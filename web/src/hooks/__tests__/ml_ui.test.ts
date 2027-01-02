// Consolidated domain test suite: ml_ui.test.ts
// Sources: v094ModelPlaneAndUi.test.ts, v091UiLogic.test.ts

import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { pruneMlModels, subscribeMlTaskEvents, MIE_AUTH_REQUIRED_EVENT, fetchWatchlist, getRuntimeApiToken, setRuntimeApiToken } from '../../api';
import { ChartWorkspace } from '../../components/ChartWorkspace';
import { ModelTrainingModal } from '../../components/ModelTrainingModal';
import { PredictionPanelCard } from '../../components/PredictionPanelCard';
import { I18nProvider } from '../../i18n/I18nContext';
import type { ArenaRunRecord, BarItem, PredictionResult, Security } from '../../types';
import { fmtAmount, fmtCompact, fmtVolume } from '../../lib/format';
import { formatFeatureLabel, formatMarketLabel, formatNewsEventTypeLabel, formatQualityStatusLabel } from '../../lib/labels';
import { formatMoneyWithCurrency, getCurrencySymbol, isZeroDecimalCurrency } from '../../lib/portfolioUtils';
import { TopBar } from '../../components/TopBar';

// --- Merged from v094ModelPlaneAndUi.test.ts ---
const SAMPLE_SECURITY: Security = {
  symbol: '600519.SH',
  name: '贵州茅台',
  en_name: 'Kweichow Moutai',
  market: 'CN_A',
  asset_type: 'stock',
  listing_status: 'listed',
  region: 'CN',
  currency: 'CNY',
};

const SAMPLE_BARS: BarItem[] = [
  {
    ts: '2026-09-24T00:00:00Z',
    open: 1500,
    high: 1520,
    low: 1490,
    close: 1510,
    volume: 20000,
    amount: 30200000,
  },
  {
    ts: '2026-09-25T00:00:00Z',
    open: 1510,
    high: 1530,
    low: 1502,
    close: 1525,
    volume: 22000,
    amount: 33550000,
  },
];

const SAMPLE_PRED: PredictionResult = {
  symbol: '600519.SH',
  as_of: '2026-09-25T00:00:00Z',
  horizon: 5,
  timeframe: '1d',
  model_name: 'lightgbm_quant_model',
  model_version: '0.9.4',
  model_family: 'lightgbm',
  point_estimate: 0.021,
  lower_bound: -0.012,
  upper_bound: 0.048,
  lower_bound_95: -0.025,
  upper_bound_95: 0.062,
  confidence: 0.8,
  probabilities: { up: 0.62, flat: 0.18, down: 0.2 },
  feature_importance: { ret_5d: 0.4 },
  train_date_range: ['2025-01-01T00:00:00Z', '2026-09-25T00:00:00Z'],
  test_evaluation: {},
  disclaimer: '研究参考',
};

describe('v0.9.4 Model Plane SSE, Prune & UI Polish', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('calls POST /api/v1/ml/models/prune and streams ML task SSE stopping on terminal', async () => {
    const sseChunk = new TextEncoder().encode(
      'data: {"task_id":"trn_1","task_type":"training","symbol":"600519.SH","horizons":[5],"model_family":"ridge","status":"completed","stage":"persist_and_register","progress_pct":100,"stage_timings":{},"set_as_default":true,"created_at":"2026-12-16T00:00:00Z","updated_at":"2026-12-16T00:00:01Z"}\n\n',
    );
    let readCount = 0;
    const cancelMock = vi.fn().mockResolvedValue(undefined);
    const releaseLockMock = vi.fn();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          pruned_count: 2,
          kept_count: 4,
          freed_bytes: 2048,
          pruned_model_ids: ['m_old1', 'm_old2'],
        }),
      })
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        body: {
          getReader: () => ({
            read: async () => {
              readCount += 1;
              if (readCount === 1) return { done: false, value: sseChunk };
              return { done: true, value: undefined };
            },
            cancel: cancelMock,
            releaseLock: releaseLockMock,
          }),
        },
      });
    vi.stubGlobal('fetch', fetchMock);

    const pruneRes = await pruneMlModels({ symbol: '600519.SH', keep_latest: 3 });
    expect(pruneRes.pruned_count).toBe(2);
    expect(String(fetchMock.mock.calls[0][0])).toBe('/api/v1/ml/models/prune');

    const updates: Array<{ status: string; progress_pct: number }> = [];
    await new Promise<void>((resolve) => {
      subscribeMlTaskEvents('trn_1', (snap) => {
        updates.push({ status: snap.status, progress_pct: snap.progress_pct });
        if (snap.status === 'completed') resolve();
      });
    });
    expect(updates).toEqual([{ status: 'completed', progress_pct: 100 }]);
    expect(String(fetchMock.mock.calls[1][0])).toBe('/api/v1/ml/tasks/trn_1/events');
    expect(cancelMock).toHaveBeenCalledTimes(1);
    expect(releaseLockMock).toHaveBeenCalledTimes(1);
  });

  it('renders B8 donut sublabel, B4 empty Arena guide, and removes max-h void cap', () => {
    const baseProps = {
      activeSymbol: '600519.SH',
      totalBars: 240,
      quote: null,
      prediction: SAMPLE_PRED,
      walkForward: null,
      evaluationRun: null,
      evalHorizon: 5,
      evalModel: 'lightgbm_quant_model',
      isComparingModels: false,
      onEvalHorizonChange: vi.fn(),
      onEvalModelChange: vi.fn(),
      onRunCompare: vi.fn(),
      predRunMode: 'recommended' as const,
      predDevicePref: 'auto' as const,
      predForceRetrain: false,
      isRunningPrediction: false,
      predCooldownSeconds: 0,
      predRunTask: null,
      predRunResult: null,
      predRunError: null,
      onPredRunModeChange: vi.fn(),
      onPredDevicePrefChange: vi.fn(),
      onPredForceRetrainChange: vi.fn(),
      onRunOneClickPrediction: vi.fn(),
      onCancelOneClickPrediction: vi.fn(),
      onHandlePredictionErrorAction: vi.fn(),
      onOpenUpdate: vi.fn(),
      colorScheme: 'CN' as const,
      onRunArena: vi.fn(),
    };

    const emptyHtml = renderToStaticMarkup(
      React.createElement(I18nProvider, null, React.createElement(PredictionPanelCard, baseProps)),
    );
    expect(emptyHtml).toContain('data-testid="pred-donut-sublabel"');
    expect(emptyHtml).toContain('看涨概率');
    expect(emptyHtml).toContain('data-testid="pred-tab-arena"');
    expect(emptyHtml).toContain('data-testid="arena-empty-guide"');
    expect(emptyHtml).toContain('data-testid="arena-empty-run-btn"');

    const sampleArena: ArenaRunRecord = {
      arena_id: 'arn_1',
      symbol: '600519.SH',
      horizon: 5,
      window_start: '2025-01-01',
      window_end: '2026-09-25',
      fold_count: 3,
      gap_size: 5,
      oos_sample_count: 60,
      oos_dates_hash: 'deadbeef',
      identical_oos_verified: true,
      champion_model_id: 'mdl_lgb',
      champion_family: 'lightgbm',
      leaderboard: [
        {
          rank: 1,
          model_id: 'mdl_lgb',
          model_family: 'lightgbm',
          effective_family: 'lightgbm',
          model_name: 'lightgbm_quant_model',
          sha256: 'abc123',
          composite_score: 88,
          mae: 0.015,
          rmse: 0.02,
          dir_acc: 0.61,
          macro_f1: 0.58,
          picp_80: 0.82,
          picp_95: 0.95,
          interval_score: 0.03,
          interval_score_80: 0.03,
          mae_improvement_pct: 12.5,
          ic: 0.12,
        },
      ],
      duration_ms: 120,
      created_at: '2026-09-25T00:00:00Z',
    };

    const arenaHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PredictionPanelCard, { ...baseProps, arenaRun: sampleArena }),
      ),
    );
    expect(arenaHtml).toContain('moss-pred-arena-scroll');
    expect(arenaHtml).not.toContain('max-h-[210px]');
  });

  it('renders compact single-pill ChartWorkspace submeta and B7 80%/95% legend labels', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          symbol: '600519.SH',
          bars: SAMPLE_BARS,
          timeframe: '1d',
          adjType: 'qfq',
          colorScheme: 'CN',
          theme: 'dark',
          isLoading: false,
          viewKey: '600519.SH:1d:qfq',
          hasLocalMarketData: true,
          isWatchlisted: false,
          onToggleWatchlist: vi.fn(),
          prediction: SAMPLE_PRED,
          quote: null,
          security: SAMPLE_SECURITY,
          isCached: false,
          dataOrigin: 'real_provider',
          qualityStatus: 'PASS',
          onTimeframeChange: vi.fn(),
          onAdjTypeChange: vi.fn(),
          onColorSchemeChange: vi.fn(),
          onOpenProviders: vi.fn(),
          onQuickDemoPull: vi.fn(),
          onCustomPull: vi.fn(),
          onOpenUpdate: vi.fn(),
        }),
      ),
    );

    expect(html).not.toContain('data-testid="chart-stale-update-btn"');
    expect(html).toContain('whitespace-nowrap');
    expect(html).toContain('80% 置信区间');
    expect(html).toContain('95% 置信区间');
  });

  it('renders QFQ badge and prune weights control in ModelTrainingModal', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ModelTrainingModal, {
          isOpen: true,
          onClose: vi.fn(),
          symbol: '600519.SH',
          totalBars: 240,
        }),
      ),
    );
    expect(html).toContain('data-testid="train-adj-badge"');
    expect(html).toContain('data-testid="prune-models-btn"');
  });
});

// --- Merged from v091UiLogic.test.ts ---
describe('v0.9.1 frontend P0 auth, currency, i18n, hero delta, and search optimizations', () => {
  afterEach(() => {
    setRuntimeApiToken(null);
    vi.unstubAllGlobals();
  });

  it('FE-1: keeps runtime API token strictly in memory and emits 401 auth-required events', async () => {
    const dispatchSpy = vi.fn(() => true);
    const localStorageSetSpy = vi.fn();
    vi.stubGlobal('window', {
      dispatchEvent: dispatchSpy,
      clearTimeout: vi.fn(),
      localStorage: { getItem: vi.fn(() => null), setItem: localStorageSetSpy },
      sessionStorage: { getItem: vi.fn(() => null), setItem: localStorageSetSpy },
    });

    setRuntimeApiToken('secret-token-mem');
    expect(getRuntimeApiToken()).toBe('secret-token-mem');
    expect(localStorageSetSpy).not.toHaveBeenCalled();

    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      expect(headers.get('Authorization')).toBe('Bearer secret-token-mem');
      expect(init?.credentials).toBe('same-origin');
      return new Response(JSON.stringify({ detail: 'Unauthorized' }), {
        status: 401,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    await expect(fetchWatchlist()).rejects.toThrow();
    expect(dispatchSpy).toHaveBeenCalled();
    const emitted = (dispatchSpy.mock.calls[0] as unknown[] | undefined)?.[0] as Event | undefined;
    expect(emitted?.type).toBe(MIE_AUTH_REQUIRED_EVENT);
  });

  it('FE-2 & FE-3: formats multi-currency prefixes, zero-decimal JPY/KRW, and locale volume/amount', () => {
    expect(getCurrencySymbol('CNY', true)).toBe('CN¥');
    expect(getCurrencySymbol('JPY', true)).toBe('JP¥');
    expect(getCurrencySymbol('HKD')).toBe('HK$');
    expect(getCurrencySymbol('TWD')).toBe('NT$');
    expect(getCurrencySymbol('KRW')).toBe('₩');
    expect(isZeroDecimalCurrency('JPY')).toBe(true);
    expect(isZeroDecimalCurrency('KRW')).toBe(true);
    expect(isZeroDecimalCurrency('USD')).toBe(false);

    expect(formatMoneyWithCurrency(15430.7, 'JPY')).toBe('¥15,431');
    expect(formatMoneyWithCurrency(1234.5, 'USD')).toBe('$1,234.50');

    expect(fmtCompact(2.5e8, '', 'zh-CN')).toBe('2.50亿');
    expect(fmtCompact(2.5e8, '', 'zh-TW')).toBe('2.50億');
    expect(fmtCompact(2.5e9, '', 'en-US')).toBe('2.50B');
    expect(fmtVolume(120_000, 'en-US')).toBe('120.00K');
    expect(fmtVolume(120_000, 'zh-CN')).toBe('12.00万股');
    expect(fmtAmount(3.2e8, 'en-US', 'USD')).toBe('$320.00M');
    expect(fmtAmount(3.2e8, 'zh-CN', 'CNY')).toBe('3.20亿元');
    expect(fmtAmount(3.2e8, 'zh-CN', 'HKD')).toBe('HK$3.20亿');
  });

  it('FE-5: translates internal enums, markets, news event types, and ML features cleanly', () => {
    expect(formatQualityStatusLabel('PASS', 'zh-CN')).toBe('正常');
    expect(formatQualityStatusLabel('DEGRADED', 'zh-TW')).toBe('降級');
    expect(formatMarketLabel('CN_A', 'zh-CN')).toBe('A股');
    expect(formatMarketLabel('US', 'en-US')).toBe('US Equities');
    expect(formatFeatureLabel('ret_5d', 'zh-CN')).toBe('5日收益率');
    expect(formatNewsEventTypeLabel('earnings', 'zh-CN')).toBe('财报业绩');
  });

  it('FE-2 & FE-5: PredictionPanelCard uses USD for NVDA.US instead of hardcoded ¥ and humanizes features', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PredictionPanelCard, {
          activeSymbol: 'NVDA.US',
          totalBars: 120,
          quote: {
            symbol: 'NVDA.US',
            timeframe: '1d',
            currency: 'USD',
            last_price: 140.0,
            prev_close: 135.0,
            change: 5.0,
            pct_change: 3.7,
            open: 136.0,
            high: 141.0,
            low: 135.5,
            volume: 5_000_000,
            amount: 700_000_000,
            ts: '2026-12-15T21:00:00Z',
          },
          prediction: {
            symbol: 'NVDA.US',
            timeframe: '1d',
            horizon: 5,
            model_name: 'ridge_linear_baseline',
            model_version: '0.9.1',
            as_of: '2026-12-15T21:00:00Z',
            point_estimate: 0.05,
            lower_bound: -0.02,
            upper_bound: 0.12,
            lower_bound_95: -0.05,
            upper_bound_95: 0.15,
            confidence: 0.8,
            probabilities: { up: 0.6, flat: 0.25, down: 0.15 },
            feature_importance: { ret_5d: 0.45, atr_14_ratio: 0.25 },
            train_date_range: ['2025-01-01', '2026-12-15'],
            test_evaluation: { ic: 0.12 },
            disclaimer: 'Research only',
          },
          walkForward: null,
          evaluationRun: null,
          evalHorizon: 5,
          evalModel: 'lightgbm_quant_model',
          isComparingModels: false,
          onEvalHorizonChange: vi.fn(),
          onEvalModelChange: vi.fn(),
          onRunCompare: vi.fn(),
          predRunMode: 'recommended',
          predDevicePref: 'auto',
          predForceRetrain: false,
          isRunningPrediction: false,
          predCooldownSeconds: 0,
          predRunTask: null,
          predRunResult: null,
          predRunError: null,
          onPredRunModeChange: vi.fn(),
          onPredDevicePrefChange: vi.fn(),
          onPredForceRetrainChange: vi.fn(),
          onRunOneClickPrediction: vi.fn(),
          onCancelOneClickPrediction: vi.fn(),
          onHandlePredictionErrorAction: vi.fn(),
          onOpenUpdate: vi.fn(),
          colorScheme: 'CN',
        }),
      ),
    );
    expect(html).toContain('data-testid="pred-target-price"');
    expect(html).toContain('$147.00');
    expect(html).not.toContain('¥147.00');
    expect(html).toContain('5日收益率');
    expect(html).toContain('title="ret_5d"');
  });

  it('FE-6: ChartWorkspace renders same-row hero price delta and subtle PASS status', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          bars: [
            {
              ts: '2026-12-14T07:00:00Z',
              open: 1500,
              high: 1520,
              low: 1495,
              close: 1510,
              volume: 1_000_000,
              amount: 1_510_000_000,
            },
            {
              ts: '2026-12-15T07:00:00Z',
              open: 1510,
              high: 1530,
              low: 1505,
              close: 1520.33,
              volume: 1_200_000,
              amount: 1_824_000_000,
            },
          ],
          timeframe: '1d',
          adjType: 'qfq',
          colorScheme: 'CN',
          theme: 'dark',
          symbol: '600519.SH',
          qualityStatus: 'PASS',
          isLoading: false,
          viewKey: 'k',
          hasLocalMarketData: true,
          isWatchlisted: false,
          onToggleWatchlist: vi.fn(),
          prediction: null,
          quote: {
            symbol: '600519.SH',
            timeframe: '1d',
            currency: 'CNY',
            last_price: 1520.33,
            prev_close: 1510.0,
            change: 10.33,
            pct_change: 0.68,
            open: 1510,
            high: 1530,
            low: 1505,
            volume: 1_200_000,
            amount: 1_824_000_000,
            ts: '2026-12-15',
          },
          isCached: false,
          dataOrigin: 'real_provider',
          onTimeframeChange: vi.fn(),
          onAdjTypeChange: vi.fn(),
          onColorSchemeChange: vi.fn(),
          onOpenProviders: vi.fn(),
          onQuickDemoPull: vi.fn(),
          onCustomPull: vi.fn(),
        }),
      ),
    );
    expect(html).toContain('data-testid="chart-hero-delta"');
    expect(html).toContain('+10.33');
    expect(html).toContain('+0.68%');
    expect(html).toContain('data-testid="chart-quality-status"');
    expect(html).toContain('正常');
  });

  it('FE-7: TopBar renders Ctrl+K shortcut hint and supports large 500-item catalog smoothly', () => {
    const secs: Security[] = Array.from({ length: 500 }, (_, i) => ({
      symbol: `${String(600000 + i)}.SH`,
      name: `测试证券${i}`,
      market: 'CN_A',
      currency: 'CNY',
      asset_type: 'stock',
      listing_status: 'active',
    }));
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(TopBar, {
          indices: [],
          securities: secs,
          selectedSymbol: '600000.SH',
          onSelectSymbol: vi.fn(),
          colorScheme: 'CN',
          onColorSchemeChange: vi.fn(),
          isRefreshing: false,
          onRefresh: vi.fn(),
          activeTask: null,
          onOpenMonitor: vi.fn(),
          onOpenUpdate: vi.fn(),
        }),
      ),
    );
    expect(html).toContain('Ctrl+K');
  });
});
