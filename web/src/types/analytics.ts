// Domain types split from web/src/types.ts (v0.11.5)

export interface IndexTicker {
  symbol: string;
  name: string;
  price: number;
  change: number;
  pct_change: number;
}

export interface BreadthReport {
  trade_date: string;
  market: string;
  total_universe_count: number;
  active_traded_count: number;
  suspended_count: number;
  missing_count: number;
  advance_count: number;
  decline_count: number;
  flat_count: number;
  advance_ratio: number;
  decline_ratio: number;
  median_change_pct: number;
  mean_change_pct: number;
  limit_up_count: number;
  limit_down_count: number;
  distribution: Record<string, number>;
  coverage_rate: number;
  survivorship_bias_warning: string;
}

export interface SectorSummary {
  sector_name: string;
  constituent_count: number;
  active_count: number;
  suspended_count: number;
  advance_count: number;
  decline_count: number;
  flat_count: number;
  avg_change_pct: number;
  total_volume: number;
  total_amount: number;
  relative_strength_vs_bench: number;
  top_performer: string;
  top_performer_pct: number;
  worst_performer: string;
  worst_performer_pct: number;
  constituents_source: string;
  updated_at: string;
}

export interface RelativePerformance {
  symbol: string;
  benchmark_symbol: string;
  sample_count: number;
  start_date: string;
  end_date: string;
  beta: number;
  alpha_annualized: number;
  correlation: number;
  r_squared: number;
  stock_annualized_return: number;
  benchmark_annualized_return: number;
  stock_volatility_annualized: number;
  benchmark_volatility_annualized: number;
  cumulative_excess_return: number;
}

export interface PredictionResult {
  symbol: string;
  as_of: string;
  horizon: number;
  timeframe: string;
  model_name: string;
  model_version: string;
  point_estimate: number;
  lower_bound: number;
  upper_bound: number;
  lower_bound_95?: number | null;
  upper_bound_95?: number | null;
  target_name?: string;
  target_unit?: string;
  confidence: number;
  probabilities: Record<string, number>;
  feature_importance: Record<string, number>;
  train_date_range: [string, string];
  test_evaluation: Record<string, number>;
  disclaimer: string;
  data_origin?: 'real_provider' | 'manual_import' | 'synthetic_test' | 'unknown';
  is_synthetic?: boolean;
  data_source?: string;
  warning_message?: string;
  model_id?: string | null;
  model_scope?: string;
  threshold_policy?: Record<string, unknown>;
  uncertainty_source?: string;
  loaded_from_artifact?: boolean;
  active_model_id?: string | null;
  model_family?: string | null;
  effective_family?: string | null;
  fallback_used?: boolean;
  fallback_reason?: string | null;
  trained_at?: string | null;
  conformal_calibration?: Record<string, unknown> | null;
  band_80_lower?: number[];
  band_80_upper?: number[];
  band_95_lower?: number[];
  band_95_upper?: number[];
  point_curve?: number[];
  ensemble_weights?: EnsembleMemberWeight[];
  ensemble_meta?: EnsembleMetadata | null;
  plugin_id?: string | null;
  status?: string;
  requires_training?: boolean;
  guidance?: string | null;
  adj_type?: string;
  data_snapshot_epoch?: number | null;
  write_epoch?: number | null;
  feature_schema_version?: string;
}

export interface EnsembleMemberWeight {
  model_family: string;
  model_id?: string | null;
  weight: number;
  oos_mae?: number;
  interval_score?: number;
  picp_80?: number;
  sample_count?: number;
}

export interface EnsembleMetadata {
  naive_fallback?: boolean;
  naive_mae?: number | null;
  excluded_models?: Array<{ model_family: string; reason: string }>;
  member_count?: number;
  dispersion_std?: number;
  vol_reduction_pct?: number;
}

export interface FoldEvaluationRecord {
  fold_index: number;
  status: string;
  error?: string | null;
  horizon: number;
  gap_size: number;
  purged_count: number;
  train_start: string;
  train_end: string;
  test_start: string;
  test_end: string;
  train_sample_count: number;
  test_sample_count: number;
  valid_sample_count: number;
  invalid_prediction_count: number;
  uncertainty_source: string;
  regression?: { mae: number; rmse: number; median_ae: number; normalized_mae: number } | null;
  direction?: { directional_accuracy: number; sign_win_rate: number; macro_f1: number } | null;
  interval_80?: { picp: number; mean_width: number; interval_score: number; calibration_status: string } | null;
  interval_95?: { picp: number; mean_width: number; interval_score: number; calibration_status: string } | null;
}

export interface ModelEvaluationDetail {
  model_name: string;
  model_version: string;
  model_id?: string | null;
  symbol: string;
  horizon: number;
  timeframe: string;
  status: string;
  error?: string | null;
  total_folds: number;
  succeeded_folds: number;
  failed_folds: number;
  total_test_samples: number;
  valid_test_samples: number;
  invalid_test_samples: number;
  test_start?: string | null;
  test_end?: string | null;
  pooled_regression?: { mae: number; rmse: number; median_ae: number; normalized_mae: number } | null;
  pooled_direction?: { directional_accuracy: number; sign_win_rate: number; macro_f1: number } | null;
  pooled_interval_80?: { nominal_confidence: number; picp: number; coverage_gap: number; mean_width: number; interval_score: number; calibration_status: string } | null;
  pooled_interval_95?: { nominal_confidence: number; picp: number; coverage_gap: number; mean_width: number; interval_score: number; calibration_status: string } | null;
  folds: FoldEvaluationRecord[];
}

export interface LeaderboardRow {
  rank: number;
  model_name: string;
  model_id?: string | null;
  status: string;
  valid_test_samples: number;
  failed_folds: number;
  mae?: number | null;
  rmse?: number | null;
  median_ae?: number | null;
  directional_accuracy?: number | null;
  macro_f1?: number | null;
  picp_80?: number | null;
  mean_width_80?: number | null;
  interval_score_80?: number | null;
  picp_95?: number | null;
  mean_width_95?: number | null;
  interval_score_95?: number | null;
  sharpe_approx?: number | null;
  error?: string | null;
}

export interface EvaluationRunRecord {
  evaluation_id: string;
  symbol: string;
  horizon: number;
  timeframe: string;
  threshold_mode: string;
  code_version: string;
  feature_schema_hash: string;
  input_data_fingerprint: string;
  sample_count: number;
  sample_start: string;
  sample_end: string;
  baseline_model: string;
  models: ModelEvaluationDetail[];
  leaderboard: LeaderboardRow[];
  fairness_audit: {
    identical_target_spec: boolean;
    identical_horizon: boolean;
    identical_fold_count: boolean;
    identical_valid_samples: boolean;
    common_valid_sample_count: number;
    notes: string[];
  };
  is_synthetic: boolean;
  warning_message?: string | null;
  created_at: string;
}

export interface ModelEvaluationSummary {
  model_name: string;
  model_version: string;
  model_id?: string | null;
  symbol?: string | null;
  horizon?: number;
  timeframe?: string;
  sample_count: number;
  fold_count: number;
  failed_folds?: number;
  invalid_samples?: number;
  win_rate: number;
  directional_accuracy?: number | null;
  macro_f1?: number | null;
  picp_80?: number | null;
  picp_95?: number | null;
  interval_score_80?: number | null;
  sharpe_ratio: number;
  max_drawdown: number;
  mae: number;
  rmse: number;
  baseline_win_rate: number;
  baseline_sharpe: number;
  outperformed_baseline: boolean;
  oof_residual_std?: number | null;
  threshold_policy?: Record<string, unknown>;
  uncertainty_source?: string;
  artifact_persisted?: boolean;
  evaluation_detail?: ModelEvaluationDetail | null;
  evaluation_time: string;
  data_origin?: 'real_provider' | 'manual_import' | 'synthetic_test' | 'unknown';
  is_synthetic?: boolean;
  data_source?: string;
  warning_message?: string;
}

export interface ModelCatalogItem {
  name: string;
  version: string;
  type: string;
  description: string;
}

