import { describe, expect, it } from 'vitest';
import {
  buildChartFanCoordinates,
  formatEnsembleWeightShares,
  sortArenaLeaderboard,
} from '../arenaUtils';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { enUS } from '../../i18n/enUS';
import type { ArenaLeaderboardRow, EnsembleMemberWeight, PredictionResult } from '../../types';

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
