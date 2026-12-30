// Domain types split from web/src/types.ts (v0.11.5)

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
  url_template?: string | null;
  response_format?: 'json' | 'csv' | string;
  data_path?: string;
  field_map?: Record<string, string>;
  custom_header_keys?: string[];
  custom_headers_masked?: Record<string, string>;
}

export interface AcquisitionGovernanceConfig {
  provider_priority?: string[];
  history_provider_priority?: string[];
  market_routing?: Record<string, string[]>;
  fetch_concurrency?: number;
  provider_qps?: number;
  min_request_interval_seconds?: number;
  max_retries?: number;
  request_timeout_seconds?: number;
  batch_write_limit?: number;
  max_backfill_years?: number;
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
  governance?: AcquisitionGovernanceConfig;
  updated_at?: string | null;
}

export interface ProviderConfigUpdatePayload {
  akshare?: { enabled?: boolean };
  baostock?: { enabled?: boolean };
  yahoo?: { enabled?: boolean; proxy_url?: string | null };
  tushare?: { enabled?: boolean; token?: string | null };
  custom?: {
    enabled?: boolean;
    base_url?: string | null;
    token?: string | null;
    url_template?: string | null;
    response_format?: 'json' | 'csv';
    data_path?: string;
    field_map?: Record<string, string>;
    custom_headers?: Record<string, string>;
  };
  network?: {
    http_proxy?: string | null;
    https_proxy?: string | null;
    ca_bundle_path?: string | null;
  };
  governance?: {
    market_routing?: Record<string, string[]>;
  };
}

export type ProviderCircuitState = 'closed' | 'open' | 'half_open';

export interface ProviderHealthItem {
  provider_id: string;
  configured: boolean;
  enabled: boolean;
  circuit_state: ProviderCircuitState;
  cooldown_remaining_seconds: number;
  success_count: number;
  failure_count: number;
  consecutive_failures: number;
  success_rate_pct: number;
  avg_latency_ms: number;
  last_error: string;
  last_success_at?: string | null;
  last_failure_at?: string | null;
}

export interface ProviderHealthResponse {
  providers: ProviderHealthItem[];
  market_routing: Record<string, string[]>;
}

export interface ProviderRoutingResponse {
  market_routing: Record<string, string[]>;
  updated_at?: string | null;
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

export type SettingsTabId =
  | 'appearance'
  | 'providers'
  | 'news_llm'
  | 'storage_risk'
  | 'schedules'
  | 'quality'
  | 'security'
  | 'system';

export interface MaintenanceScheduleItem {
  job_id: string;
  enabled: boolean;
  interval_seconds: number;
  cron_expr?: string | null;
  last_run_at?: string | null;
  next_run_at?: string | null;
  last_status: string;
  last_summary: Record<string, unknown>;
  updated_at: string;
}

export interface MaintenanceScheduleListResponse {
  items: MaintenanceScheduleItem[];
}

export interface RunScheduleResponse {
  status: string;
  schedule: MaintenanceScheduleItem;
  result: Record<string, unknown>;
}

export interface QualityViolationItem {
  rule: string;
  severity: string;
  description: string;
  affected_rows: number;
}

export interface QualityReportItem {
  report_id: string;
  symbol: string;
  timeframe: string;
  status: string;
  total_bars_checked: number;
  violation_count: number;
  violations: QualityViolationItem[];
  checked_at: string;
  source_id: string;
  quarantine_id?: string | null;
}

export interface QualityReportListResponse {
  items: QualityReportItem[];
  total: number;
}

export interface QualitySummaryResponse {
  total_reports: number;
  pass_count: number;
  warning_count: number;
  reject_count: number;
  active_quarantine_count: number;
  quarantine_counts: Record<string, number>;
  latest_checked_at?: string | null;
}

export interface QuarantineRecordItem {
  quarantine_id: string;
  report_id?: string | null;
  symbol: string;
  market: string;
  timeframe: string;
  provider_id: string;
  status: string;
  row_count: number;
  reason_summary: string;
  violations: QualityViolationItem[];
  parquet_path?: string | null;
  report_path?: string | null;
  created_at: string;
  resolved_at?: string | null;
  resolution_note?: string | null;
}

export interface QuarantineListResponse {
  items: QuarantineRecordItem[];
  total: number;
}

export interface QuarantineActionResponse {
  status: string;
  record: QuarantineRecordItem;
  task_id?: string | null;
  released_rows: number;
}

export interface SystemInfoResponse {
  version: string;
  step: string;
  env: string;
  python_version: string;
  platform: string;
  data_root: string;
  gpu_enabled: boolean;
  max_worker_threads: number;
  custom_theme_active: boolean;
  custom_theme_path: string;
  effective_io_profile: string;
  em_cooldown_seconds: number;
  proxy_configured: boolean;
}

export interface StorageCompactResponse {
  status: string;
  compacted_hot_files: number;
  migrated_legacy_files: number;
  cold_buckets_written: number;
  rows_compacted: number;
  remaining_hot_files: number;
  before_files: number;
  after_files: number;
  duration_ms: number;
  compacted_at: string;
}

export interface CacheClearResponse {
  status: string;
  bars_cache_cleared: number;
  analytics_cache_cleared: number;
  sqlite_read_cache_cleared: number;
  cleared_entries: number;
  cleared_at: string;
}

export interface SystemOverview {
  cached_securities_count: number;
  covered_symbols_count: number;
  latest_bar_date?: string | null;
  watchlist_count: number;
  providers: Record<string, { enabled?: boolean; configured?: boolean }>;
}

