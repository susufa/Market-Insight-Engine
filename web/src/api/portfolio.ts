import {
  PORTFOLIO_BASE,
  apiFetch,
  throwApiError,
} from './client';

export async function fetchPortfolioAccounts(options?: {
  signal?: AbortSignal;
}): Promise<import('../types').PortfolioAccount[]> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/accounts`, { signal: options?.signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function createPortfolioAccount(payload: {
  name: string;
  base_currency: import('../types').PortfolioCurrencyCode;
  initial_cash: string | number;
  notes?: string;
}): Promise<import('../types').PortfolioAccount> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/accounts`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updatePortfolioAccount(
  accountId: string,
  payload: {
    name?: string;
    base_currency?: import('../types').PortfolioCurrencyCode;
    initial_cash?: string | number;
    notes?: string;
  },
): Promise<import('../types').PortfolioAccount> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/accounts/${encodeURIComponent(accountId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function deletePortfolioAccount(
  accountId: string,
): Promise<{ deleted: boolean; account_id: string }> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/accounts/${encodeURIComponent(accountId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchPortfolioTrades(params?: {
  account_id?: string;
  symbol?: string;
  trade_type?: string;
  signal?: AbortSignal;
}): Promise<import('../types').PortfolioTrade[]> {
  const qs = new URLSearchParams();
  if (params?.account_id) qs.set('account_id', params.account_id);
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.trade_type) qs.set('trade_type', params.trade_type);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades${suffix}`, { signal: params?.signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function createPortfolioTrade(payload: {
  account_id: string;
  trade_type: import('../types').PortfolioTradeType;
  symbol: string;
  currency?: import('../types').PortfolioCurrencyCode;
  price: string | number;
  quantity: string | number;
  fee?: string | number;
  fx_rate_override?: string | number | null;
  trade_date: string;
  notes?: string;
}): Promise<import('../types').PortfolioTrade> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updatePortfolioTrade(
  tradeId: string,
  payload: {
    trade_type?: import('../types').PortfolioTradeType;
    symbol?: string;
    currency?: import('../types').PortfolioCurrencyCode;
    price?: string | number;
    quantity?: string | number;
    fee?: string | number;
    fx_rate_override?: string | number | null;
    clear_fx_override?: boolean;
    trade_date?: string;
    notes?: string;
  },
): Promise<import('../types').PortfolioTrade> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades/${encodeURIComponent(tradeId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function deletePortfolioTrade(
  tradeId: string,
): Promise<{ deleted: boolean; trade_id: string }> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades/${encodeURIComponent(tradeId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchPortfolioSummary(params?: {
  account_id?: string;
  base_currency?: import('../types').PortfolioCurrencyCode;
  signal?: AbortSignal;
}): Promise<import('../types').PortfolioSummary> {
  const qs = new URLSearchParams();
  if (params?.account_id) qs.set('account_id', params.account_id);
  if (params?.base_currency) qs.set('base_currency', params.base_currency);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${PORTFOLIO_BASE}/summary${suffix}`, { signal: params?.signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function exportPortfolioLedgerText(params: {
  account_id?: string;
  format: 'csv' | 'json';
}): Promise<string> {
  const qs = new URLSearchParams({ format: params.format });
  if (params.account_id) qs.set('account_id', params.account_id);
  const res = await apiFetch(`${PORTFOLIO_BASE}/export?${qs.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.text();
}

export async function fetchPortfolioRiskConfig(): Promise<import('../types').PortfolioRiskConfig> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/risk-config`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updatePortfolioRiskConfig(payload: {
  max_single_weight_pct: string | number;
  max_sector_weight_pct: string | number;
}): Promise<import('../types').PortfolioRiskConfig> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/risk-config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function upsertPortfolioPriceAlert(
  symbol: string,
  payload: {
    account_id: string;
    take_profit_price?: string | number | null;
    stop_loss_price?: string | number | null;
    notes?: string;
  },
): Promise<import('../types').PortfolioPriceAlert> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/alerts/${encodeURIComponent(symbol)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function deletePortfolioPriceAlert(
  symbol: string,
  accountId: string,
): Promise<{ deleted: boolean; account_id: string; symbol: string }> {
  const qs = new URLSearchParams({ account_id: accountId });
  const res = await apiFetch(
    `${PORTFOLIO_BASE}/alerts/${encodeURIComponent(symbol)}?${qs.toString()}`,
    { method: 'DELETE' },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function generatePortfolioHealthBrief(payload?: {
  account_id?: string | null;
  base_currency?: import('../types').PortfolioCurrencyCode | null;
  hours?: number;
  force?: boolean;
  language?: 'zh-CN' | 'zh-TW' | 'en-US';
}): Promise<import('../types').PortfolioHealthBriefResponse> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/health-brief`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchPortfolioNav(
  accountId: string,
  params?: {
    cost_method?: import('../types').PortfolioCostMethod;
    benchmark?: string;
    start_date?: string;
    end_date?: string;
  },
): Promise<import('../types').PortfolioNavResponse> {
  const qs = new URLSearchParams();
  if (params?.cost_method) qs.set('cost_method', params.cost_method);
  if (params?.benchmark) qs.set('benchmark', params.benchmark);
  if (params?.start_date) qs.set('start_date', params.start_date);
  if (params?.end_date) qs.set('end_date', params.end_date);
  const tail = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${PORTFOLIO_BASE}/accounts/${encodeURIComponent(accountId)}/nav${tail}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updatePortfolioCostMethod(
  accountId: string,
  costMethod: import('../types').PortfolioCostMethod,
): Promise<import('../types').PortfolioAccount> {
  const res = await apiFetch(
    `${PORTFOLIO_BASE}/accounts/${encodeURIComponent(accountId)}/cost-method`,
    {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ cost_method: costMethod }),
    },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function previewPortfolioRebalance(
  accountId: string,
  payload: import('../types').PortfolioRebalanceRequest,
): Promise<import('../types').PortfolioRebalanceResponse> {
  const res = await apiFetch(
    `${PORTFOLIO_BASE}/accounts/${encodeURIComponent(accountId)}/rebalance`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export interface TradeImportParseResponse {
  headers: string[];
  suggested_mapping: Record<string, string>;
  total_rows: number;
  truncated?: boolean;
  rows: Array<Record<string, string>>;
}

export interface TradeImportPreviewRow {
  row_index: number;
  status: 'valid' | 'duplicate' | 'error';
  error?: string | null;
  trade?: Record<string, unknown>;
  raw?: Record<string, string>;
}

export interface TradeImportResult {
  account_id: string;
  account_revision?: string;
  preview_revision?: string;
  total_rows?: number;
  truncated?: boolean;
  committed: boolean;
  imported_count: number;
  valid_count: number;
  duplicate_count: number;
  error_count: number;
  replay_ok: boolean;
  replay_error: string | null;
  projected_cash: string | null;
  projected_positions: number | null;
  rows: TradeImportPreviewRow[];
}

export async function parseTradeImport(payload: {
  filename: string;
  csv_text?: string;
  file_base64?: string;
}): Promise<TradeImportParseResponse> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades/import/parse`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function previewTradeImport(payload: {
  account_id: string;
  mapping: Record<string, string>;
  rows: Array<Record<string, string>>;
  sort_order?: 'asc' | 'desc';
}): Promise<TradeImportResult> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades/import/preview`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function commitTradeImport(payload: {
  account_id: string;
  mapping: Record<string, string>;
  rows: Array<Record<string, string>>;
  sort_order?: 'asc' | 'desc';
  expected_preview_revision?: string;
  allow_partial?: boolean;
}): Promise<TradeImportResult> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades/import/commit`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}
