// Domain types split from web/src/types.ts (v0.11.5)

export type ValuationBand = 'undervalued' | 'fair' | 'elevated';
export type PercentileStatusReason =
  | 'ok'
  | 'negative_earnings'
  | 'negative_book_value'
  | 'missing_metric'
  | 'insufficient_history';

export interface ValuationPercentileItem {
  metric: 'pe_ttm' | 'pb';
  window_days: number;
  current_value: number | null;
  percentile: number | null;
  min_value: number | null;
  median_value: number | null;
  max_value: number | null;
  band: ValuationBand | null;
  status_reason: PercentileStatusReason;
  sample_count: number;
}

export interface FundamentalsSnapshotPayload {
  symbol: string;
  as_of_date: string;
  pe_ttm: number | null;
  pb: number | null;
  ps_ttm: number | null;
  dividend_yield: number | null;
  roe: number | null;
  revenue_yoy: number | null;
  net_income_yoy: number | null;
  market_cap: number | null;
  float_market_cap: number | null;
  eps_ttm: number | null;
  bvps: number | null;
  currency: string;
  source: string;
  updated_at?: string | null;
}

export interface FundamentalsResponse {
  symbol: string;
  has_snapshot: boolean;
  currency: string;
  snapshot: FundamentalsSnapshotPayload | null;
  percentiles: Record<string, ValuationPercentileItem>;
  constituents_effective_date: string | null;
  constituents_count: number;
}

export interface IndexConstituentItem {
  index_symbol?: string | null;
  constituent_symbol: string;
  constituent_name: string;
  weight_pct: number | null;
  effective_date?: string | null;
  change_type: 'added' | 'removed' | 'held';
  source: string;
}

export interface ConstituentsResponse {
  symbol: string;
  effective_date: string | null;
  total: number;
  items: IndexConstituentItem[];
}

export interface MacroCalendarEventItem {
  event_key: string;
  category: string;
  title: string;
  country_or_market: string;
  symbol: string | null;
  event_date: string;
  event_time_utc: string;
  timezone: string;
  local_date: string;
  local_time: string;
  local_datetime: string;
  importance: string;
  actual: string | null;
  forecast: string | null;
  previous: string | null;
  source: string;
  notes: string;
}

export interface MacroCalendarResponse {
  timezone: string;
  total: number;
  items: MacroCalendarEventItem[];
}

