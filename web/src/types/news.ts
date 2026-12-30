// Domain types split from web/src/types.ts (v0.11.5)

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
