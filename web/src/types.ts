export type Market = 'CN_A' | 'CN_HK' | 'US' | 'INDEX';
export type Timeframe = '1d' | '1w' | '1M' | '1Q' | '1Y';
export type AdjustType = 'none' | 'qfq' | 'hfq';
export type ColorScheme = 'CN' | 'INTL';
export type SubChartIndicator = 'VOL' | 'MACD' | 'RSI' | 'KDJ' | 'ATR';

export interface Security {
  symbol: string;
  name: string;
  en_name?: string;
  pinyin_initials?: string;
  industry?: string;
  market: Market;
  asset_type: string;
  listing_status: string;
  listed_date?: string | null;
  currency: string;
}

export interface BarItem {
  ts: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  amount: number;
}

export interface IndicatorRow extends BarItem {
  ma_5?: number | null;
  ma_10?: number | null;
  ma_20?: number | null;
  ma_60?: number | null;
  ema_12?: number | null;
  ema_26?: number | null;
  macd_dif?: number | null;
  macd_dea?: number | null;
  macd_hist?: number | null;
  rsi_6?: number | null;
  rsi_12?: number | null;
  rsi_14?: number | null;
  rsi_24?: number | null;
  kdj_k?: number | null;
  kdj_d?: number | null;
  kdj_j?: number | null;
  boll_upper?: number | null;
  boll_mid?: number | null;
  boll_lower?: number | null;
  atr_14?: number | null;
}

export interface IndicatorsResponse {
  symbol: string;
  timeframe: string;
  adj_type: string;
  count: number;
  is_cached: boolean;
  rows: IndicatorRow[];
}

export interface BarsResponse {
  symbol: string;
  timeframe: string;
  adj_type: string;
  count: number;
  data_quality_status: string;
  source_id: string;
  updated_at: string;
  is_cached: boolean;
  bars: BarItem[];
  data_origin?: string;
  source_interface?: string;
  data_fingerprint?: string;
}

export interface QuoteResponse {
  symbol: string;
  last_price: number;
  open: number;
  high: number;
  low: number;
  prev_close: number;
  change: number;
  pct_change: number;
  volume: number;
  amount: number;
  ts: string;
  timeframe: string;
  data_origin?: string;
  source_interface?: string;
}

export interface AcquisitionTaskItem {
  item_id: number;
  symbol: string;
  status: 'PENDING' | 'RUNNING' | 'SUCCESS' | 'FAILED' | 'INTERRUPTED' | 'SKIPPED';
  row_count: number;
  provider_used?: string | null;
  source_interface?: string | null;
  execution_latency_ms?: number | null;
  error_message?: string | null;
  started_at?: string | null;
  finished_at?: string | null;
}

export type AcquisitionScope = 'symbols' | 'watchlist' | 'pool' | 'all';
export type AcquisitionPoolName = 'hs300' | 'zz500' | 'cyb50' | 'watchlist';
export type AcquisitionDateMode = 'smart_incremental' | 'all_history' | 'preset' | 'custom';
export type AcquisitionPresetRange = '3m' | '1y' | '3y' | '5y';

export interface AcquisitionFailedItem {
  symbol: string;
  error_message: string;
  attempts: number;
}

export interface AcquisitionTaskRecord {
  task_id: string;
  status:
    | 'PENDING'
    | 'RUNNING'
    | 'PAUSED'
    | 'SUCCESS'
    | 'PARTIAL_SUCCESS'
    | 'FAILED'
    | 'CANCELLED'
    | 'INTERRUPTED';
  symbols: string[];
  timeframe: string;
  start_date: string;
  end_date: string;
  total_symbols: number;
  completed_symbols: number;
  skipped_symbols?: number;
  completed_count?: number;
  skipped_count?: number;
  failed_symbols: number;
  failed_count?: number;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  last_heartbeat_at?: string | null;
  error_message?: string | null;
  params?: Record<string, any>;
  items?: AcquisitionTaskItem[];
  progress_percent?: number;
  elapsed_seconds?: number | null;
  eta_seconds?: number | null;
  symbols_per_minute?: number | null;
  current_symbol?: string | null;
  failed_items?: AcquisitionFailedItem[];
  task_type?: 'acquisition' | 'training' | 'evaluation' | 'backtest';
  compute_device?: 'cpu' | 'gpu' | 'auto';
}

export interface AcquisitionTaskEventSnapshot {
  task_id: string;
  status: AcquisitionTaskRecord['status'];
  total_symbols: number;
  completed_symbols: number;
  skipped_symbols?: number;
  completed_count?: number;
  skipped_count?: number;
  failed_symbols: number;
  failed_count?: number;
  progress_percent: number;
  elapsed_seconds?: number | null;
  eta_seconds?: number | null;
  symbols_per_minute?: number | null;
  current_symbol?: string | null;
  failed_items?: AcquisitionFailedItem[];
  task_type?: 'acquisition' | 'training' | 'evaluation' | 'backtest';
  compute_device?: 'cpu' | 'gpu' | 'auto';
}

export interface AcquisitionPreflightRequest {
  symbols?: string[];
  scope: AcquisitionScope;
  pool_name?: AcquisitionPoolName;
  timeframe?: string;
  date_mode: AcquisitionDateMode;
  preset_range?: AcquisitionPresetRange;
  start_date?: string;
  end_date?: string;
}

export interface AcquisitionPreflightResponse {
  scope: AcquisitionScope;
  date_mode: AcquisitionDateMode;
  timeframe: string;
  resolved_symbol_count: number;
  symbols_needing_update: number;
  already_up_to_date_count: number;
  estimated_batches: number;
  recommended_lane: 'fast_snapshot' | 'slow_history_lane' | 'standard';
  estimated_minutes: number;
  start_date: string;
  end_date: string;
  sample_symbols: string[];
}

export interface CreateAcquisitionTaskRequest {
  symbols?: string[];
  scope?: AcquisitionScope;
  pool_name?: AcquisitionPoolName;
  timeframe?: string;
  date_mode?: AcquisitionDateMode;
  preset_range?: AcquisitionPresetRange;
  start_date?: string;
  end_date?: string;
  provider_preference?: string;
  force_refresh?: boolean;
  task_type?: 'acquisition' | 'training' | 'evaluation' | 'backtest';
  compute_device?: 'cpu' | 'gpu' | 'auto';
}

export interface SecuritiesResponse {
  total: number;
  items: Security[];
}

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

export interface IndexQuote {
  symbol: string;
  label: string;
  price: number | null;
  pct: number | null;
  asOf?: string | null;
}

export type ThemeMode = 'dark' | 'light';

export interface BackendErrorPayload {
  code: string;
  detail: string;
  meta?: Record<string, unknown>;
  request_id?: string;
}

export interface SecretProviderPublicView {
  enabled: boolean;
  token_configured: boolean;
  token_masked?: string | null;
}

export interface CustomProviderPublicView extends SecretProviderPublicView {
  base_url?: string | null;
}

export interface ProviderNetworkConfig {
  http_proxy?: string | null;
  https_proxy?: string | null;
  ca_bundle_path?: string | null;
}

export interface ProviderConfigPublicView {
  akshare: { enabled: boolean };
  tushare: SecretProviderPublicView;
  custom: CustomProviderPublicView;
  network: ProviderNetworkConfig;
  updated_at?: string | null;
}

export interface ProviderConfigUpdatePayload {
  akshare?: { enabled?: boolean };
  tushare?: { enabled?: boolean; token?: string | null };
  custom?: { enabled?: boolean; base_url?: string | null; token?: string | null };
  network?: {
    http_proxy?: string | null;
    https_proxy?: string | null;
    ca_bundle_path?: string | null;
  };
}

export interface ProviderTestRequest {
  provider_id: 'akshare' | 'tushare' | 'custom';
  base_url?: string | null;
  timeout_seconds?: number;
}

export interface ProviderTestResult {
  provider_id: string;
  ok: boolean;
  latency_ms?: number | null;
  error_code?: string | null;
  detail: string;
  checked_at: string;
}

export interface SystemOverview {
  cached_securities_count: number;
  covered_symbols_count: number;
  latest_bar_date?: string | null;
  watchlist_count: number;
  providers: Record<string, { enabled?: boolean; configured?: boolean }>;
}

export interface WatchlistItem {
  symbol: string;
  name: string;
  market: string;
  note: string;
  sort_order: number;
  created_at: string;
  updated_at: string;
}

export interface WatchlistResponse {
  total: number;
  items: WatchlistItem[];
}

export type PredictionExecutionMode = 'recommended' | 'compare_all';
export type PredictionDevicePreference = 'auto' | 'cpu' | 'gpu';

export interface PredictionRunRequest {
  symbol: string;
  timeframe?: Timeframe;
  horizon?: number;
  mode?: PredictionExecutionMode;
  model_name?: string;
  force_retrain?: boolean;
  device_preference?: PredictionDevicePreference;
  allow_synthetic?: boolean;
}

export interface PredictionConsensus {
  total_models: number;
  bullish_count: number;
  bearish_count: number;
  neutral_count: number;
  agreement_level: 'strong' | 'moderate' | 'divergent';
  consensus_direction: 'bullish' | 'bearish' | 'neutral' | 'mixed';
  consensus_return_low: number;
  consensus_return_high: number;
  summary_text: string;
}

export interface BaselineCheckSummary {
  beats_naive_baseline?: boolean | null;
  direction_accuracy?: number | null;
  mae?: number | null;
  reliability_status: string;
}

export interface PredictionRunResultPayload {
  execution_path: 'fast_inference' | 'async_training';
  symbol: string;
  timeframe: string;
  horizon: number;
  mode: PredictionExecutionMode;
  device_used: string;
  device_notice?: string | null;
  weights_trained_as_of?: string | null;
  primary_prediction: PredictionResult;
  model_predictions: PredictionResult[];
  consensus: PredictionConsensus;
  baseline_check: BaselineCheckSummary;
}

export interface PredictionTaskInfo {
  task_id: string;
  operation: string;
  symbol: string;
  model_name: string;
  horizon: number;
  status: 'pending' | 'running' | 'completed' | 'failed' | 'timeout' | 'cancel_requested';
  stage?: string | null;
  device_used?: string | null;
  cancel_requested: boolean;
  worker_active: boolean;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  error?: string | null;
  result?: PredictionRunResultPayload | null;
}

export interface PredictionRunResponse {
  execution_path: 'fast_inference' | 'async_training';
  symbol: string;
  timeframe: string;
  horizon: number;
  mode: PredictionExecutionMode;
  device_used: string;
  device_notice?: string | null;
  weights_trained_as_of?: string | null;
  primary_prediction?: PredictionResult;
  model_predictions?: PredictionResult[];
  consensus?: PredictionConsensus;
  baseline_check?: BaselineCheckSummary;
  task?: PredictionTaskInfo;
}

export type HealthState = 'checking' | 'live' | 'offline';

export type SystemLogLevel = 'DEBUG' | 'INFO' | 'WARNING' | 'ERROR';
export type SystemLogModule = 'acquisition' | 'storage' | 'api' | 'system';

export interface SystemLogEntry {
  id: number;
  ts: string;
  level: SystemLogLevel;
  module: SystemLogModule;
  logger: string;
  message: string;
}

export interface SystemLogsResponse {
  items: SystemLogEntry[];
  total: number;
  latest_id: number;
  error_count: number;
  counts: Record<string, number>;
}

export interface DesktopContextPayload {
  is_desktop: boolean;
  api_token: string;
  is_maximized: boolean;
  window_size?: {
    width: number;
    height: number;
    physical_width?: number;
    physical_height?: number;
  };
  logs_dir?: string;
}

declare global {
  interface Window {
    pywebview?: {
      api?: {
        get_desktop_context?: () => Promise<DesktopContextPayload>;
        close_window?: () => Promise<{ ok?: boolean }>;
        minimize_window?: () => Promise<{ ok?: boolean }>;
        toggle_maximize?: () => Promise<{ is_maximized?: boolean; width?: number; height?: number }>;
        open_logs_dir?: () => Promise<{ ok?: boolean; path?: string }> | void;
      };
    };
  }
}
