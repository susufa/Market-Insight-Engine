// Domain types split from web/src/types.ts (v0.11.5)

export type PortfolioCurrencyCode = 'CNY' | 'USD' | 'HKD' | 'TWD' | 'JPY' | 'KRW';
export type PortfolioTradeType = 'BUY' | 'SELL' | 'DIVIDEND' | 'CASH_IN' | 'CASH_OUT';
export type PortfolioCostMethod = 'weighted_avg' | 'fifo';

export interface PortfolioAccount {
  account_id: string;
  name: string;
  base_currency: PortfolioCurrencyCode;
  initial_cash: string;
  available_cash: string;
  cost_method?: PortfolioCostMethod;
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
  cost_method?: PortfolioCostMethod;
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

