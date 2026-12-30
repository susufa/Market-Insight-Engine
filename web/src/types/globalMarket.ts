// Domain types split from web/src/types.ts (v0.11.5)
import type { ListingRegion, Market, Security } from './market';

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
  note?: string;
  synced_at: string;
}

