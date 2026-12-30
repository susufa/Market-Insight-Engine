import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createDeferred } from '../../test-utils/asyncFixture';
import { evaluateMarketFreshness } from '../../lib/marketFreshness';
import {
  isFiniteForecast,
  isPredictionValidForView,
  normalizeDirectionProbabilities,
  resolveModelFallbackNotice,
} from '../../lib/predictionGuard';
import { createRequestGuard } from '../../lib/requestGuard';
import type { IndicatorRow, PredictionResult } from '../../types';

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
  fetchSecurities: vi.fn(),
  fetchFxRates: vi.fn(),
  fetchSystemOverview: vi.fn(),
  fetchBars: vi.fn(),
  fetchIndicators: vi.fn(),
  fetchIntradayBars: vi.fn(),
  fetchMarketBreadth: vi.fn(),
  fetchQuote: vi.fn(),
  fetchRelativePerformance: vi.fn(),
  fetchSectors: vi.fn(),
  subscribeMarketStream: vi.fn(() => () => {}),
  fetchForecast: vi.fn(),
  fetchArenaLeaderboard: vi.fn(),
  compareModelsEvaluation: vi.fn(),
  invalidatePredictionCache: vi.fn(),
  runMlArena: vi.fn(),
  runPrediction: vi.fn(),
  cancelPredictionTask: vi.fn(),
  fetchPredictionTask: vi.fn(),
  subscribeMlTaskEvents: vi.fn(() => () => {}),
  subscribePredictionTaskEvents: vi.fn(() => () => {}),
}));

vi.mock('../../api', () => apiMocks);

vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useState: <T,>(initial: T | (() => T)) => {
      const idx = runtime.cursorState++;
      if (!(idx in runtime.states)) {
        runtime.states[idx] = typeof initial === 'function' ? (initial as () => T)() : initial;
      }
      const setter = (next: T | ((prev: T) => T)) => {
        const cur = runtime.states[idx] as T;
        runtime.states[idx] = typeof next === 'function' ? (next as (prev: T) => T)(cur) : next;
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
    useMemo: <T,>(factory: () => T, deps?: unknown[]) => {
      const idx = runtime.cursorMemo++;
      const prev = runtime.memos[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        runtime.memos[idx] = { deps, value: factory() };
      }
      return runtime.memos[idx].value as T;
    },
    useEffect: (create: () => void | CleanupFn, deps?: unknown[]) => {
      const idx = runtime.cursorEffect++;
      const prev = runtime.prevDeps[idx];
      if (depsChanged(prev, deps)) {
        runtime.prevDeps[idx] = deps;
        runtime.pendingEffects.push({ index: idx, deps, create });
      }
    },
  };
});

import { useMarketWorkspace } from '../useMarketWorkspace';
import { usePredictionWorkbench } from '../usePredictionWorkbench';
import { PredictionPanelCard } from '../../components/PredictionPanelCard';
import { I18nProvider, translate } from '../../i18n/I18nContext';

function flushEffects() {
  const pending = runtime.pendingEffects.splice(0, runtime.pendingEffects.length);
  for (const eff of pending) {
    runtime.effectCleanups[eff.index]?.();
    const cleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof cleanup === 'function' ? cleanup : undefined;
  }
}

async function flushMicrotasks(ticks = 8) {
  for (let i = 0; i < ticks; i += 1) {
    await Promise.resolve();
  }
}

function makeBar(ts: string, close = 100): IndicatorRow {
  return { ts, open: close, high: close + 1, low: close - 1, close, volume: 1000, amount: 100000 };
}

function makePrediction(overrides: Partial<PredictionResult> = {}): PredictionResult {
  return {
    symbol: '600519.SH',
    as_of: '2026-12-25',
    horizon: 5,
    timeframe: '1d',
    model_name: 'lightgbm_quant_model',
    model_version: '1.0.0',
    model_family: 'lightgbm',
    point_estimate: 0.025,
    lower_bound: -0.01,
    upper_bound: 0.06,
    confidence: 0.72,
    probabilities: { up: 0.62, flat: 0.2, down: 0.18 },
    feature_importance: { ret_5d: 0.35 },
    train_date_range: ['2025-01-01', '2026-12-20'],
    test_evaluation: {},
    disclaimer: 'test',
    ...overrides,
  };
}

function renderMarket(onError?: (e: unknown) => void) {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  const res = useMarketWorkspace({
    locale: 'zh-CN',
    onError: onError as never,
    streamActive: false,
  });
  flushEffects();
  return res;
}

function renderPred(opts: Parameters<typeof usePredictionWorkbench>[0]) {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorCallback = 0;
  runtime.cursorMemo = 0;
  runtime.cursorEffect = 0;
  const res = usePredictionWorkbench(opts);
  flushEffects();
  return res;
}

describe('v0.12.2 U05: market intraday refresh, quality authority & freshness clock', () => {
  beforeEach(() => {
    resetHookRuntime();
    vi.clearAllMocks();
    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
    apiMocks.fetchSecurities.mockResolvedValue({ total: 2, items: [] });
    apiMocks.fetchFxRates.mockResolvedValue(null);
    apiMocks.fetchSystemOverview.mockResolvedValue({ cached_securities_count: 2, covered_symbols_count: 2 });
    apiMocks.fetchRelativePerformance.mockResolvedValue(null);
    apiMocks.fetchQuote.mockResolvedValue(null);
    apiMocks.fetchBars.mockResolvedValue({
      symbol: '600519.SH',
      timeframe: '1d',
      adj_type: 'none',
      count: 1,
      data_quality_status: 'PASS',
      source_id: 'local_store',
      updated_at: '2026-12-25T07:00:00Z',
      is_cached: false,
      bars: [makeBar('2026-12-25')],
    });
  });

  afterEach(() => {
    resetHookRuntime();
    vi.unstubAllGlobals();
  });

  it('U05-1/2: stale intraday refresh for A never triggers loadMarket or mutates state after switching to B', async () => {
    const defIntraday = createDeferred<{ exchange_tz: string; retention_days: number }>();
    apiMocks.fetchIndicators.mockResolvedValue({
      symbol: '600519.SH',
      timeframe: '5m',
      adj_type: 'none',
      count: 1,
      is_cached: false,
      rows: [makeBar('2026-12-25T14:55:00+08:00')],
    });
    apiMocks.fetchIntradayBars.mockReturnValueOnce(defIntraday.promise);

    const onError = vi.fn();
    let ws = renderMarket(onError);
    ws.setTimeframe('5m');
    ws = renderMarket(onError);
    await flushMicrotasks();
    ws = renderMarket(onError);

    const callsBeforeIntraday = apiMocks.fetchIndicators.mock.calls.length;
    const pendingRefresh = ws.handleFetchIntraday();
    ws = renderMarket(onError);
    expect(ws.isFetchingIntraday).toBe(true);

    // Switch to symbol B while A's intraday fetch is still pending.
    ws.setSelectedSymbol('AAPL.US');
    ws = renderMarket(onError);
    ws = renderMarket(onError); // observe effect cleanup state reset
    await flushMicrotasks();
    const callsAfterSwitch = apiMocks.fetchIndicators.mock.calls.length;
    expect(callsAfterSwitch).toBeGreaterThan(callsBeforeIntraday);
    expect(ws.isFetchingIntraday).toBe(false);

    // Now late response from A arrives with bogus timezone & retention days.
    defIntraday.resolve({ exchange_tz: 'Pacific/Honolulu', retention_days: 999 });
    await pendingRefresh;
    await flushMicrotasks();
    ws = renderMarket(onError);

    expect(ws.exchangeTz).not.toBe('Pacific/Honolulu');
    expect(ws.intradayRetentionDays).not.toBe(999);
    // Must NOT have triggered an extra loadMarket for stale symbol A.
    expect(apiMocks.fetchIndicators.mock.calls.length).toBe(callsAfterSwitch);
  });

  it('U05-2: A -> B -> A race excludes first-round A late success and late failure', async () => {
    const defA1 = createDeferred<unknown>();
    const defB = createDeferred<unknown>();
    const defA2 = createDeferred<unknown>();
    apiMocks.fetchIndicators
      .mockReturnValueOnce(defA1.promise)
      .mockReturnValueOnce(defB.promise)
      .mockReturnValueOnce(defA2.promise);

    const onError = vi.fn();
    let ws = renderMarket(onError); // triggers A1
    ws.setSelectedSymbol('AAPL.US');
    ws = renderMarket(onError); // triggers B
    ws.setSelectedSymbol('600519.SH');
    ws = renderMarket(onError); // triggers A2

    defA2.resolve({
      symbol: '600519.SH',
      timeframe: '1d',
      adj_type: 'none',
      count: 1,
      is_cached: false,
      rows: [makeBar('2026-12-25', 2222)],
    });
    await flushMicrotasks();
    ws = renderMarket(onError);
    expect(ws.bars[0]?.close).toBe(2222);
    expect(ws.isLoading).toBe(false);

    // First-round A1 rejects late — must NOT overwrite A2 or call onError.
    defA1.reject(new Error('late A1 failure'));
    defB.resolve({
      symbol: 'AAPL.US',
      timeframe: '1d',
      adj_type: 'none',
      count: 1,
      is_cached: false,
      rows: [makeBar('2026-12-25', 999)],
    });
    await flushMicrotasks();
    ws = renderMarket(onError);
    expect(ws.bars[0]?.close).toBe(2222);
    expect(onError).not.toHaveBeenCalled();
  });

  it('U05-3: IndicatorsResponse without quality reports UNKNOWN (never fabricates PASS)', async () => {
    apiMocks.fetchIndicators.mockResolvedValueOnce({
      symbol: '600519.SH',
      timeframe: '1d',
      adj_type: 'none',
      count: 1,
      is_cached: true,
      rows: [makeBar('2026-12-25', 1500)],
    });

    renderMarket();
    await flushMicrotasks();
    const ws = renderMarket();
    expect(ws.bars.length).toBe(1);
    expect(ws.qualityStatus).toBe('UNKNOWN');
    expect(ws.isCached).toBe(true);
    expect(ws.lastLoadedAt).toBeTruthy();

    // When backend supplies explicit data_quality_status, respect it.
    apiMocks.fetchIndicators.mockResolvedValueOnce({
      symbol: '600519.SH',
      timeframe: '1d',
      adj_type: 'none',
      count: 1,
      is_cached: false,
      data_quality_status: 'PASS',
      rows: [makeBar('2026-12-25', 1500)],
    });
    await ws.loadMarket();
    await flushMicrotasks();
    const ws2 = renderMarket();
    expect(ws2.qualityStatus).toBe('PASS');
  });

  it('U05-4: injectable freshness clock handles open/close boundary, cross-TZ & stale detection with zero network calls', () => {
    // 2026-12-25 is Friday. 02:00 UTC = 10:00 CST (CN trading), 21:00 Thu ET (US closed).
    const cnOpen = evaluateMarketFreshness({
      symbol: '600519.SH',
      latestBarTs: '2026-12-24',
      hasBars: true,
      now: new Date('2026-12-25T02:00:00Z'),
    });
    expect(cnOpen.marketStatus).toBe('trading');
    expect(cnOpen.isStale).toBe(false);

    // Same instant, after simulated sleep/wake to 08:00 UTC = 16:00 CST (CN closed, today bar expected).
    const cnClosedStale = evaluateMarketFreshness({
      symbol: '600519.SH',
      latestBarTs: '2026-12-24',
      hasBars: true,
      now: new Date('2026-12-25T08:00:00Z'),
    });
    expect(cnClosedStale.marketStatus).toBe('closed');
    expect(cnClosedStale.isStale).toBe(true);

    // Cross-timezone US check at 15:00 UTC = 10:00 EST (US open on Friday).
    const usOpen = evaluateMarketFreshness({
      symbol: 'AAPL.US',
      latestBarTs: '2026-12-24',
      hasBars: true,
      now: new Date('2026-12-25T15:00:00Z'),
    });
    expect(usOpen.exchangeTz).toBe('America/New_York');
    expect(usOpen.marketStatus).toBe('trading');
    expect(apiMocks.fetchIndicators).not.toHaveBeenCalled();
  });
});

describe('v0.12.2 U06: prediction model race, probabilities & fallback semantics', () => {
  beforeEach(() => {
    resetHookRuntime();
    vi.clearAllMocks();
    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
    });
    apiMocks.fetchArenaLeaderboard.mockResolvedValue(null);
  });

  afterEach(() => {
    resetHookRuntime();
    vi.unstubAllGlobals();
  });

  it('U06-1: MA -> MB out-of-order (MB succeeds, late MA fails or succeeds) keeps MB only', async () => {
    const defInit = createDeferred<PredictionResult | null>();
    const defMA = createDeferred<PredictionResult | null>();
    const defMB = createDeferred<PredictionResult | null>();
    apiMocks.fetchForecast
      .mockReturnValueOnce(defInit.promise)
      .mockReturnValueOnce(defMA.promise)
      .mockReturnValueOnce(defMB.promise);

    const stableT = (k: keyof typeof import('../../i18n/zhCN').zhCN, v?: Record<string, string | number>) =>
      translate('zh-CN', k, v);
    const opts = {
      selectedSymbol: '600519.SH',
      timeframe: '1d' as const,
      barsForSymbol: { symbol: '600519.SH', count: 120, ready: true },
      locale: 'zh-CN' as const,
      t: stableT,
    };

    let wb = renderPred(opts);
    defInit.resolve(makePrediction({ active_model_id: 'm-init' }));
    await flushMicrotasks();
    wb = renderPred(opts);

    const pMA = wb.handleSelectArenaModel('m-a', 'ridge');
    wb = renderPred(opts);
    const pMB = wb.handleSelectArenaModel('m-b', 'xgboost');

    defMB.resolve(makePrediction({ active_model_id: 'm-b', model_family: 'xgboost', point_estimate: 0.08 }));
    await pMB;
    await flushMicrotasks();
    wb = renderPred(opts);
    expect(wb.prediction?.active_model_id).toBe('m-b');
    expect(wb.selectedArenaModelId).toBe('m-b');

    // Late MA rejects — must NOT overwrite MB or surface an error!
    defMA.reject(new Error('late MA boom'));
    await pMA;
    await flushMicrotasks();
    wb = renderPred(opts);
    expect(wb.prediction?.active_model_id).toBe('m-b');
    expect(wb.predRunError).toBeNull();
  });

  it('U06-2: normalizeDirectionProbabilities preserves real 0 and rejects missing/NaN/out-of-range', () => {
    expect(normalizeDirectionProbabilities(undefined)).toEqual({
      up: null,
      flat: null,
      down: null,
      hasAnyValid: false,
    });
    expect(normalizeDirectionProbabilities({ up: 0, down: 0.4 })).toEqual({
      up: 0,
      flat: 0.6,
      down: 0.4,
      hasAnyValid: true,
    });
    expect(normalizeDirectionProbabilities({ up: Number.NaN, down: 1.5, flat: -0.1 })).toEqual({
      up: null,
      flat: null,
      down: null,
      hasAnyValid: false,
    });
    expect(
      isPredictionValidForView(makePrediction({ symbol: 'AAPL.US' }), {
        symbol: '600519.SH',
      }),
    ).toBe(false);
    expect(
      isPredictionValidForView(makePrediction({ timeframe: '1d' }), {
        symbol: '600519.SH',
        isIntraday: true,
        allowDailyOnIntraday: false,
      }),
    ).toBe(false);
    expect(
      isFiniteForecast(makePrediction({ upper_bound: Number.POSITIVE_INFINITY })),
    ).toBe(false);
    expect(
      resolveModelFallbackNotice(
        makePrediction({
          fallback_used: true,
          effective_family: 'naive_drift_baseline',
          fallback_reason: 'insufficient samples',
        }),
      ),
    ).toEqual({
      effectiveModel: 'NAIVE_DRIFT_BASELINE',
      reason: 'insufficient samples',
    });
  });

  it('U06-3: PredictionPanelCard distinguishes missing probabilities (walkForward-only) vs real 0% and shows fallback notice', () => {
    const baseProps = {
      activeSymbol: '600519.SH',
      totalBars: 120,
      quote: null,
      prediction: null,
      walkForward: {
        symbol: '600519.SH',
        horizon: 5,
        model_name: 'lightgbm_quant_model',
        mae: 0.012,
        rmse: 0.018,
        directional_accuracy: 0.58,
        outperformed_baseline: true,
        evaluation_detail: null,
      } as never,
      evaluationRun: null,
      evalHorizon: 5,
      evalModel: 'lightgbm_quant_model',
      isComparingModels: false,
      onEvalHorizonChange: () => {},
      onEvalModelChange: () => {},
      onRunCompare: () => {},
      predRunMode: 'recommended' as const,
      predDevicePref: 'auto' as const,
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
      colorScheme: 'INTL' as const,
    };

    // Case 1: walkForward exists but prediction is null -> unavailable, NOT 0%.
    const htmlEvalOnly = renderToStaticMarkup(
      React.createElement(I18nProvider, null, React.createElement(PredictionPanelCard, baseProps)),
    );
    expect(htmlEvalOnly).toContain('data-prob-state="unavailable"');
    expect(htmlEvalOnly).toContain('data-testid="pred-eval-only-hint"');
    expect(htmlEvalOnly).toContain('暂无预测概率');

    // Case 2: real 0% probability + fallback notice + intraday daily notice.
    const htmlRealZero = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PredictionPanelCard, {
          ...baseProps,
          walkForward: null,
          isIntradayMode: true,
          prediction: makePrediction({
            probabilities: { up: 0, flat: 0.4, down: 0.6 },
            fallback_used: true,
            effective_family: 'ridge_linear_baseline',
            fallback_reason: 'missing weights',
          }),
        }),
      ),
    );
    expect(htmlRealZero).toContain('data-prob-state="valid"');
    expect(htmlRealZero).toContain('>0%<');
    expect(htmlRealZero).toContain('data-testid="pred-fallback-notice"');
    expect(htmlRealZero).toContain('RIDGE_LINEAR_BASELINE');
    expect(htmlRealZero).toContain('missing weights');
    expect(htmlRealZero).toContain('日线预测');
  });

  it('U03/U04 cross-check: 30 randomized rounds with independent RequestGuards never overwrite or cross-cancel', () => {
    const marketGuard = createRequestGuard();
    const predGuard = createRequestGuard();
    const studyGuard = createRequestGuard();
    const i18nGuard = createRequestGuard();

    let seed = 20261225;
    const rand = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0x100000000;
    };

    for (let round = 0; round < 30; round++) {
      const mTickets = ['A', 'B', 'A'].map((k) => ({ k, t: marketGuard.next(k) }));
      const pTickets = ['M1', 'M2', 'M1'].map((k) => ({ k, t: predGuard.next(k) }));
      const sTickets = ['B1', 'B2'].map((k) => ({ k, t: studyGuard.next(k) }));
      const lTickets = ['en-US', 'zh-CN'].map((k) => ({ k, t: i18nGuard.next(k) }));

      // Shuffle delivery order per resource independently.
      const winnerM = mTickets[mTickets.length - 1];
      const winnerP = pTickets[pTickets.length - 1];
      const winnerS = sTickets[sTickets.length - 1];
      const winnerL = lTickets[lTickets.length - 1];

      const all = [...mTickets, ...pTickets, ...sTickets, ...lTickets].sort(() => rand() - 0.5);
      let marketAccepted = 0;
      let predAccepted = 0;
      let studyAccepted = 0;
      let i18nAccepted = 0;

      for (const item of all) {
        if (mTickets.includes(item) && marketGuard.isCurrent(item.t.token, item.k)) marketAccepted++;
        if (pTickets.includes(item) && predGuard.isCurrent(item.t.token, item.k)) predAccepted++;
        if (sTickets.includes(item) && studyGuard.isCurrent(item.t.token, item.k)) studyAccepted++;
        if (lTickets.includes(item) && i18nGuard.isCurrent(item.t.token, item.k)) i18nAccepted++;
      }

      expect(marketAccepted).toBe(1);
      expect(predAccepted).toBe(1);
      expect(studyAccepted).toBe(1);
      expect(i18nAccepted).toBe(1);
      expect(marketGuard.currentToken()).toBe(winnerM.t.token);
      expect(predGuard.currentToken()).toBe(winnerP.t.token);
      expect(studyGuard.currentToken()).toBe(winnerS.t.token);
      expect(i18nGuard.currentToken()).toBe(winnerL.t.token);
    }
  });
});
