import {
  BarsResponse,
  QuoteResponse,
  SecuritiesResponse,
  Timeframe,
  AdjustType,
  IndicatorsResponse,
  BreadthReport,
  SectorSummary,
  RelativePerformance,
  PredictionResult,
  ModelEvaluationSummary,
  EvaluationRunRecord,
  ModelCatalogItem,
  AcquisitionTaskEventSnapshot,
  AcquisitionTaskRecord,
  CreateAcquisitionTaskRequest,
  ProviderConfigPublicView,
  ProviderConfigUpdatePayload,
  ProviderTestRequest,
  ProviderTestResult,
  PredictionRunRequest,
  PredictionRunResponse,
  PredictionTaskInfo,
  SystemOverview,
  WatchlistItem,
  WatchlistResponse,
} from './types';
import { ApiClientError, buildApiClientError } from './lib/errorMessages';

export { ApiClientError };

const MARKET_BASE = '/api/v1/market';
const ANALYSIS_BASE = '/api/v1/analysis';
const PREDICTION_BASE = '/api/v1/prediction';
const ACQUISITION_BASE = '/api/v1/acquisition';
const SYSTEM_BASE = '/api/v1/system';

const TOKEN_STORAGE_KEY = 'mie.apiToken';
let tokenEpoch = 0;

export function getApiToken(): string {
  try {
    return sessionStorage.getItem(TOKEN_STORAGE_KEY) || '';
  } catch {
    return '';
  }
}

export function setApiToken(token: string): void {
  try {
    const clean = token.trim();
    if (clean) {
      sessionStorage.setItem(TOKEN_STORAGE_KEY, clean);
    } else {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    }
    tokenEpoch += 1;
    invalidatePredictionCache();
  } catch {
    /* ignore storage unavailable */
  }
}

export function clearApiToken(): void {
  try {
    sessionStorage.removeItem(TOKEN_STORAGE_KEY);
    tokenEpoch += 1;
    invalidatePredictionCache();
  } catch {
    /* ignore storage unavailable */
  }
}

async function throwApiError(res: Response): Promise<never> {
  let rawText = '';
  try {
    rawText = await res.text();
  } catch {
    rawText = '';
  }
  throw buildApiClientError(res.status, rawText);
}

async function apiFetch(input: string, init: RequestInit = {}): Promise<Response> {
  const headers = new Headers(init.headers);
  const token = getApiToken();
  if (token) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  const res = await fetch(input, { ...init, headers });
  if (res.status === 401 && typeof window !== 'undefined') {
    let payload: unknown = null;
    try {
      const cloned = res.clone();
      const bodyText = await cloned.text();
      if (bodyText) payload = buildApiClientError(res.status, bodyText);
    } catch {
      payload = null;
    }
    window.dispatchEvent(new CustomEvent('mie:auth-required', { detail: payload }));
  }
  return res;
}

export interface AuthStatus {
  auth_required: boolean;
  read_auth_required: boolean;
  authenticated: boolean;
}

export async function fetchAuthStatus(): Promise<AuthStatus | null> {
  try {
    const headers = new Headers();
    const token = getApiToken();
    if (token) headers.set('Authorization', `Bearer ${token}`);
    const res = await fetch(SYSTEM_BASE + '/auth-status', { headers });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function fetchHealth(): Promise<{ status: string; version: string } | null> {
  try {
    const res = await fetch(SYSTEM_BASE + '/health');
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function fetchSecurities(
  market?: string,
  search?: string,
  limit: number = 20
): Promise<SecuritiesResponse> {
  const params = new URLSearchParams();
  if (market) params.append('market', market);
  if (search) params.append('search', search);
  params.append('limit', limit.toString());

  try {
    const res = await apiFetch(`${MARKET_BASE}/securities?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch (err) {
    console.warn('API fetchSecurities failed, returning empty list:', err);
    return {
      total: 0,
      items: [],
    };
  }
}

export async function fetchBars(
  symbol: string,
  timeframe: Timeframe = '1d',
  adjType: AdjustType = 'none',
  limit: number = 1000
): Promise<BarsResponse> {
  const params = new URLSearchParams({
    symbol,
    timeframe,
    adj_type: adjType,
    limit: limit.toString(),
  });

  try {
    const res = await apiFetch(`${MARKET_BASE}/bars?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data: BarsResponse = await res.json();
    return data;
  } catch (err) {
    console.warn(`API fetchBars failed for ${symbol}:`, err);
    return {
      symbol,
      timeframe,
      adj_type: adjType,
      count: 0,
      data_quality_status: 'DISCONNECTED',
      source_id: 'offline',
      updated_at: new Date().toISOString(),
      is_cached: false,
      bars: [],
    };
  }
}

export async function fetchQuote(symbol: string): Promise<QuoteResponse | null> {
  try {
    const res = await apiFetch(`${MARKET_BASE}/quote?symbol=${encodeURIComponent(symbol)}`);
    if (!res.ok) {
      console.warn(`fetchQuote returned HTTP ${res.status} for ${symbol}`);
      return null;
    }
    return await res.json();
  } catch (err) {
    console.warn(`API fetchQuote failed for ${symbol}:`, err);
    return null;
  }
}

export async function fetchIndicators(
  symbol: string,
  timeframe: Timeframe = '1d',
  adjType: AdjustType = 'qfq',
  limit: number = 500
): Promise<IndicatorsResponse> {
  const params = new URLSearchParams({
    symbol,
    timeframe,
    adj_type: adjType,
    limit: limit.toString(),
  });

  try {
    const res = await apiFetch(`${ANALYSIS_BASE}/indicators?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data: IndicatorsResponse = await res.json();
    return data;
  } catch (err) {
    console.warn(`API fetchIndicators failed for ${symbol}:`, err);
    return {
      symbol,
      timeframe,
      adj_type: adjType,
      count: 0,
      is_cached: false,
      rows: [],
    };
  }
}

export async function fetchMarketBreadth(market: string = 'CN_A'): Promise<BreadthReport | null> {
  try {
    const res = await apiFetch(`${ANALYSIS_BASE}/breadth?market=${market}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch (err) {
    console.warn('API fetchMarketBreadth failed:', err);
    return null;
  }
}

export async function fetchSectors(
  benchmarkSymbol: string = '000001.SH'
): Promise<SectorSummary[]> {
  try {
    const res = await apiFetch(`${ANALYSIS_BASE}/sectors?benchmark_symbol=${benchmarkSymbol}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    return data.sectors || [];
  } catch (err) {
    console.warn('API fetchSectors failed:', err);
    return [];
  }
}

export async function fetchRelativePerformance(
  symbol: string,
  benchmarkSymbol: string = '000001.SH'
): Promise<RelativePerformance | null> {
  const params = new URLSearchParams({
    symbol,
    benchmark_symbol: benchmarkSymbol,
  });

  try {
    const res = await apiFetch(`${ANALYSIS_BASE}/relative-performance?${params.toString()}`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch (err) {
    console.warn('API fetchRelativePerformance failed:', err);
    return null;
  }
}

export async function fetchModelCatalog(): Promise<ModelCatalogItem[]> {
  try {
    const res = await apiFetch(`${PREDICTION_BASE}/models`);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    return data.models || [];
  } catch (err) {
    console.warn('API fetchModelCatalog failed:', err);
    return [];
  }
}

const PREDICTION_CACHE_TTL_MS = 120_000;
const inflightPredictions = new Map<string, Promise<unknown>>();
const predictionCache = new Map<string, { expiresAt: number; value: unknown }>();

export function invalidatePredictionCache(symbol?: string): void {
  if (!symbol) {
    predictionCache.clear();
    return;
  }
  const needle = `:${symbol.trim().toUpperCase()}:`;
  for (const key of Array.from(predictionCache.keys())) {
    if (key.includes(needle)) {
      predictionCache.delete(key);
    }
  }
}

function buildPredictionCacheKey(
  kind: 'forecast' | 'walkforward',
  symbol: string,
  horizon: number,
  modelName: string,
  allowSynthetic: boolean,
  timeframe: Timeframe = '1d',
  scope: string = 'per_symbol',
  thresholdMode: string = 'horizon_scaled',
): string {
  const tokenScope = getApiToken() ? `auth#${tokenEpoch}` : `anon#${tokenEpoch}`;
  return [
    kind,
    symbol.trim().toUpperCase(),
    horizon,
    timeframe,
    modelName,
    scope,
    thresholdMode,
    allowSynthetic ? '1' : '0',
    tokenScope,
  ].join(':');
}

async function deduplicatedPredictionFetch<T>(
  key: string,
  loader: () => Promise<T | null>,
  forceRefresh: boolean = false,
): Promise<T | null> {
  if (!forceRefresh) {
    const cached = predictionCache.get(key);
    if (cached && cached.expiresAt > Date.now()) {
      return cached.value as T;
    }
    const existing = inflightPredictions.get(key);
    if (existing) {
      return (await existing) as T | null;
    }
  }

  const work = (async () => {
    const value = await loader();
    if (value !== null) {
      predictionCache.set(key, {
        expiresAt: Date.now() + PREDICTION_CACHE_TTL_MS,
        value,
      });
    }
    return value;
  })();

  inflightPredictions.set(key, work);
  try {
    return await work;
  } finally {
    if (inflightPredictions.get(key) === work) {
      inflightPredictions.delete(key);
    }
  }
}

export interface PredictionFetchOptions {
  forceRefresh?: boolean;
  signal?: AbortSignal;
  timeframe?: Timeframe;
  scope?: 'per_symbol' | 'global';
  thresholdMode?: 'horizon_scaled' | 'quantile_calibrated' | 'fixed_pct';
}

export async function fetchForecast(
  symbol: string,
  horizon: number = 5,
  modelName: string = 'lightgbm_quant_model',
  allowSynthetic: boolean = false,
  options: PredictionFetchOptions = {},
): Promise<PredictionResult | null> {
  const timeframe: Timeframe = options.timeframe ?? '1d';
  const scope = options.scope ?? 'per_symbol';
  const thresholdMode = options.thresholdMode ?? 'horizon_scaled';
  const cacheKey = buildPredictionCacheKey(
    'forecast',
    symbol,
    horizon,
    modelName,
    allowSynthetic,
    timeframe,
    scope,
    thresholdMode,
  );
  const res = await deduplicatedPredictionFetch<PredictionResult>(
    cacheKey,
    async () => {
      const params = new URLSearchParams();
      params.append('symbol', symbol);
      params.append('horizon', horizon.toString());
      params.append('model_name', modelName);
      params.append('timeframe', timeframe);
      params.append('scope', scope);
      params.append('threshold_mode', thresholdMode);
      if (allowSynthetic) {
        params.append('allow_synthetic', 'true');
      }

      try {
        const resp = await apiFetch(`${PREDICTION_BASE}/forecast?${params.toString()}`);
        if (!resp.ok) {
          console.warn(`fetchForecast returned HTTP ${resp.status} for ${symbol}`);
          return null;
        }
        return await resp.json();
      } catch (err) {
        console.warn('API fetchForecast failed:', err);
        return null;
      }
    },
    Boolean(options.forceRefresh),
  );
  if (options.signal?.aborted) return null;
  return res;
}

export async function fetchWalkForwardReport(
  symbol: string,
  horizon: number = 5,
  modelName: string = 'lightgbm_quant_model',
  allowSynthetic: boolean = false,
  options: PredictionFetchOptions = {},
): Promise<ModelEvaluationSummary | null> {
  const timeframe: Timeframe = options.timeframe ?? '1d';
  const scope = options.scope ?? 'per_symbol';
  const thresholdMode = options.thresholdMode ?? 'horizon_scaled';
  const cacheKey = buildPredictionCacheKey(
    'walkforward',
    symbol,
    horizon,
    modelName,
    allowSynthetic,
    timeframe,
    scope,
    thresholdMode,
  );
  const res = await deduplicatedPredictionFetch<ModelEvaluationSummary>(
    cacheKey,
    async () => {
      const params = new URLSearchParams();
      params.append('symbol', symbol);
      params.append('horizon', horizon.toString());
      params.append('model_name', modelName);
      params.append('timeframe', timeframe);
      params.append('scope', scope);
      params.append('threshold_mode', thresholdMode);
      if (allowSynthetic) {
        params.append('allow_synthetic', 'true');
      }

      try {
        const resp = await apiFetch(`${PREDICTION_BASE}/walk-forward-report?${params.toString()}`);
        if (!resp.ok) {
          console.warn(`fetchWalkForwardReport returned HTTP ${resp.status} for ${symbol}`);
          return null;
        }
        return await resp.json();
      } catch (err) {
        console.warn('API fetchWalkForwardReport failed:', err);
        return null;
      }
    },
    Boolean(options.forceRefresh),
  );
  if (options.signal?.aborted) return null;
  return res;
}

export async function compareModelsEvaluation(
  symbol: string,
  horizon: number = 5,
  modelNames: string[] = ['naive_drift_baseline', 'ridge_linear_baseline', 'lightgbm_quant_model'],
  allowSynthetic: boolean = false,
  options: PredictionFetchOptions = {},
): Promise<EvaluationRunRecord | null> {
  const timeframe: Timeframe = options.timeframe ?? '1d';
  const scope = options.scope ?? 'per_symbol';
  const thresholdMode = options.thresholdMode ?? 'horizon_scaled';
  const modelsKey = [...modelNames].sort().join(',');
  const cacheKey = buildPredictionCacheKey(
    'walkforward',
    symbol,
    horizon,
    `compare:${modelsKey}`,
    allowSynthetic,
    timeframe,
    scope,
    thresholdMode,
  );
  const res = await deduplicatedPredictionFetch<EvaluationRunRecord>(
    cacheKey,
    async () => {
      try {
        const resp = await apiFetch(`${PREDICTION_BASE}/evaluations/compare`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            symbol,
            horizon,
            timeframe,
            scope,
            threshold_mode: thresholdMode,
            model_names: modelNames,
            allow_synthetic: allowSynthetic,
            persist: true,
          }),
        });
        if (!resp.ok) {
          console.warn(`compareModelsEvaluation returned HTTP ${resp.status} for ${symbol}`);
          return null;
        }
        return await resp.json();
      } catch (err) {
        console.warn('API compareModelsEvaluation failed:', err);
        return null;
      }
    },
    Boolean(options.forceRefresh),
  );
  if (options.signal?.aborted) return null;
  return res;
}

// --------------------------------------------------------------------------- //
// Acquisition APIs (Directive 1, 5)
// --------------------------------------------------------------------------- //

export async function createAcquisitionTask(
  req: CreateAcquisitionTaskRequest
): Promise<{ task_id: string; status: string; symbols_count: number; created_at: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchAcquisitionTask(task_id: string): Promise<AcquisitionTaskRecord> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${task_id}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function listAcquisitionTasks(
  limit: number = 20,
  status?: string
): Promise<{ tasks: AcquisitionTaskRecord[] }> {
  const params = new URLSearchParams();
  params.append('limit', limit.toString());
  if (status) params.append('status', status);

  const res = await apiFetch(`${ACQUISITION_BASE}/tasks?${params.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function cancelAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; status: string; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${task_id}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function resumeAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; resumed: boolean; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${task_id}/resume`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function cleanupZombieTasks(): Promise<{ cleaned_zombie_tasks_count: number }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/cleanup-zombies`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export const fetchAcquisitionTaskDetail = fetchAcquisitionTask;

const SSE_TERMINAL_STATES = new Set([
  'SUCCESS',
  'FAILED',
  'CANCELLED',
  'PARTIAL_SUCCESS',
  'INTERRUPTED',
]);

/**
 * Subscribe to real-time acquisition task progress via fetch() + ReadableStream SSE.
 * Never uses native EventSource so Authorization: Bearer header is always sent safely.
 * Falls back gracefully to polling fetchAcquisitionTask() if streaming fails mid-flight.
 */
export function subscribeAcquisitionTaskEvents(
  taskId: string,
  onUpdate: (snapshot: AcquisitionTaskEventSnapshot) => void,
  onError?: (err: unknown) => void,
): () => void {
  const controller = new AbortController();
  let stopped = false;
  let pollTimer = 0;

  const scheduleFallbackPoll = () => {
    if (stopped || controller.signal.aborted) return;
    const poll = async () => {
      if (stopped || controller.signal.aborted) return;
      try {
        const detail = await fetchAcquisitionTask(taskId);
        if (stopped || controller.signal.aborted) return;
        const done = (detail.completed_symbols ?? 0) + (detail.failed_symbols ?? 0);
        const pct =
          detail.progress_percent ??
          (detail.total_symbols > 0 ? (done / detail.total_symbols) * 100 : 100);
        const snapshot: AcquisitionTaskEventSnapshot = {
          task_id: detail.task_id,
          status: detail.status,
          total_symbols: detail.total_symbols,
          completed_symbols: detail.completed_symbols,
          failed_symbols: detail.failed_symbols,
          progress_percent: pct,
          elapsed_seconds: detail.elapsed_seconds ?? null,
          eta_seconds: detail.eta_seconds ?? null,
          current_symbol: detail.current_symbol ?? null,
        };
        onUpdate(snapshot);
        if (!SSE_TERMINAL_STATES.has(detail.status)) {
          pollTimer = window.setTimeout(poll, 2000);
        }
      } catch (pollErr) {
        if (!stopped && !controller.signal.aborted) {
          onError?.(pollErr);
          pollTimer = window.setTimeout(poll, 3500);
        }
      }
    };
    pollTimer = window.setTimeout(poll, 1200);
  };

  void (async () => {
    try {
      const headers = new Headers({ Accept: 'text/event-stream' });
      const token = getApiToken();
      if (token) {
        headers.set('Authorization', `Bearer ${token}`);
      }
      const res = await fetch(
        `${ACQUISITION_BASE}/tasks/${encodeURIComponent(taskId)}/events`,
        {
          method: 'GET',
          headers,
          signal: controller.signal,
        },
      );
      if (res.status === 401 && typeof window !== 'undefined') {
        let payload: unknown = null;
        try {
          const text = await res.clone().text();
          if (text) payload = buildApiClientError(res.status, text);
        } catch {
          payload = null;
        }
        window.dispatchEvent(new CustomEvent('mie:auth-required', { detail: payload }));
      }
      if (!res.ok) {
        await throwApiError(res);
      }
      if (!res.body) {
        scheduleFallbackPoll();
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let reachedTerminal = false;

      while (!stopped && !controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        buffer = buffer.replace(/\r\n/g, '\n');

        let sepIndex = buffer.indexOf('\n\n');
        while (sepIndex !== -1) {
          const block = buffer.slice(0, sepIndex);
          buffer = buffer.slice(sepIndex + 2);
          sepIndex = buffer.indexOf('\n\n');

          const dataLines = block
            .split('\n')
            .filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).trimStart());

          if (dataLines.length === 0) continue;
          const rawJson = dataLines.join('\n');
          try {
            const parsed = JSON.parse(rawJson) as Partial<AcquisitionTaskEventSnapshot> & {
              error?: string;
            };
            if (parsed.error === 'NOT_FOUND') {
              onError?.(
                new ApiClientError({
                  status: 404,
                  code: 'NOT_FOUND',
                  detail: `Task ${taskId} not found`,
                }),
              );
              reachedTerminal = true;
              break;
            }
            if (parsed.task_id && parsed.status) {
              const snap = parsed as AcquisitionTaskEventSnapshot;
              onUpdate(snap);
              if (SSE_TERMINAL_STATES.has(snap.status)) {
                reachedTerminal = true;
                break;
              }
            }
          } catch {
            /* ignore malformed SSE frame */
          }
        }
        if (reachedTerminal) break;
      }

      if (!reachedTerminal && !stopped && !controller.signal.aborted) {
        scheduleFallbackPoll();
      }
    } catch (err) {
      if (stopped || controller.signal.aborted) return;
      if (err instanceof ApiClientError && (err.status === 401 || err.status === 404)) {
        onError?.(err);
        return;
      }
      onError?.(err);
      scheduleFallbackPoll();
    }
  })();

  return () => {
    stopped = true;
    window.clearTimeout(pollTimer);
    controller.abort();
  };
}

export const streamAcquisitionTaskEvents = subscribeAcquisitionTaskEvents;

// --------------------------------------------------------------------------- //
// Step 5 Provider Config, System Overview & Watchlist APIs
// --------------------------------------------------------------------------- //

export async function fetchProviderConfig(): Promise<ProviderConfigPublicView> {
  const res = await apiFetch(`${SYSTEM_BASE}/provider-config`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateProviderConfig(
  payload: ProviderConfigUpdatePayload,
): Promise<ProviderConfigPublicView> {
  const res = await apiFetch(`${SYSTEM_BASE}/provider-config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function testProviderConnection(
  payload: ProviderTestRequest,
): Promise<ProviderTestResult> {
  const res = await apiFetch(`${ACQUISITION_BASE}/providers/test`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchSystemOverview(): Promise<SystemOverview> {
  const res = await apiFetch(`${SYSTEM_BASE}/overview`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchWatchlist(): Promise<WatchlistResponse> {
  const res = await apiFetch(`${MARKET_BASE}/watchlist`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function addWatchlistItem(
  symbol: string,
  note: string = '',
  sortOrder: number = 0,
): Promise<WatchlistItem> {
  const res = await apiFetch(`${MARKET_BASE}/watchlist`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ symbol, note, sort_order: sortOrder }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function removeWatchlistItem(
  symbol: string,
): Promise<{ deleted: boolean; symbol: string }> {
  const res = await apiFetch(`${MARKET_BASE}/watchlist/${encodeURIComponent(symbol)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

// --------------------------------------------------------------------------- //
// Step 8 Unified One-Click Prediction & Cooperative Cancellation APIs
// --------------------------------------------------------------------------- //

export async function runPrediction(req: PredictionRunRequest): Promise<PredictionRunResponse> {
  const res = await apiFetch(`${PREDICTION_BASE}/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchPredictionTask(taskId: string): Promise<PredictionTaskInfo> {
  const res = await apiFetch(`${PREDICTION_BASE}/tasks/${encodeURIComponent(taskId)}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function cancelPredictionTask(taskId: string): Promise<PredictionTaskInfo> {
  const res = await apiFetch(`${PREDICTION_BASE}/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}
