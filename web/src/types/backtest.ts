// Domain types split from web/src/types.ts (v0.11.5)
import type { PortfolioCostMethod, PortfolioCurrencyCode } from './portfolio';

// v0.9.7 Portfolio Historical NAV, Rebalance/DCA, Vectorized Backtest & Report Export
export interface PortfolioNavPoint {
  trade_date: string;
  total_equity: number;
  cash_balance: number;
  market_value: number;
  net_cash_flow: number;
  twr_nav: number;
  twr_return_pct: number;
  drawdown_pct: number;
  benchmark_nav?: number | null;
  benchmark_return_pct?: number | null;
}

export interface PortfolioAttributionSlice {
  label: string;
  market_value_base: string;
  weight_pct: number;
  unrealized_pnl_base: string;
}

export interface PortfolioNavResponse {
  account_id: string;
  account_name: string;
  base_currency: PortfolioCurrencyCode;
  cost_method: PortfolioCostMethod;
  benchmark: string;
  start_date: string;
  end_date: string;
  write_epoch: number;
  cache_hit: boolean;
  twr_total_return_pct: number;
  mwr_annualized_pct?: number | null;
  max_drawdown_pct: number;
  max_drawdown_peak_date: string;
  max_drawdown_trough_date: string;
  benchmark_total_return_pct?: number | null;
  excess_return_pct?: number | null;
  current_equity_base: string;
  net_invested_base: string;
  realized_pnl_base: string;
  unrealized_pnl_base: string;
  series: PortfolioNavPoint[];
  currency_exposure: PortfolioAttributionSlice[];
  sector_exposure: PortfolioAttributionSlice[];
  fx_as_of: string;
  fx_source: string;
}

export interface RebalanceTargetInput {
  symbol: string;
  target_weight_pct: number;
}

export interface PortfolioRebalanceRequest {
  targets: RebalanceTargetInput[];
  cash_delta?: string | number;
  fee_rate_bps?: number;
  min_fee?: number;
  enforce_lot_size?: boolean;
  dca_periods?: number;
}

export interface RebalanceOrderSuggestion {
  symbol: string;
  currency: PortfolioCurrencyCode;
  latest_price: string;
  current_qty: string;
  current_weight_pct: number;
  target_weight_pct: number;
  post_trade_weight_pct: number;
  action: 'BUY' | 'SELL' | 'HOLD';
  raw_delta_qty: string;
  suggested_qty: string;
  lot_size: number;
  estimated_amount_local: string;
  estimated_amount_base: string;
  estimated_fee_base: string;
  dca_qty_per_period: string;
}

export interface PortfolioRebalanceResponse {
  account_id: string;
  base_currency: PortfolioCurrencyCode;
  current_equity_base: string;
  cash_delta_base: string;
  projected_equity_base: string;
  projected_cash_base: string;
  target_weight_sum_pct: number;
  total_estimated_fee_base: string;
  dca_periods: number;
  orders: RebalanceOrderSuggestion[];
  warnings: string[];
}

export type BacktestTemplateId =
  | 'dual_ma'
  | 'bollinger_breakout'
  | 'rsi_mean_reversion'
  | 'ai_signal';

export type BacktestRebalanceFreq = 'daily' | 'weekly' | 'monthly';

export interface BacktestAllocationInput {
  symbol: string;
  weight: number;
}

export interface BacktestRunRequest {
  allocations: BacktestAllocationInput[];
  template: BacktestTemplateId;
  params?: Record<string, number | string>;
  rebalance_freq?: BacktestRebalanceFreq;
  benchmark?: string;
  start_date?: string;
  end_date?: string;
  initial_capital?: number;
  commission_bps?: number;
  stamp_duty_bps?: number;
  slippage_bps?: number;
  a_share_constraints?: boolean;
  enforce_lot_size?: boolean;
  years?: number;
}

export interface BacktestTemplateParamSpec {
  name: string;
  label_key: string;
  type: 'int' | 'float' | 'string';
  default: number | string;
  min_value?: number | null;
  max_value?: number | null;
}

export interface BacktestTemplateSpec {
  template_id: BacktestTemplateId;
  name_key: string;
  description_key: string;
  params: BacktestTemplateParamSpec[];
}

export interface BacktestEquityPoint {
  trade_date: string;
  portfolio_nav: number;
  portfolio_equity: number;
  drawdown_pct: number;
  benchmark_nav?: number | null;
  cash_weight_pct: number;
}

export interface BacktestTradeRecord {
  trade_date: string;
  symbol: string;
  side: 'BUY' | 'SELL' | 'DEFER';
  quantity: number;
  price: number;
  gross_amount: number;
  fee: number;
  slippage_cost: number;
  status: 'FILLED' | 'BLOCKED_LIMIT_UP' | 'BLOCKED_LIMIT_DOWN' | 'DEFERRED_SUSPENDED';
  reason: string;
}

export interface BacktestMetricsSummary {
  total_return_pct: number;
  cagr_pct: number;
  annualized_volatility_pct: number;
  sharpe_ratio: number;
  sortino_ratio: number;
  sortino_computable?: boolean;
  sortino_note?: string;
  max_drawdown_pct: number;
  max_drawdown_peak_date: string;
  max_drawdown_trough_date: string;
  calmar_ratio: number;
  win_rate_pct: number;
  profit_factor: number;
  turnover_pct: number;
  total_fees: number;
  trade_count: number;
  blocked_trade_count: number;
  open_positions_count?: number;
  benchmark_return_pct?: number | null;
  excess_return_pct?: number | null;
  buy_and_hold_return_pct?: number | null;
}

export interface BacktestRunResponse {
  run_id?: string;
  engine_version?: string;
  template: BacktestTemplateId;
  rebalance_freq: BacktestRebalanceFreq;
  benchmark: string;
  currency?: string;
  target_mode?: string;
  evaluation_mode?: string;
  adj_type: string;
  write_epoch: number;
  data_snapshot_sha256: string;
  basket?: BacktestAllocationInput[];
  params_used?: Record<string, unknown>;
  weights_used?: Record<string, number>;
  model_provenance: Array<Record<string, unknown>>;
  assumptions?: string[];
  start_date: string;
  end_date: string;
  initial_capital: number;
  final_equity: number;
  a_share_constraints: boolean;
  metrics: BacktestMetricsSummary;
  equity_curve: BacktestEquityPoint[];
  trades: BacktestTradeRecord[];
}

export type ResearchReportFormat = 'markdown' | 'html' | 'pdf' | 'csv';

export interface ResearchReportExportRequest {
  report_type: 'backtest' | 'portfolio';
  format: ResearchReportFormat;
  title: string;
  symbol: string;
  basket?: string[];
  run_id?: string;
  engine_version?: string;
  adj_type?: string;
  write_epoch?: number;
  data_snapshot_sha256?: string;
  model_id?: string;
  model_sha256?: string;
  model_provenance?: Array<Record<string, unknown>>;
  params_used?: Record<string, unknown>;
  language?: string;
  notes?: string;
  metrics: Record<string, unknown>;
  series: Array<Record<string, unknown>>;
  trades: Array<Record<string, unknown>>;
}

