// Domain types split from web/src/types.ts (v0.11.5)
import type { EnsembleMemberWeight } from './analytics';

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
export type MlTrainingTaskStatus = 'queued' | 'running' | 'cancelling' | 'completed' | 'failed' | 'cancelled' | 'interrupted';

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
  trust_status?: 'trusted' | 'untrusted' | 'tampered' | 'disabled';
  trusted_at?: string | null;
  sandbox_mode?: string;
  sandbox_timeout_seconds?: number;
}

export interface PluginTrustActionResponse {
  ok: boolean;
  plugin_id: string;
  sha256: string;
  trust_status: 'trusted' | 'untrusted' | 'tampered' | 'disabled';
  trusted_at?: string | null;
}

export interface PluginSelfTestResponse {
  ok: boolean;
  plugin_id: string;
  trust_status: 'trusted' | 'untrusted' | 'tampered' | 'disabled';
  timed_out: boolean;
  killed_pid?: number | null;
  elapsed_ms: number;
  error?: string | null;
  error_code?: string | null;
  output?: unknown;
}

export interface SecurityStatusResponse {
  vault: {
    backend: string;
    entry_count: number;
    migrated: boolean;
    vault_file: string;
    updated_at?: string | null;
  };
  read_only_mode: boolean;
  env_read_only_mode: boolean;
  pin_enabled: boolean;
}

export interface AuditLogItem {
  id: number;
  timestamp: string;
  action: string;
  target: string;
  actor_ip: string;
  client_info: string;
  status: string;
  detail: Record<string, unknown>;
}

export interface AuditLogsResponse {
  items: AuditLogItem[];
  total: number;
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
  model_families?: MlModelFamily[];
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
  current_family?: string | null;
  current_horizon?: number | null;
  current_fold?: number;
  total_folds?: number;
  elapsed_ms?: number;
  stage_timings: Record<string, number>;
  set_as_default: boolean;
  results?: Array<Record<string, unknown>> | null;
  error?: string | null;
  created_at: string;
  started_at?: string | null;
  finished_at?: string | null;
  batch_id?: string | null;
  batch_index?: number;
  batch_total?: number;
  updated_at: string;
}

export interface MlModelRecord {
  model_id: string;
  symbol?: string | null;
  model_name: string;
  model_version: string;
  horizon: number;
  timeframe: string;
  adj_type?: string;
  data_snapshot_epoch?: number | null;
  write_epoch?: number | null;
  artifact_path: string;
  model_family: string;
  feature_schema_version: string;
  sha256: string;
  file_size_bytes: number;
  is_default: boolean;
  metrics_json?: Record<string, unknown> | string | null;
  oos_metrics?: Record<string, unknown>;
  status: string;
  integrity_ok?: boolean;
  created_at: string;
  updated_at: string;
}

export interface MlPruneModelsResponse {
  pruned_count: number;
  kept_count: number;
  freed_bytes: number;
  pruned_model_ids: string[];
}

// Authoritative news API types (0.7.1 / 0.7.3)
