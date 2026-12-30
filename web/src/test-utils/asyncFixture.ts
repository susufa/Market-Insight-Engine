import type {
  PortfolioAccount,
  PortfolioPosition,
  PortfolioSummary,
  PortfolioTrade,
} from '../types';

export interface Deferred<T> {
  readonly promise: Promise<T>;
  resolve: (value: T | PromiseLike<T>) => void;
  reject: (reason?: unknown) => void;
}

export function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T | PromiseLike<T>) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

export function createEventRecorder<T = string>() {
  const events: T[] = [];
  return {
    record(event: T) {
      events.push(event);
    },
    snapshot(): readonly T[] {
      return [...events];
    },
    clear() {
      events.length = 0;
    },
  };
}

export interface TwoAccountFixture {
  accountA: PortfolioAccount;
  accountB: PortfolioAccount;
  emptyAccount: PortfolioAccount;
  deletedAccountId: string;
  positionA: PortfolioPosition;
  positionB: PortfolioPosition;
  sharedPositionInA: PortfolioPosition;
  sharedPositionInB: PortfolioPosition;
  summaryA: PortfolioSummary;
  summaryB: PortfolioSummary;
  tradesA: PortfolioTrade[];
  tradesB: PortfolioTrade[];
}

export function createTwoAccountFixture(): TwoAccountFixture {
  const accountA: PortfolioAccount = {
    account_id: 'acc-a',
    name: 'A股账户',
    base_currency: 'CNY',
    initial_cash: '100000.00',
    available_cash: '100000.00',
    cost_method: 'weighted_avg',
    notes: '',
    created_at: '2026-01-01T00:00:00Z',
    updated_at: '2026-01-01T00:00:00Z',
  };
  const accountB: PortfolioAccount = {
    account_id: 'acc-b',
    name: 'US Account',
    base_currency: 'USD',
    initial_cash: '50000.00',
    available_cash: '50000.00',
    cost_method: 'fifo',
    notes: '',
    created_at: '2026-01-02T00:00:00Z',
    updated_at: '2026-01-02T00:00:00Z',
  };
  const emptyAccount: PortfolioAccount = {
    account_id: 'acc-empty',
    name: 'Empty Account',
    base_currency: 'HKD',
    initial_cash: '0.00',
    available_cash: '0.00',
    cost_method: 'weighted_avg',
    notes: '',
    created_at: '2026-01-03T00:00:00Z',
    updated_at: '2026-01-03T00:00:00Z',
  };

  const makePos = (overrides: Partial<PortfolioPosition>): PortfolioPosition => ({
    account_id: 'acc-a',
    symbol: '600519.SH',
    name: '贵州茅台',
    currency: 'CNY',
    region: 'CN',
    sector: '消费',
    quantity: '100',
    avg_cost: '1500.00',
    latest_price: '1600.00',
    daily_change: '20.00',
    today_estimated_pnl_base: '2000.00',
    market_value: '160000.00',
    market_value_base: '160000.00',
    unrealized_pnl: '10000.00',
    unrealized_pnl_base: '10000.00',
    unrealized_pnl_pct: '6.67',
    realized_pnl: '0.00',
    weight_pct: '60.00',
    take_profit_price: null,
    stop_loss_price: null,
    price_source: 'market',
    updated_at: '2026-12-25T07:00:00Z',
    ...overrides,
  });

  const positionA = makePos({ account_id: 'acc-a', symbol: '600519.SH', currency: 'CNY' });
  const positionB = makePos({
    account_id: 'acc-b',
    symbol: 'AAPL.US',
    name: 'Apple Inc.',
    region: 'US',
    sector: 'Technology',
    currency: 'USD',
    avg_cost: '180.00',
    latest_price: '195.00',
    daily_change: '-1.56',
    today_estimated_pnl_base: '-156.00',
    market_value: '19500.00',
    market_value_base: '19500.00',
    unrealized_pnl: '1500.00',
    unrealized_pnl_base: '1500.00',
    unrealized_pnl_pct: '8.33',
    weight_pct: '40.00',
  });
  const sharedPositionInA = makePos({
    account_id: 'acc-a',
    symbol: '0700.HK',
    name: '腾讯控股',
    region: 'HK',
    sector: '互联网',
    currency: 'HKD',
    quantity: '200',
    weight_pct: '20.00',
  });
  const sharedPositionInB = makePos({
    account_id: 'acc-b',
    symbol: '0700.HK',
    name: 'Tencent',
    region: 'HK',
    sector: 'Internet',
    currency: 'HKD',
    quantity: '300',
    weight_pct: '25.00',
  });

  const summaryA: PortfolioSummary = {
    scope: 'account',
    account_id: 'acc-a',
    base_currency: 'CNY',
    accounts_count: 1,
    positions_count: 1,
    trades_count: 1,
    total_assets: '260000.00',
    total_market_value: '160000.00',
    available_cash: '100000.00',
    position_ratio_pct: '61.54',
    today_estimated_pnl: '2000.00',
    today_estimated_pnl_pct: '0.77',
    total_unrealized_pnl: '10000.00',
    total_unrealized_pnl_pct: '6.67',
    total_realized_pnl: '0.00',
    total_dividend_income: '0.00',
    max_single_position: { symbol: '600519.SH', market_value_base: '160000.00', weight_pct: '61.54' },
    positions: [positionA],
    market_allocation: [],
    currency_allocation: [],
    sector_allocation: [],
    accounts: [],
    risk_config: {
      max_single_weight_pct: '30.00',
      max_sector_weight_pct: '50.00',
      updated_at: '2026-01-01T00:00:00Z',
    },
    price_alerts: [],
    risk_alerts: [],
    fx_as_of: '2026-12-25T07:00:00Z',
    fx_source: 'synthetic',
    fx_rates_per_usd: { CNY: '7.20', USD: '1.00', HKD: '7.80' },
  };

  const summaryB: PortfolioSummary = {
    scope: 'account',
    account_id: 'acc-b',
    base_currency: 'USD',
    accounts_count: 1,
    positions_count: 1,
    trades_count: 1,
    total_assets: '69500.00',
    total_market_value: '19500.00',
    available_cash: '50000.00',
    position_ratio_pct: '28.06',
    today_estimated_pnl: '-156.00',
    today_estimated_pnl_pct: '-0.22',
    total_unrealized_pnl: '1500.00',
    total_unrealized_pnl_pct: '8.33',
    total_realized_pnl: '0.00',
    total_dividend_income: '0.00',
    max_single_position: { symbol: 'AAPL.US', market_value_base: '19500.00', weight_pct: '28.06' },
    positions: [positionB],
    market_allocation: [],
    currency_allocation: [],
    sector_allocation: [],
    accounts: [],
    risk_config: {
      max_single_weight_pct: '25.00',
      max_sector_weight_pct: '45.00',
      updated_at: '2026-01-02T00:00:00Z',
    },
    price_alerts: [],
    risk_alerts: [],
    fx_as_of: '2026-12-25T07:00:00Z',
    fx_source: 'synthetic',
    fx_rates_per_usd: { CNY: '7.20', USD: '1.00', HKD: '7.80' },
  };

  const tradesA: PortfolioTrade[] = [
    {
      trade_id: 'tr-a1',
      account_id: 'acc-a',
      trade_type: 'BUY',
      symbol: '600519.SH',
      currency: 'CNY',
      price: '1500.00',
      quantity: '100',
      fee: '5.00',
      fx_rate_override: null,
      trade_date: '2026-12-01',
      notes: 'Account A buy',
      created_at: '2026-12-01T01:00:00Z',
      updated_at: '2026-12-01T01:00:00Z',
    },
  ];
  const tradesB: PortfolioTrade[] = [
    {
      trade_id: 'tr-b1',
      account_id: 'acc-b',
      trade_type: 'BUY',
      symbol: 'AAPL.US',
      currency: 'USD',
      price: '180.00',
      quantity: '100',
      fee: '1.00',
      fx_rate_override: null,
      trade_date: '2026-12-02',
      notes: 'Account B buy',
      created_at: '2026-12-02T01:00:00Z',
      updated_at: '2026-12-02T01:00:00Z',
    },
  ];

  return {
    accountA,
    accountB,
    emptyAccount,
    deletedAccountId: 'acc-deleted',
    positionA,
    positionB,
    sharedPositionInA,
    sharedPositionInB,
    summaryA,
    summaryB,
    tradesA,
    tradesB,
  };
}
