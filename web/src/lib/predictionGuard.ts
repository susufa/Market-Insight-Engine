import type { PredictionResult } from '../types';

export interface NormalizedDirectionProbabilities {
  up: number | null;
  flat: number | null;
  down: number | null;
  hasAnyValid: boolean;
}

/** Accept only finite numbers strictly within [0, 1]. Real 0 is preserved; invalid/missing returns null. */
export function normalizeUnitProbability(value: unknown): number | null {
  if (typeof value !== 'number' || !Number.isFinite(value)) return null;
  if (value < 0 || value > 1) return null;
  return value;
}

/**
 * Normalize prediction direction probabilities without coercing missing values into 0%.
 * Only computes residual `flat` probability when both `up` and `down` are valid and sum <= 1.
 */
export function normalizeDirectionProbabilities(
  probabilities: Record<string, unknown> | null | undefined,
): NormalizedDirectionProbabilities {
  if (!probabilities || typeof probabilities !== 'object') {
    return { up: null, flat: null, down: null, hasAnyValid: false };
  }
  const up = normalizeUnitProbability(probabilities.up);
  const down = normalizeUnitProbability(probabilities.down);
  const explicitFlat = normalizeUnitProbability(
    probabilities.flat !== undefined ? probabilities.flat : probabilities.neutral,
  );
  let flat = explicitFlat;
  if (flat === null && up !== null && down !== null) {
    const residual = 1 - up - down;
    if (residual >= -1e-4 && residual <= 1 + 1e-4) {
      flat = Math.max(0, Math.min(1, residual));
    }
  }
  return {
    up,
    flat,
    down,
    hasAnyValid: up !== null || flat !== null || down !== null,
  };
}

/** Verify core forecast point & interval bounds are finite numbers suitable for fan projection. */
export function isFiniteForecast(prediction: PredictionResult | null | undefined): boolean {
  if (!prediction) return false;
  return (
    typeof prediction.point_estimate === 'number' &&
    Number.isFinite(prediction.point_estimate) &&
    typeof prediction.lower_bound === 'number' &&
    Number.isFinite(prediction.lower_bound) &&
    typeof prediction.upper_bound === 'number' &&
    Number.isFinite(prediction.upper_bound)
  );
}

export interface PredictionViewContext {
  symbol: string;
  horizon?: number;
  modelId?: string | null;
  isIntraday?: boolean;
  allowDailyOnIntraday?: boolean;
}

/** Validate that a prediction result belongs to the active view context. */
export function isPredictionValidForView(
  prediction: PredictionResult | null | undefined,
  ctx: PredictionViewContext,
): boolean {
  if (!prediction || !ctx.symbol) return false;
  if (prediction.symbol.trim().toUpperCase() !== ctx.symbol.trim().toUpperCase()) {
    return false;
  }
  if (ctx.horizon !== undefined && prediction.horizon !== ctx.horizon) {
    return false;
  }
  if (ctx.isIntraday && !ctx.allowDailyOnIntraday && prediction.timeframe === '1d') {
    return false;
  }
  if (
    ctx.modelId &&
    prediction.active_model_id &&
    prediction.active_model_id !== ctx.modelId &&
    !prediction.fallback_used
  ) {
    return false;
  }
  return isFiniteForecast(prediction);
}

export interface ModelFallbackNotice {
  effectiveModel: string;
  reason: string | null;
}

/** Surface real effective model & fallback reason whenever backend fell back from requested model. */
export function resolveModelFallbackNotice(
  prediction: PredictionResult | null | undefined,
): ModelFallbackNotice | null {
  if (!prediction || !prediction.fallback_used) return null;
  const effectiveModel = (
    prediction.effective_family ||
    prediction.model_family ||
    prediction.model_name ||
    'unknown'
  ).toUpperCase();
  const reason =
    typeof prediction.fallback_reason === 'string' && prediction.fallback_reason.trim().length > 0
      ? prediction.fallback_reason.trim()
      : null;
  return { effectiveModel, reason };
}
