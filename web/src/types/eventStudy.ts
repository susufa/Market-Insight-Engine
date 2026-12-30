// Domain types split from web/src/types.ts (v0.11.5)
import type { NewsArticleItem } from './news';

// v0.9.8 News Semantic Hybrid Search & Event Study Analytics
export type NewsSearchMode = 'exact' | 'hybrid' | 'semantic';
export type NewsMatchType = 'exact' | 'semantic' | 'hybrid';

export interface NewsHybridSearchItem extends NewsArticleItem {
  match_type: NewsMatchType;
  relevance_score: number;
  fts_rank?: number | null;
  semantic_score?: number | null;
  highlight_snippet: string;
}

export interface NewsHybridSearchResponse {
  total: number;
  limit: number;
  offset: number;
  mode: NewsSearchMode;
  backend: string;
  indexed_count: number;
  last_indexed_at?: string | null;
  latency_ms: number;
  items: NewsHybridSearchItem[];
}

export interface NewsSemanticRebuildResponse {
  status: string;
  backend: string;
  indexed_count: number;
  dimensions?: number;
  vocab_size?: number;
  dirty?: boolean;
  last_indexed_at?: string | null;
}

export type EventStudyWindowKey = 't_minus_1' | 't_0' | 't_plus_1' | 't_plus_3' | 't_plus_5';
export type EventStudySigLevel = 'p<0.01' | 'p<0.05' | 'p<0.10' | 'ns';
export type EventStudyMatrixMode = 'sector_mcap' | 'event_sentiment';

export interface EventWindowStats {
  window: EventStudyWindowKey;
  sample_count: number;
  mean_car_pct: number;
  median_car_pct: number;
  mean_raw_return_pct: number;
  win_rate_pct: number;
  t_stat: number;
  sig_level: EventStudySigLevel;
}

export interface EventStudyGroupStats {
  dimension: string;
  group_key: string;
  sample_count: number;
  windows: EventWindowStats[];
}

export interface EventStudyHeatmapCell {
  row_key: string;
  col_key: string;
  sample_count: number;
  mean_car_pct: number;
  win_rate_pct: number;
  t_stat: number;
  sig_level: EventStudySigLevel;
}

export interface EventStudyBarPoint {
  trade_date: string;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  rel_day: number;
  is_t0: boolean;
}

export interface EventStudySampleItem {
  news_id: string;
  title: string;
  published_at: string;
  t0_date: string;
  symbol: string;
  security_name: string;
  sector: string;
  mcap_bucket: string;
  event_type: string;
  sentiment: string;
  benchmark: string;
  car_by_window: Record<string, number | null>;
  raw_by_window: Record<string, number | null>;
  ohlcv_window: EventStudyBarPoint[];
}

export interface EventStudyResponse {
  benchmark: string;
  matrix_mode: EventStudyMatrixMode;
  matrix_window: EventStudyWindowKey;
  total_candidate_events: number;
  valid_sample_count: number;
  excluded_suspended_count: number;
  insufficient_bars_count: number;
  overview_windows: EventWindowStats[];
  by_event_type: EventStudyGroupStats[];
  by_sentiment: EventStudyGroupStats[];
  by_sector: EventStudyGroupStats[];
  by_mcap_bucket: EventStudyGroupStats[];
  heatmap_rows: string[];
  heatmap_cols: string[];
  heatmap_cells: EventStudyHeatmapCell[];
}

export interface EventStudySamplesResponse {
  total: number;
  window: EventStudyWindowKey;
  samples: EventStudySampleItem[];
}

