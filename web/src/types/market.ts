// Domain types split from web/src/types.ts (v0.11.5)

export type Market = 'CN_A' | 'CN_HK' | 'US' | 'TW' | 'JP' | 'KR' | 'INDEX';
export type ListingRegion = 'CN' | 'HK' | 'TW' | 'JP' | 'KR' | 'US';
export type Timeframe = '1m' | '5m' | '15m' | '30m' | '60m' | '1d' | '1w' | '1M' | '1Q' | '1Y';
export type AdjustType = 'none' | 'qfq' | 'hfq';
export type ColorScheme = 'CN' | 'INTL' | 'CVD';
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
  fetch_error?: boolean;
  data_quality_status?: string;
  data_origin?: string;
  source_interface?: string;
  data_fingerprint?: string;
  updated_at?: string;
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
  fetch_error?: boolean;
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

