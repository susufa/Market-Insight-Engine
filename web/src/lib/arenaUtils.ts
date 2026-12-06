import type { ArenaLeaderboardRow, EnsembleMemberWeight, PredictionResult } from '../types';

export interface FormattedEnsembleShare {
  model_family: string;
  label: string;
  pctText: string;
  weightPct: number;
  model_id?: string | null;
}

export function formatEnsembleWeightShares(
  weights: EnsembleMemberWeight[] | undefined | null,
): FormattedEnsembleShare[] {
  if (!weights || weights.length === 0) return [];
  return [...weights]
    .filter((w) => Number.isFinite(w.weight) && w.weight > 0)
    .sort((a, b) => b.weight - a.weight)
    .map((w) => {
      const pct = Math.round(w.weight * 100);
      return {
        model_family: w.model_family,
        label: w.model_family.toUpperCase(),
        pctText: `${pct}%`,
        weightPct: Math.max(2, Math.min(100, pct)),
        model_id: w.model_id,
      };
    });
}

export interface FanBandStep {
  step: number;
  pointClose: number;
  lo80: number;
  up80: number;
  lo95: number;
  up95: number;
}

/**
 * Sort Arena leaderboard deterministically: champion first (`rank` asc), then `composite_score` desc,
 * then `mae` asc.
 */
export function sortArenaLeaderboard(rows: ArenaLeaderboardRow[]): ArenaLeaderboardRow[] {
  return [...rows].sort((a, b) => {
    if (a.rank !== b.rank) return a.rank - b.rank;
    if (a.composite_score !== b.composite_score) return b.composite_score - a.composite_score;
    return a.mae - b.mae;
  });
}

/**
 * Derive monotonic multi-step `[1..horizon]` 80%/95% fan coordinates anchored at `anchorClose`
 * directly from backend conformal trajectory curves (falling back gracefully to sqrt bridge).
 */
export function buildChartFanCoordinates(
  prediction: PredictionResult,
  anchorClose: number,
  horizonSlots: number,
): FanBandStep[] {
  const slots = Math.max(1, Math.round(horizonSlots));
  const ptCurve = prediction.point_curve ?? [];
  const l80Curve = prediction.band_80_lower ?? [];
  const u80Curve = prediction.band_80_upper ?? [];
  const l95Curve = prediction.band_95_lower ?? [];
  const u95Curve = prediction.band_95_upper ?? [];

  if (
    ptCurve.length > 0 &&
    l80Curve.length === ptCurve.length &&
    u80Curve.length === ptCurve.length &&
    l95Curve.length === ptCurve.length &&
    u95Curve.length === ptCurve.length
  ) {
    return ptCurve.map((pt, idx) => {
      const l80 = Math.min(pt, l80Curve[idx]);
      const u80 = Math.max(pt, u80Curve[idx]);
      const l95 = Math.min(l80, l95Curve[idx]);
      const u95 = Math.max(u80, u95Curve[idx]);
      return {
        step: idx + 1,
        pointClose: anchorClose * (1 + pt),
        lo80: anchorClose * (1 + l80),
        up80: anchorClose * (1 + u80),
        lo95: anchorClose * (1 + l95),
        up95: anchorClose * (1 + u95),
      };
    });
  }

  // Fallback smooth sqrt bridge when legacy scalar bounds are supplied
  const r80Low = Math.max(0, prediction.point_estimate - prediction.lower_bound);
  const r80High = Math.max(0, prediction.upper_bound - prediction.point_estimate);
  const lo95Raw = prediction.lower_bound_95 ?? prediction.lower_bound * 1.45;
  const up95Raw = prediction.upper_bound_95 ?? prediction.upper_bound * 1.45;
  const r95Low = Math.max(r80Low, prediction.point_estimate - lo95Raw);
  const r95High = Math.max(r80High, up95Raw - prediction.point_estimate);

  const steps: FanBandStep[] = [];
  for (let s = 1; s <= slots; s++) {
    const fPt = s / slots;
    const fBand = Math.sqrt(s / slots);
    const pt = prediction.point_estimate * fPt;
    const l80 = pt - r80Low * fBand;
    const u80 = pt + r80High * fBand;
    const l95 = Math.min(l80, pt - r95Low * fBand);
    const u95 = Math.max(u80, pt + r95High * fBand);
    steps.push({
      step: s,
      pointClose: anchorClose * (1 + pt),
      lo80: anchorClose * (1 + l80),
      up80: anchorClose * (1 + u80),
      lo95: anchorClose * (1 + l95),
      up95: anchorClose * (1 + u95),
    });
  }
  return steps;
}
