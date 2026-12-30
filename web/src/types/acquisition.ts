// Domain types split from web/src/types.ts (v0.11.5)
import type { BarItem, ListingRegion, Security } from './market';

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
  daily_size_mb?: number;
  intraday_files?: number;
  intraday_size_mb?: number;
  raw_files?: number;
  raw_size_mb?: number;
  models_files?: number;
  models_size_mb?: number;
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

