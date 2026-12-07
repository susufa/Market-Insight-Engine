import { describe, expect, it } from 'vitest';
import { buildChartFanCoordinates } from '../arenaUtils';
import { QUICK_HORIZONS } from '../../components/PredictionPanelCard';
import { HORIZON_OPTIONS } from '../../components/ModelTrainingModal';
import type { PredictionResult } from '../../types';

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
