// Domain types split from web/src/types.ts (v0.11.5)

export interface WatchlistItem {
  symbol: string;
  name: string;
  market: string;
  note: string;
  group_name?: string;
  sort_order: number;
  created_at: string;
  updated_at: string;
  region?: string | null;
  currency?: string | null;
  last_price?: number | null;
  pct_change?: number | null;
  last_trade_date?: string | null;
  has_data?: boolean;
}

export interface WatchlistResponse {
  total: number;
  items: WatchlistItem[];
  groups?: string[];
}

