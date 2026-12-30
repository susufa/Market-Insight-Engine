// Consolidated domain test suite: ml_ui.test.ts
// Sources: arenaUi.test.ts, mlTraining.test.ts, prediction1dHorizon.test.ts

import { describe, expect, it, afterEach, vi } from 'vitest';
import { buildChartFanCoordinates, formatEnsembleWeightShares, sortArenaLeaderboard } from '../arenaUtils';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { enUS } from '../../i18n/enUS';
import type { ArenaLeaderboardRow, EnsembleMemberWeight, PredictionResult } from '../../types';
import { cancelMlTask, deleteMlModel, fetchMlModels, fetchMlStatus, fetchMlTask, setDefaultMlModel, trainMlModels } from '../../api';
import { QUICK_HORIZONS } from '../../components/PredictionPanelCard';
import { HORIZON_OPTIONS } from '../../components/ModelTrainingModal';

// --- Merged from arenaUi.test.ts ---
describe('0.6.6 Arena leaderboard sorting, fan band coordinates, and i18n parity', () => {
  it('sorts arena leaderboard champion-first deterministically', () => {
    const sample = [
      { rank: 3, composite_score: 68.1, mae: 0.025, model_family: 'ridge' },
      { rank: 1, composite_score: 84.5, mae: 0.018, model_family: 'lightgbm' },
      { rank: 2, composite_score: 79.2, mae: 0.021, model_family: 'xgboost' },
    ] as ArenaLeaderboardRow[];

    const sorted = sortArenaLeaderboard(sample);
    expect(sorted.map((r) => r.model_family)).toEqual(['lightgbm', 'xgboost', 'ridge']);
  });

  it('builds strictly non-crossing 80% / 95% chart fan steps for both calibrated curves and scalar fallback', () => {
    const withCurves = {
      symbol: '600519.SH',
      horizon: 5,
      point_estimate: 0.03,
      lower_bound: -0.01,
      upper_bound: 0.07,
      lower_bound_95: -0.03,
      upper_bound_95: 0.09,
      point_curve: [0.006, 0.012, 0.018, 0.024, 0.03],
      band_80_lower: [-0.012, -0.016, -0.015, -0.012, -0.01],
      band_80_upper: [0.024, 0.04, 0.051, 0.06, 0.07],
      band_95_lower: [-0.025, -0.03, -0.031, -0.03, -0.03],
      band_95_upper: [0.036, 0.054, 0.068, 0.08, 0.09],
    } as unknown as PredictionResult;

    const steps = buildChartFanCoordinates(withCurves, 1500, 5);
    expect(steps).toHaveLength(5);
    for (const st of steps) {
      expect(st.lo95).toBeLessThanOrEqual(st.lo80);
      expect(st.lo80).toBeLessThanOrEqual(st.pointClose);
      expect(st.pointClose).toBeLessThanOrEqual(st.up80);
      expect(st.up80).toBeLessThanOrEqual(st.up95);
    }

    const legacyScalar = {
      symbol: '600519.SH',
      horizon: 5,
      point_estimate: 0.02,
      lower_bound: -0.015,
      upper_bound: 0.055,
    } as unknown as PredictionResult;
    const fallbackSteps = buildChartFanCoordinates(legacyScalar, 100, 5);
    expect(fallbackSteps).toHaveLength(5);
    expect(fallbackSteps[4].pointClose).toBeCloseTo(102, 5);
  });

  it('keeps 0.6.6 Arena & modal keys translated across zh-CN, zh-TW, and en-US', () => {
    const keys = [
      'pred.arenaTab',
      'pred.runArenaBtn',
      'pred.arenaFairHash',
      'train.modeSingle',
      'train.modeArena',
      'train.startArenaBtn',
      'train.arenaCompletedNotice',
    ] as const;

    for (const k of keys) {
      expect(zhCN[k]).toBeTruthy();
      expect(zhTW[k]).toBeTruthy();
      expect(enUS[k]).toBeTruthy();
    }
  });

  it('formats dynamic ensemble weights descending and covers 0.6.7 trilingual plugin keys', () => {
    const shares = formatEnsembleWeightShares([
      { model_family: 'lightgbm', weight: 0.2 },
      { model_family: 'ets_arima', weight: 0.46 },
      { model_family: 'elasticnet_vol', weight: 0.34 },
      { model_family: 'bad_zero', weight: 0 },
    ] as EnsembleMemberWeight[]);

    expect(shares.map((s) => `${s.label}:${s.pctText}`)).toEqual([
      'ETS_ARIMA:46%',
      'ELASTICNET_VOL:34%',
      'LIGHTGBM:20%',
    ]);

    const keys067 = [
      'pred.ensembleWeightsHeader',
      'pred.ensembleNaiveFallback',
      'pred.ensembleVolReduction',
      'train.pluginsHeader',
      'train.scanPluginsBtn',
      'train.pluginStatusVerified',
      'train.pluginStatusRejected',
      'train.pluginStatusRuntimeUnavailable',
    ] as const;

    for (const k of keys067) {
      expect(zhCN[k]).toBeTruthy();
      expect(zhTW[k]).toBeTruthy();
      expect(enUS[k]).toBeTruthy();
    }
  });
});

// --- Merged from mlTraining.test.ts ---
describe('0.6.5 ML training & model registry client helpers', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('calls /api/v1/ml/* lifecycle endpoints with expected payloads', async () => {
    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => ({ status: 'active', registered_models: 1 }),
    });
    vi.stubGlobal('fetch', fetchMock);

    const status = await fetchMlStatus();
    expect(status?.status).toBe('active');

    await trainMlModels({
      symbol: '600519.SH',
      horizons: [1, 5, 20],
      model_family: 'lgbm',
      set_as_default: true,
    });
    await fetchMlTask('trn_123');
    await cancelMlTask('trn_123');
    await fetchMlModels({ symbol: '600519.SH' });
    await setDefaultMlModel('mdl_1');
    await deleteMlModel('mdl_1');

    const calledUrls = fetchMock.mock.calls.map((c) => String(c[0]));
    expect(calledUrls).toEqual([
      '/api/v1/ml/status',
      '/api/v1/ml/train',
      '/api/v1/ml/tasks/trn_123',
      '/api/v1/ml/tasks/trn_123/cancel',
      '/api/v1/ml/models?symbol=600519.SH',
      '/api/v1/ml/models/mdl_1',
      '/api/v1/ml/models/mdl_1',
    ]);
  });

  it('keeps all 0.6.5 training UI translation keys synchronized across locales', () => {
    const requiredKeys = [
      'pred.trainingBtn',
      'train.title',
      'train.startBtn',
      'train.retrainBtn',
      'train.cancelBtn',
      'train.setDefaultBtn',
      'train.deleteBtn',
      'train.confirmDeleteBtn',
    ] as const;

    for (const k of requiredKeys) {
      expect(zhCN[k]).toBeTruthy();
      expect(zhTW[k]).toBeTruthy();
      expect(enUS[k]).toBeTruthy();
    }
  });
});

// --- Merged from prediction1dHorizon.test.ts ---
describe('1D short-horizon forecast coordinates & UI options (0.7.2)', () => {
  it('computes valid monotonic 1D next-bar fan coordinates with zero empty/inverted bounds', () => {
    const pred1D = {
      symbol: '600519.SH',
      horizon: 1,
      timeframe: '1d',
      model_name: 'ridge_linear_baseline',
      model_version: '0.7.2',
      model_family: 'ridge',
      as_of: '2026-12-06T00:00:00Z',
      point_estimate: 0.0085,
      lower_bound: -0.011,
      upper_bound: 0.028,
      lower_bound_95: -0.021,
      upper_bound_95: 0.039,
      confidence: 0.8,
      probabilities: { up: 0.58, neutral: 0.24, down: 0.18 },
      feature_importance: {},
      train_date_range: ['2026-01-01', '2026-12-06'],
      disclaimer: 'Research only.',
      point_curve: [0.0085],
      band_80_lower: [-0.011],
      band_80_upper: [0.028],
      band_95_lower: [-0.021],
      band_95_upper: [0.039],
    } as unknown as PredictionResult;

    const steps = buildChartFanCoordinates(pred1D, 1500, 5);
    expect(steps).toHaveLength(1);
    const s = steps[0];
    expect(s.step).toBe(1);
    expect(s.lo95).toBeLessThanOrEqual(s.lo80);
    expect(s.lo80).toBeLessThanOrEqual(s.pointClose);
    expect(s.pointClose).toBeLessThanOrEqual(s.up80);
    expect(s.up80).toBeLessThanOrEqual(s.up95);
    expect(s.pointClose).toBeCloseTo(1500 * 1.0085, 4);
  });

  it('exposes complete 1D / 5D / 10D / 20D horizons in PredictionPanelCard and ModelTrainingModal', () => {
    expect([...QUICK_HORIZONS]).toEqual([1, 5, 10, 20]);
    expect([...HORIZON_OPTIONS]).toEqual([1, 5, 10, 20]);
  });
});
