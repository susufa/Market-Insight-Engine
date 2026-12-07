export type Market = 'CN_A' | 'CN_HK' | 'US' | 'TW' | 'JP' | 'KR' | 'INDEX';
export type ListingRegion = 'CN' | 'HK' | 'TW' | 'JP' | 'KR' | 'US';
export type Timeframe = '1m' | '5m' | '15m' | '30m' | '60m' | '1d' | '1w' | '1M' | '1Q' | '1Y';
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
  region?: ListingRegion;
  exchange?: string;
  asset_type: string;
  listing_status: string;
  listed_date?: string | null;
  currency: string;
}

export interface MarketProfileSummary {
  region: ListingRegion;
  name_zh_cn: string;
  name_zh_tw: string;
  name_en: string;
  currency: string;
  currency_symbol: string;
  timezone: string;
  default_color_scheme: ColorScheme;
  exchanges: string[];
  suffixes: string[];
  trading_sessions: string;
  price_limit_rule: string;
  live_supported: boolean;
}

export interface MarketProfilesResponse {
  total: number;
  profiles: MarketProfileSummary[];
}

export interface BarItem {
  ts: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  amount: number;
  vwap?: number | null;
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
  region?: ListingRegion;
  exchange?: string;
  currency?: string;
  exchange_tz?: string;
  last_trade_date?: string | null;
  has_intraday_data?: boolean;
  intraday_retention_days?: number;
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
  region?: ListingRegion;
  exchange?: string;
  currency?: string;
  exchange_tz?: string;
  last_trade_date?: string | null;
  has_intraday_data?: boolean;
  intraday_retention_days?: number;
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
export type AcquisitionPoolName =
  | 'hs300'
  | 'zz500'
  | 'cyb50'
  | 'hk_core'
  | 'us_tech'
  | 'tw_core'
  | 'jp_core'
  | 'kr_core'
  | 'global_indices'
  | 'watchlist';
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
  resolved_symbols?: string[];
}

export interface AcquisitionPoolsResponse {
  pools: Record<string, string[]>;
  counts: Record<string, number>;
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
  region_counts?: Record<string, number>;
}

export interface RegionCountsResponse {
  total: number;
  region_counts: Record<string, number>;
}

export interface IntradayFetchResponse {
  symbol: string;
  timeframe: string;
  count: number;
  bars: BarItem[];
  source_id: string;
  source_interface: string;
  region: ListingRegion;
  exchange: string;
  currency: string;
  exchange_tz: string;
  has_intraday_data: boolean;
  intraday_retention_days: number;
  retention_days: number;
}

export interface IntradayStorageSummary {
  file_count: number;
  symbol_count: number;
  symbols: string[];
  size_mb: number;
  retention_days: number;
  retention_1m_days: number;
  max_symbols: number;
  max_total_mb: number;
  on_demand_only: boolean;
}

export interface IntradayPruneResponse {
  status: string;
  deleted_files: number;
  trimmed_files: number;
  reclaimed_bytes: number;
  cutoff_day: string;
  remaining_files: number;
  symbol_count: number;
  size_mb: number;
}

export interface StorageStatsResponse {
  io_profile: string;
  effective_io_profile: string;
  hot_files: number;
  hot_size_mb: number;
  cold_files: number;
  cold_size_mb: number;
  legacy_files: number;
  legacy_size_mb: number;
  sqlite_size_mb: number;
  total_parquet_files: number;
  total_size_mb: number;
  total_size_gb: number;
  disk_quota_gb: number;
  quota_usage_pct: number;
  quota_exceeded: boolean;
  hot_retention_days: number;
  cold_bucket_count: number;
  compression: string;
  queue_depth: number;
  write_queue_running: boolean;
  last_compacted_at?: string | null;
  intraday?: IntradayStorageSummary;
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

export interface IndexQuote {
  symbol: string;
  label: string;
  price: number | null;
  pct: number | null;
  asOf?: string | null;
  currency?: string;
  lastTradeDate?: string | null;
  qualityStatus?: string;
}

export interface GlobalIndexSummaryItem {
  symbol: string;
  has_data: boolean;
  last_price?: number | null;
  prev_close?: number | null;
  change?: number | null;
  pct_change?: number | null;
  last_trade_date?: string | null;
  ts?: string | null;
  region: ListingRegion;
  exchange: string;
  currency: string;
  exchange_tz: string;
  price_format: string;
  data_quality_status: string;
}

export interface GlobalIndicesSummaryResponse {
  total: number;
  items: GlobalIndexSummaryItem[];
}

export interface TopbarIndexCandidate {
  symbol: string;
  name_zh_cn: string;
  name_zh_tw: string;
  name_en: string;
  region: ListingRegion;
}

export interface TopbarIndicesConfigResponse {
  symbols: string[];
  default_symbols: string[];
  candidates: TopbarIndexCandidate[];
}

export interface FxRatesResponse {
  base: 'USD';
  rates_per_usd: Record<string, number>;
  rates_to_cny: Record<string, number>;
  as_of: string;
  source: string;
  is_fallback: boolean;
}

export interface OnlineSecurityCandidate {
  symbol: string;
  name: string;
  en_name?: string;
  region: ListingRegion;
  exchange: string;
  currency: string;
  market: Market;
  asset_type: string;
  quote_type?: string;
  in_local_catalog: boolean;
}

export interface OnlineSecurityResolveResponse {
  query: string;
  total: number;
  items: OnlineSecurityCandidate[];
  source: string;
}

export interface SecurityRegisterResponse {
  created: boolean;
  already_existed: boolean;
  security: Security;
}

export interface RegionCatalogSyncResponse {
  region: ListingRegion;
  synced_count: number;
  total_in_region: number;
  source: string;
  synced_at: string;
}

export type ThemeMode = 'dark' | 'light';

export interface BackendErrorPayload {
  code: string;
  error_code?: string;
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
  baostock?: { enabled: boolean };
  yahoo?: { enabled: boolean; proxy_url?: string | null };
  tushare: SecretProviderPublicView;
  custom: CustomProviderPublicView;
  network: ProviderNetworkConfig;
  updated_at?: string | null;
}

export interface ProviderConfigUpdatePayload {
  akshare?: { enabled?: boolean };
  baostock?: { enabled?: boolean };
  yahoo?: { enabled?: boolean; proxy_url?: string | null };
  tushare?: { enabled?: boolean; token?: string | null };
  custom?: { enabled?: boolean; base_url?: string | null; token?: string | null };
  network?: {
    http_proxy?: string | null;
    https_proxy?: string | null;
    ca_bundle_path?: string | null;
  };
}

export interface ProviderTestRequest {
  provider_id: 'akshare' | 'baostock' | 'yahoo' | 'tushare' | 'custom';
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
  model_id?: string | null;
  model_family?: string | null;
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

export type MlModelFamily =
  | 'lightgbm'
  | 'xgboost'
  | 'hist_gbm'
  | 'catboost'
  | 'ridge'
  | 'elasticnet_vol'
  | 'ets_arima'
  | 'ensemble_quant_model'
  | 'lgbm'
  | `custom:${string}`;
export type MlTrainingTaskStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled';

export interface CustomPluginRecord {
  plugin_id: string;
  display_name: string;
  version: string;
  author: string;
  plugin_type: 'python_sdk' | 'onnx_runtime';
  audit_status: 'verified' | 'rejected' | 'runtime_unavailable';
  rejection_reason?: string | null;
  line_number?: number | null;
  supported_horizons: number[];
  description: string;
  onnx_runtime_available: boolean;
  file_path: string;
  sha256?: string | null;
}

export interface CustomPluginScanResponse {
  custom_dir: string;
  template_file: string;
  onnx_runtime_available: boolean;
  total_count: number;
  verified_count: number;
  rejected_count: number;
  plugins: CustomPluginRecord[];
}

export interface BuiltinModelSpec {
  family: MlModelFamily | string;
  category: string;
  native_available: boolean;
  fallback_family?: string | null;
  serialization: string;
  statistical_baseline: boolean;
}

export interface MlStatusResponse {
  status: string;
  version: string;
  models_dir: string;
  registered_models: number;
  feature_schema_version: string;
  feature_count: number;
  max_concurrent_training: number;
  active_tasks: number;
  builtin_models?: BuiltinModelSpec[];
  note?: string;
}

export interface ArenaLeaderboardRow {
  rank: number;
  model_id: string;
  model_family: string;
  effective_family: string;
  model_name: string;
  fallback_used?: boolean;
  fallback_reason?: string | null;
  sha256: string;
  statistical_baseline?: boolean;
  mae: number;
  rmse: number;
  ic: number;
  dir_acc: number;
  three_class_accuracy?: number;
  macro_f1: number;
  picp_80: number;
  picp_95: number;
  interval_score: number;
  interval_score_80: number;
  interval_score_95?: number;
  composite_score: number;
  beats_stat_baseline?: boolean;
  mae_improvement_pct: number;
  interval_score_improvement_pct?: number;
  vol_reduction_pct?: number;
  naive_fallback?: boolean;
  member_weights?: EnsembleMemberWeight[];
  duration_ms?: number;
}

export interface ArenaRunRecord {
  arena_id: string;
  symbol: string;
  horizon: number;
  window_start: string;
  window_end: string;
  fold_count: number;
  gap_size: number;
  oos_sample_count: number;
  oos_dates_hash: string;
  identical_oos_verified: boolean;
  benchmark_symbol?: string | null;
  champion_model_id: string;
  champion_family: string;
  leaderboard: ArenaLeaderboardRow[];
  duration_ms: number;
  created_at: string;
}

export interface MlTrainRequest {
  symbol: string;
  horizons: number[];
  model_family: MlModelFamily;
  set_as_default?: boolean;
}

export interface MlTrainingTaskRecord {
  task_id: string;
  task_type: string;
  symbol: string;
  horizons: number[];
  model_family: MlModelFamily | string;
  status: MlTrainingTaskStatus;
  stage: string;
  progress_pct: number;
  stage_timings: Record<string, number>;
  set_as_default: boolean;
  results?: Array<Record<string, unknown>> | null;
  error?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  updated_at: string;
}

export interface MlModelRecord {
  model_id: string;
  symbol?: string | null;
  model_name: string;
  model_version: string;
  horizon: number;
  timeframe: string;
  artifact_path: string;
  model_family: string;
  feature_schema_version: string;
  sha256: string;
  file_size_bytes: number;
  is_default: boolean;
  metrics_json?: Record<string, unknown> | string | null;
  status: string;
  created_at: string;
  updated_at: string;
}

// Authoritative news API types (0.7.1 / 0.7.3)
export type NewsCategory = 'finance' | 'ai' | 'geopolitics';
export type NewsTopicTab = 'all' | NewsCategory | 'watchlist';
export type NewsSourceTier =
  | 'tier1_official'
  | 'tier1_wire'
  | 'tier2_financial'
  | 'tier2_industry';

export interface NewsProviderInfo {
  provider_id: string;
  display_name: string;
  enabled: boolean;
  requires_api_key: boolean;
  has_api_key: boolean;
  masked_key?: string | null;
  key_source: string;
  supported_categories: NewsCategory[];
  source_tiers: NewsSourceTier[];
  description: string;
  enabled_subfeeds: string[];
}

export interface NewsArticleItem {
  news_id: string;
  url_hash: string;
  title: string;
  summary: string;
  source_name: string;
  source_tier: NewsSourceTier | string;
  category: NewsCategory;
  published_at: string;
  related_symbols: string[];
  raw_url: string;
  provider_id: string;
  language: string;
  created_at: string;
  has_analysis?: boolean;
  importance_level?: NewsImportanceLevel | null;
  sentiment_polarity?: NewsSentimentPolarity | null;
  authenticity_score?: number | null;
}

export type NewsImportanceLevel = 'P0' | 'P1' | 'P2' | 'P3';
export type NewsSentimentPolarity = 'bullish' | 'neutral' | 'bearish';
export type NewsCredibilityGrade = 'high' | 'medium' | 'low';
export type NewsReactionRegime =
  | 'priced_in'
  | 'capital_resonance'
  | 'divergence_warning'
  | 'pending_market';

export interface PricePointSnapshot {
  trade_date: string;
  open?: number | null;
  close: number;
  pct_change?: number | null;
  volume?: number | null;
  volume_ratio?: number | null;
}

export interface SymbolPriceReactionSnapshot {
  symbol: string;
  region: string;
  data_available: boolean;
  event_trade_date: string;
  after_hours: boolean;
  t_minus_1?: PricePointSnapshot | null;
  t_0?: PricePointSnapshot | null;
  t_plus_1?: PricePointSnapshot | null;
  latest_close?: number | null;
  latest_trade_date?: string | null;
  t_plus_1_is_latest_fallback?: boolean;
  note: string;
}

export interface NewsAnalysisResult {
  analysis_id: string;
  news_id: string;
  model_provider: string;
  model_name: string;
  credibility_score: number;
  credibility_grade: NewsCredibilityGrade;
  credibility_rationale: string;
  importance_level: NewsImportanceLevel;
  event_type: string;
  sentiment: NewsSentimentPolarity;
  core_logic: string;
  risk_warnings: string[];
  affected_symbols: string[];
  affected_sectors: string[];
  reaction_regime: NewsReactionRegime;
  reaction_summary: string;
  symbol_snapshots: SymbolPriceReactionSnapshot[];
  cached: boolean;
  tokens_used: number;
  latency_ms: number;
  used_fallback?: boolean;
  failover_reason?: string | null;
  primary_model_provider?: string | null;
  primary_model_name?: string | null;
  created_at: string;
}

export interface NewsAnalysisLookupResponse {
  news_id: string;
  has_analysis: boolean;
  analysis?: NewsAnalysisResult | null;
}

export interface NewsBriefKeyEvent {
  title: string;
  importance_level: NewsImportanceLevel;
  sentiment: NewsSentimentPolarity;
  related_symbols: string[];
  takeaway: string;
}

export interface NewsBriefMover {
  symbol: string;
  reason: string;
}

export interface NewsBriefResult {
  brief_id: string;
  target_date: string;
  hours: number;
  symbols: string[];
  news_count: number;
  latest_news_id: string;
  model_provider: string;
  model_name: string;
  headline_summary: string;
  overall_sentiment: NewsSentimentPolarity;
  key_events: NewsBriefKeyEvent[];
  movers_to_watch: NewsBriefMover[];
  risk_warnings: string[];
  cached: boolean;
  tokens_used: number;
  used_fallback?: boolean;
  failover_reason?: string | null;
  primary_model_provider?: string | null;
  primary_model_name?: string | null;
  created_at: string;
}

export interface MajorNewsEventItem {
  news_id: string;
  title: string;
  source_name: string;
  published_at: string;
  trade_date: string;
  importance_level: NewsImportanceLevel;
  credibility_score: number;
  sentiment: NewsSentimentPolarity;
  reaction_regime: NewsReactionRegime;
}

export interface MajorNewsEventDay {
  trade_date: string;
  highest_importance: NewsImportanceLevel;
  dominant_sentiment: NewsSentimentPolarity;
  event_count: number;
  events: MajorNewsEventItem[];
}

export interface MajorNewsEventsResponse {
  symbol: string;
  min_importance: NewsImportanceLevel;
  days: MajorNewsEventDay[];
  total_events: number;
}

export interface NewsStatusSummary {
  total_count: number;
  by_category: Record<string, number>;
  by_provider: Record<string, number>;
  analyses_count: number;
  oldest_published_at?: string | null;
  latest_published_at?: string | null;
  enabled_providers_count: number;
  ready_providers_count: number;
  retention_days: number;
}

// Reserved 0.7.2 Cloud LLM Gateway API types (full news/LLM settings drawer planned in 0.7.3)
export type LLMProviderPreset =
  | 'deepseek'
  | 'dashscope'
  | 'openai'
  | 'gemini_compat'
  | 'zhipu'
  | 'custom';

export interface LLMGatewayConfigSummary {
  provider_type: 'cloud' | 'local';
  local_mode_supported: boolean;
  local_mode_notice: string;
  provider_preset: LLMProviderPreset;
  base_url: string;
  model_name: string;
  timeout_seconds: number;
  max_concurrency: number;
  min_interval_seconds: number;
  enabled: boolean;
  has_api_key: boolean;
  masked_key?: string | null;
  key_source: 'local_store' | 'env' | 'none';
  local_runtime?: 'ollama' | 'vllm';
  local_endpoint?: string;
  fallback_enabled?: boolean;
  fallback_provider_preset?: LLMProviderPreset;
  fallback_base_url?: string;
  fallback_model_name?: string;
  fallback_has_api_key?: boolean;
  fallback_masked_key?: string | null;
  fallback_key_source?: 'local_store' | 'env' | 'none';
  primary_failover_timeout_seconds?: number;
  updated_at?: string | null;
  presets?: LLMPresetInfo[];
}

export interface LLMPresetInfo {
  preset_id: LLMProviderPreset;
  display_name: string;
  default_base_url: string;
  default_model_name: string;
  recommended_models: string[];
  notes: string;
}

export interface NewsConfigResponse {
  providers: NewsProviderInfo[];
  retention_days: number;
  llm_gateway: LLMGatewayConfigSummary;
  has_authoritative_news_ready: boolean;
  has_keyed_news_ready: boolean;
  has_cloud_llm_ready: boolean;
  onboarding_required: boolean;
}

export interface NewsSourceTestResult {
  ok: boolean;
  provider_id: string;
  latency_ms: number;
  sample_count: number;
  message: string;
}

export interface NewsProviderSyncSummary {
  provider_id: string;
  display_name: string;
  status: 'ok' | 'skipped' | 'error';
  fetched: number;
  error?: string | null;
}

export interface NewsSyncResponse {
  fetched: number;
  inserted: number;
  deduplicated: number;
  pruned: number;
  providers: NewsProviderSyncSummary[];
  synced_at: string;
}

export interface NewsItemsResponse {
  total: number;
  limit: number;
  offset: number;
  items: NewsArticleItem[];
}

export interface LLMTestConnectionResult {
  ok: boolean;
  latency_ms: number;
  model_name: string;
  provider_preset: string;
  provider_type: 'cloud' | 'local';
  response_preview: string;
  error?: string | null;
  error_code?: string | null;
}

// Reserved local-only private portfolio ledger types (0.7.5)
export type PortfolioCurrencyCode = 'CNY' | 'USD' | 'HKD' | 'TWD' | 'JPY' | 'KRW';
export type PortfolioTradeType = 'BUY' | 'SELL' | 'DIVIDEND' | 'CASH_IN' | 'CASH_OUT';

export interface PortfolioAccount {
  account_id: string;
  name: string;
  base_currency: PortfolioCurrencyCode;
  initial_cash: string;
  available_cash: string;
  notes: string;
  created_at: string;
  updated_at: string;
}

export interface PortfolioTrade {
  trade_id: string;
  account_id: string;
  trade_type: PortfolioTradeType;
  symbol: string;
  currency: PortfolioCurrencyCode;
  price: string;
  quantity: string;
  fee: string;
  fx_rate_override?: string | null;
  trade_date: string;
  notes: string;
  created_at: string;
  updated_at: string;
}

export interface PortfolioPosition {
  account_id?: string | null;
  symbol: string;
  name: string;
  currency: PortfolioCurrencyCode;
  region: string;
  sector: string;
  quantity: string;
  avg_cost: string;
  latest_price: string;
  daily_change: string;
  today_estimated_pnl_base: string;
  market_value: string;
  market_value_base: string;
  unrealized_pnl: string;
  unrealized_pnl_base: string;
  unrealized_pnl_pct: string;
  realized_pnl: string;
  weight_pct: string;
  take_profit_price?: string | null;
  stop_loss_price?: string | null;
  price_source: string;
  updated_at: string;
}

export interface PortfolioAllocationSlice {
  key: string;
  value_base: string;
  weight_pct: string;
  count: number;
}

export interface PortfolioAccountMiniSummary {
  account_id: string;
  name: string;
  base_currency: PortfolioCurrencyCode;
  available_cash: string;
  available_cash_base: string;
  market_value_base: string;
  total_assets_base: string;
  position_ratio_pct: string;
  positions_count: number;
}

export interface PortfolioRiskConfig {
  max_single_weight_pct: string;
  max_sector_weight_pct: string;
  updated_at: string;
}

export interface PortfolioPriceAlert {
  account_id: string;
  symbol: string;
  take_profit_price?: string | null;
  stop_loss_price?: string | null;
  notes: string;
  updated_at: string;
}

export type PortfolioRiskAlertType =
  | 'single_stock_concentration'
  | 'sector_concentration'
  | 'take_profit_reached'
  | 'stop_loss_reached';

export interface PortfolioRiskAlertItem {
  alert_type: PortfolioRiskAlertType;
  severity: 'warning' | 'info' | 'opportunity';
  symbol?: string | null;
  account_id?: string | null;
  sector?: string | null;
  actual_value: string;
  threshold_value: string;
  message: string;
}

export interface PortfolioHoldingBriefCard {
  symbol: string;
  name: string;
  weight_pct: string;
  unrealized_pnl_pct: string;
  forecast_direction: 'bullish' | 'bearish' | 'neutral' | 'no_forecast_data';
  forecast_summary: string;
  news_count_24h: number;
  top_news_title?: string | null;
  news_sentiment?: string | null;
  news_importance?: string | null;
  reaction_regime?: string | null;
  takeaway: string;
  risk_flags: string[];
}

export interface PortfolioHealthBriefResponse {
  brief_id: string;
  scope: 'account' | 'consolidated';
  account_id?: string | null;
  base_currency: PortfolioCurrencyCode;
  position_ratio_pct: string;
  positions_count: number;
  headline: string;
  health_level: 'healthy' | 'caution' | 'high_risk';
  position_diagnosis: string;
  holding_cards: PortfolioHoldingBriefCard[];
  risk_highlights: string[];
  model_provider: string;
  model_name: string;
  used_fallback: boolean;
  failover_reason?: string | null;
  primary_model_provider?: string | null;
  primary_model_name?: string | null;
  cached: boolean;
  tokens_used: number;
  generated_at: string;
  compliance_disclaimer: string;
}

export interface PortfolioSummary {
  scope: 'account' | 'consolidated';
  account_id?: string | null;
  base_currency: PortfolioCurrencyCode;
  accounts_count: number;
  positions_count: number;
  trades_count: number;
  total_assets: string;
  total_market_value: string;
  available_cash: string;
  position_ratio_pct: string;
  today_estimated_pnl: string;
  today_estimated_pnl_pct: string;
  total_unrealized_pnl: string;
  total_unrealized_pnl_pct: string;
  total_realized_pnl: string;
  total_dividend_income: string;
  max_single_position?: {
    symbol: string;
    market_value_base: string;
    weight_pct: string;
  } | null;
  positions: PortfolioPosition[];
  market_allocation: PortfolioAllocationSlice[];
  currency_allocation: PortfolioAllocationSlice[];
  sector_allocation: PortfolioAllocationSlice[];
  accounts: PortfolioAccountMiniSummary[];
  risk_config: PortfolioRiskConfig;
  price_alerts: PortfolioPriceAlert[];
  risk_alerts: PortfolioRiskAlertItem[];
  fx_as_of: string;
  fx_source: string;
  fx_rates_per_usd: Record<string, string>;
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
