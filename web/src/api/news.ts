import {
  apiFetch,
  throwApiError,
  NEWS_BASE,
  LLM_BASE,
} from './client';

export async function fetchNewsConfig(): Promise<import('../types').NewsConfigResponse> {
  const res = await apiFetch(`${NEWS_BASE}/config`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateNewsConfig(payload: {
  providers?: Array<{
    provider_id: string;
    enabled?: boolean;
    api_key?: string | null;
    clear_api_key?: boolean;
    enabled_subfeeds?: string[];
  }>;
  retention_days?: number;
}): Promise<import('../types').NewsConfigResponse> {
  const res = await apiFetch(`${NEWS_BASE}/config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function testNewsSource(payload: {
  provider_id: string;
  api_key?: string;
}): Promise<import('../types').NewsSourceTestResult> {
  const res = await apiFetch(`${NEWS_BASE}/test-source`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function syncAuthoritativeNews(payload?: {
  categories?: import('../types').NewsCategory[];
  symbols?: string[];
  provider_ids?: string[];
  limit_per_provider?: number;
  auto_prune?: boolean;
}): Promise<import('../types').NewsSyncResponse> {
  const res = await apiFetch(`${NEWS_BASE}/sync`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchNewsItems(params?: {
  symbol?: string;
  symbols?: string[];
  category?: import('../types').NewsCategory;
  since?: string;
  until?: string;
  q?: string;
  source_tier?: string;
  provider_id?: string;
  limit?: number;
  offset?: number;
}): Promise<import('../types').NewsItemsResponse> {
  const qs = new URLSearchParams();
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.symbols !== undefined) qs.set('symbols', params.symbols.join(','));
  if (params?.category) qs.set('category', params.category);
  if (params?.since) qs.set('since', params.since);
  if (params?.until) qs.set('until', params.until);
  if (params?.q) qs.set('q', params.q);
  if (params?.source_tier) qs.set('source_tier', params.source_tier);
  if (params?.provider_id) qs.set('provider_id', params.provider_id);
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  if (params?.offset !== undefined) qs.set('offset', String(params.offset));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${NEWS_BASE}/items${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchNewsStatus(): Promise<import('../types').NewsStatusSummary> {
  const res = await apiFetch(`${NEWS_BASE}/status`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchLlmConfig(): Promise<import('../types').LLMGatewayConfigSummary> {
  const res = await apiFetch(`${LLM_BASE}/config`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateLlmConfig(payload: {
  provider_type: 'cloud';
  provider_preset?: import('../types').LLMProviderPreset;
  base_url?: string;
  model_name?: string;
  timeout_seconds?: number;
  max_concurrency?: number;
  min_interval_seconds?: number;
  enabled?: boolean;
  api_key?: string | null;
  clear_api_key?: boolean;
  fallback_enabled?: boolean;
  fallback_provider_preset?: import('../types').LLMProviderPreset;
  fallback_base_url?: string;
  fallback_model_name?: string;
  fallback_api_key?: string | null;
  clear_fallback_api_key?: boolean;
  primary_failover_timeout_seconds?: number;
}): Promise<import('../types').LLMGatewayConfigSummary> {
  const res = await apiFetch(`${LLM_BASE}/config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function clearLlmConfig(
  slot: 'all' | 'primary' | 'fallback' = 'all',
): Promise<import('../types').LLMGatewayConfigSummary> {
  const res = await apiFetch(`${LLM_BASE}/config?slot=${encodeURIComponent(slot)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function testLlmConnection(payload?: {
  slot?: 'primary' | 'fallback';
  provider_type?: 'cloud';
  provider_preset?: import('../types').LLMProviderPreset;
  base_url?: string;
  model_name?: string;
  api_key?: string;
  timeout_seconds?: number;
}): Promise<import('../types').LLMTestConnectionResult> {
  const res = await apiFetch(`${LLM_BASE}/test-connection`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider_type: 'cloud', ...(payload ?? {}) }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchNewsAnalysis(
  newsId: string,
): Promise<import('../types').NewsAnalysisLookupResponse> {
  const res = await apiFetch(`${NEWS_BASE}/${encodeURIComponent(newsId)}/analysis`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function analyzeNewsItem(
  newsId: string,
  force = false,
): Promise<import('../types').NewsAnalysisResult> {
  const res = await apiFetch(`${NEWS_BASE}/${encodeURIComponent(newsId)}/analyze`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ force }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function generateNewsBrief(payload?: {
  symbols?: string[];
  hours?: number;
  force?: boolean;
  language?: string;
}): Promise<import('../types').NewsBriefResult> {
  const res = await apiFetch(`${NEWS_BASE}/brief`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchMajorNewsEvents(
  symbol: string,
  params?: {
    start_date?: string;
    end_date?: string;
    min_importance?: import('../types').NewsImportanceLevel;
  },
): Promise<import('../types').MajorNewsEventsResponse> {
  const qs = new URLSearchParams({ symbol });
  if (params?.start_date) qs.set('start_date', params.start_date);
  if (params?.end_date) qs.set('end_date', params.end_date);
  if (params?.min_importance) qs.set('min_importance', params.min_importance);
  const res = await apiFetch(`${NEWS_BASE}/events?${qs.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function searchNewsHybrid(params: {
  q: string;
  mode?: import('../types').NewsSearchMode;
  symbol?: string;
  category?: import('../types').NewsCategory;
  event_type?: string;
  sentiment?: string;
  start_date?: string;
  end_date?: string;
  limit?: number;
  offset?: number;
}): Promise<import('../types').NewsHybridSearchResponse> {
  const qs = new URLSearchParams();
  qs.set('q', params.q);
  if (params.mode) qs.set('mode', params.mode);
  if (params.symbol) qs.set('symbol', params.symbol);
  if (params.category) qs.set('category', params.category);
  if (params.event_type) qs.set('event_type', params.event_type);
  if (params.sentiment) qs.set('sentiment', params.sentiment);
  if (params.start_date) qs.set('start_date', params.start_date);
  if (params.end_date) qs.set('end_date', params.end_date);
  if (params.limit !== undefined) qs.set('limit', String(params.limit));
  if (params.offset !== undefined) qs.set('offset', String(params.offset));
  const res = await apiFetch(`${NEWS_BASE}/search?${qs.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function rebuildNewsSemanticIndex(
  wait: boolean = true,
): Promise<import('../types').NewsSemanticRebuildResponse> {
  const res = await apiFetch(`${NEWS_BASE}/semantic-index/rebuild?wait=${wait ? 'true' : 'false'}`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchNewsEventStudy(
  params?: {
    start_date?: string;
    end_date?: string;
    symbol?: string;
    event_type?: string;
    sentiment?: string;
    benchmark?: string;
    matrix_mode?: import('../types').EventStudyMatrixMode;
    matrix_window?: import('../types').EventStudyWindowKey;
  },
  signal?: AbortSignal,
): Promise<import('../types').EventStudyResponse> {
  const qs = new URLSearchParams();
  if (params?.start_date) qs.set('start_date', params.start_date);
  if (params?.end_date) qs.set('end_date', params.end_date);
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.event_type) qs.set('event_type', params.event_type);
  if (params?.sentiment) qs.set('sentiment', params.sentiment);
  if (params?.benchmark) qs.set('benchmark', params.benchmark);
  if (params?.matrix_mode) qs.set('matrix_mode', params.matrix_mode);
  if (params?.matrix_window) qs.set('matrix_window', params.matrix_window);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${NEWS_BASE}/event-study${suffix}`, { signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchNewsEventStudySamples(
  params?: {
    event_type?: string;
    sector?: string;
    mcap_bucket?: string;
    sentiment?: string;
    window?: import('../types').EventStudyWindowKey;
    start_date?: string;
    end_date?: string;
    symbol?: string;
    benchmark?: string;
    limit?: number;
  },
  signal?: AbortSignal,
): Promise<import('../types').EventStudySamplesResponse> {
  const qs = new URLSearchParams();
  if (params?.event_type) qs.set('event_type', params.event_type);
  if (params?.sector) qs.set('sector', params.sector);
  if (params?.mcap_bucket) qs.set('mcap_bucket', params.mcap_bucket);
  if (params?.sentiment) qs.set('sentiment', params.sentiment);
  if (params?.window) qs.set('window', params.window);
  if (params?.start_date) qs.set('start_date', params.start_date);
  if (params?.end_date) qs.set('end_date', params.end_date);
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.benchmark) qs.set('benchmark', params.benchmark);
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${NEWS_BASE}/event-study/samples${suffix}`, { signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}
