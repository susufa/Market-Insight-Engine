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
  AcquisitionPoolsResponse,
  AcquisitionPreflightRequest,
  AcquisitionPreflightResponse,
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
  SystemLogEntry,
  SystemLogsResponse,
  WatchlistItem,
  WatchlistResponse,
  ListingRegion,
  FxRatesResponse,
  OnlineSecurityResolveResponse,
  SecurityRegisterResponse,
  RegionCatalogSyncResponse,
  MlModelFamily,
  MlModelRecord,
  MlStatusResponse,
  MlTrainRequest,
  MlTrainingTaskRecord,
  ArenaRunRecord,
} from './types';
import { ApiClientError, buildApiClientError } from './lib/errorMessages';

export { ApiClientError };

const MARKET_BASE = '/api/v1/market';
const ANALYSIS_BASE = '/api/v1/analysis';
const PREDICTION_BASE = '/api/v1/prediction';
const ACQUISITION_BASE = '/api/v1/acquisition';
const SYSTEM_BASE = '/api/v1/system';
const ML_BASE = '/api/v1/ml';

async function throwApiError(res: Response): Promise<never> {
  let rawText = '';
  try {
    rawText = await res.text();
  } catch {
    rawText = '';
  }
  throw buildApiClientError(res.status, rawText);
}

async function apiFetch(
  input: string,
  init: RequestInit = {},
  _options: { suppressAuthEvent?: boolean } = {},
): Promise<Response> {
  const headers = new Headers(init.headers);
  return await fetch(input, { ...init, headers });
}

export interface AuthStatus {
  auth_required: boolean;
  read_auth_required: boolean;
  authenticated: boolean;
}

export async function fetchAuthStatus(): Promise<AuthStatus | null> {
  try {
    const res = await fetch(SYSTEM_BASE + '/auth-status');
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

export async function fetchMarketProfiles(): Promise<import('./types').MarketProfilesResponse | null> {
  try {
    const res = await apiFetch(`${MARKET_BASE}/profiles`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function fetchSecurityRegionCounts(): Promise<import('./types').RegionCountsResponse | null> {
  try {
    const res = await apiFetch(`${MARKET_BASE}/securities/counts`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function fetchSecurities(
  market?: string,
  search?: string,
  limit: number = 20,
  region?: import('./types').ListingRegion | import('./types').ListingRegion[]
): Promise<SecuritiesResponse> {
  const params = new URLSearchParams();
  if (market) params.append('market', market);
  if (region) {
    const regionVal = Array.isArray(region) ? region.join(',') : region;
    if (regionVal) params.append('region', regionVal);
  }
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

export async function fetchIndicesSummary(
  symbols?: string[]
): Promise<import('./types').GlobalIndicesSummaryResponse | null> {
  const qs =
    symbols && symbols.length > 0
      ? `?symbols=${encodeURIComponent(symbols.join(','))}`
      : '';
  try {
    const res = await apiFetch(`${MARKET_BASE}/indices/summary${qs}`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function fetchTopbarIndicesConfig(): Promise<import('./types').TopbarIndicesConfigResponse | null> {
  try {
    const res = await apiFetch(`${MARKET_BASE}/indices/config`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function updateTopbarIndicesConfig(payload: {
  symbols?: string[];
  reset_default?: boolean;
}): Promise<import('./types').TopbarIndicesConfigResponse> {
  const res = await apiFetch(`${MARKET_BASE}/indices/config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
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
  const scopeKey = 'open';
  return [
    kind,
    symbol.trim().toUpperCase(),
    horizon,
    timeframe,
    modelName,
    scope,
    thresholdMode,
    allowSynthetic ? '1' : '0',
    scopeKey,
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
  modelId?: string | null;
  modelFamily?: string | null;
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
  const cacheModelTag = options.modelId
    ? `${modelName}@${options.modelId}`
    : options.modelFamily
      ? `${modelName}:${options.modelFamily}`
      : modelName;
  const cacheKey = buildPredictionCacheKey(
    'forecast',
    symbol,
    horizon,
    cacheModelTag,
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
      if (options.modelId) {
        params.append('model_id', options.modelId);
      }
      if (options.modelFamily) {
        params.append('model_family', options.modelFamily);
      }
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

export async function fetchAcquisitionPools(): Promise<AcquisitionPoolsResponse> {
  const res = await apiFetch(
    `${ACQUISITION_BASE}/pools`,
    undefined,
    { suppressAuthEvent: true },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function preflightAcquisition(
  req: AcquisitionPreflightRequest
): Promise<AcquisitionPreflightResponse> {
  const res = await apiFetch(
    `${ACQUISITION_BASE}/preflight`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
    },
    { suppressAuthEvent: true },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function pauseAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; status: string; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${task_id}/pause`, {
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

export async function retryFailedAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; retried_count: number; retried_symbols: string[]; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${task_id}/retry-failed`, {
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
  'PAUSED',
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
          skipped_symbols: detail.skipped_symbols ?? detail.skipped_count ?? 0,
          completed_count: detail.completed_count ?? detail.completed_symbols,
          skipped_count: detail.skipped_count ?? detail.skipped_symbols ?? 0,
          failed_symbols: detail.failed_symbols,
          failed_count: detail.failed_count ?? detail.failed_symbols,
          progress_percent: pct,
          elapsed_seconds: detail.elapsed_seconds ?? null,
          eta_seconds: detail.eta_seconds ?? null,
          symbols_per_minute: detail.symbols_per_minute ?? null,
          current_symbol: detail.current_symbol ?? null,
          failed_items: detail.failed_items ?? [],
          task_type: detail.task_type,
          compute_device: detail.compute_device,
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
      const res = await fetch(
        `${ACQUISITION_BASE}/tasks/${encodeURIComponent(taskId)}/events`,
        {
          method: 'GET',
          headers,
          signal: controller.signal,
        },
      );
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

export async function fetchStorageStats(): Promise<import('./types').StorageStatsResponse | null> {
  try {
    const res = await apiFetch(`${SYSTEM_BASE}/storage/stats`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function pruneIntradayStorage(
  dryRun = false,
): Promise<import('./types').IntradayPruneResponse> {
  const qs = dryRun ? '?dry_run=true' : '';
  const res = await apiFetch(`/api/v1/storage/intraday/prune${qs}`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchIntradayBars(payload: {
  symbol: string;
  timeframe: Timeframe;
  days?: number;
  force_refresh?: boolean;
}): Promise<import('./types').IntradayFetchResponse> {
  const res = await apiFetch(`${MARKET_BASE}/intraday/fetch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchSystemLogs(params: {
  level?: string;
  module?: string;
  q?: string;
  after_id?: number;
  limit?: number;
  suppressAuthEvent?: boolean;
} = {}): Promise<SystemLogsResponse> {
  const qs = new URLSearchParams();
  if (params.level) qs.set('level', params.level);
  if (params.module) qs.set('module', params.module);
  if (params.q) qs.set('q', params.q);
  if (params.after_id !== undefined) qs.set('after_id', String(params.after_id));
  if (params.limit !== undefined) qs.set('limit', String(params.limit));

  const suffix = qs.toString();
  const res = await apiFetch(
    `${SYSTEM_BASE}/logs${suffix ? `?${suffix}` : ''}`,
    {},
    { suppressAuthEvent: Boolean(params.suppressAuthEvent) },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export function subscribeSystemLogs(
  params: {
    level?: string;
    module?: string;
    q?: string;
    tail?: number;
  },
  onEntry: (entry: SystemLogEntry) => void,
  onStatus?: (state: 'connecting' | 'live' | 'reconnecting' | 'error', err?: unknown) => void,
): () => void {
  const controller = new AbortController();
  let stopped = false;
  let retryTimer = 0;
  let attempt = 0;

  const connect = async () => {
    if (stopped || controller.signal.aborted) return;
    onStatus?.(attempt === 0 ? 'connecting' : 'reconnecting');

    const qs = new URLSearchParams();
    if (params.level && params.level !== 'ALL') qs.set('level', params.level);
    if (params.module && params.module !== 'all') qs.set('module', params.module);
    if (params.q) qs.set('q', params.q);
    qs.set('tail', String(params.tail ?? 120));

    try {
      const headers = new Headers({ Accept: 'text/event-stream' });
      const res = await fetch(`${SYSTEM_BASE}/logs/stream?${qs.toString()}`, {
        method: 'GET',
        headers,
        signal: controller.signal,
      });

      if (!res.ok || !res.body) {
        await throwApiError(res);
      }

      attempt = 0;
      onStatus?.('live');
      const reader = res.body!.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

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
          try {
            const parsed = JSON.parse(dataLines.join('\n')) as SystemLogEntry;
            if (typeof parsed.id === 'number' && parsed.message !== undefined) {
              onEntry(parsed);
            }
          } catch {
            /* ignore malformed SSE event */
          }
        }
      }
    } catch (err) {
      if (stopped || controller.signal.aborted) return;
      onStatus?.('error', err);
    }

    if (!stopped && !controller.signal.aborted) {
      attempt += 1;
      const delayMs = Math.min(8000, 800 * Math.pow(1.6, Math.min(attempt, 5)));
      retryTimer = window.setTimeout(() => {
        void connect();
      }, delayMs);
    }
  };

  void connect();

  return () => {
    stopped = true;
    window.clearTimeout(retryTimer);
    controller.abort();
  };
}

export async function exportSystemLogs(payload: {
  format?: 'zip' | 'txt';
  level?: string;
  module?: string;
  q?: string;
  limit?: number;
} = {}): Promise<{ blob: Blob; filename: string }> {
  const res = await apiFetch(`${SYSTEM_BASE}/logs/export`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      format: payload.format ?? 'zip',
      level: payload.level ?? 'ALL',
      module: payload.module ?? 'all',
      q: payload.q || null,
      limit: payload.limit ?? 2000,
    }),
  });
  if (!res.ok) await throwApiError(res);
  const disp = res.headers.get('content-disposition') || '';
  const match = /filename="?([^";]+)"?/i.exec(disp);
  const filename = match?.[1] || `mie_diagnostics.${payload.format ?? 'zip'}`;
  const blob = await res.blob();
  return { blob, filename };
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

export async function syncSecurityCatalog(
  market: 'CN_A' | 'CN_HK' | 'INDEX' = 'CN_A',
): Promise<{ target: string; synced_count: number; source: string; synced_at: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/metadata/sync`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ target: 'securities', market }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function syncRegionCatalog(
  region: ListingRegion = 'US',
): Promise<RegionCatalogSyncResponse> {
  const res = await apiFetch(`${MARKET_BASE}/securities/sync-catalog`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ region }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function resolveOnlineSecurities(
  query: string,
  limit = 12,
): Promise<OnlineSecurityResolveResponse> {
  const params = new URLSearchParams({ q: query, limit: String(limit) });
  const res = await apiFetch(`${MARKET_BASE}/securities/resolve?${params.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function registerOnlineSecurity(payload: {
  symbol: string;
  name?: string;
  en_name?: string;
  industry?: string;
  region?: ListingRegion;
  exchange?: string;
  currency?: string;
  asset_type?: string;
}): Promise<SecurityRegisterResponse> {
  const res = await apiFetch(`${MARKET_BASE}/securities/register`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchFxRates(refresh = false): Promise<FxRatesResponse | null> {
  try {
    const q = refresh ? '?refresh=true' : '';
    const res = await apiFetch(`${MARKET_BASE}/fx/rates${q}`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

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

// --------------------------------------------------------------------------- //
// 0.6.5 Local ML Training & Model Registry APIs
// --------------------------------------------------------------------------- //

export async function fetchMlStatus(): Promise<MlStatusResponse | null> {
  try {
    const res = await apiFetch(`${ML_BASE}/status`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function trainMlModels(req: MlTrainRequest): Promise<MlTrainingTaskRecord> {
  const res = await apiFetch(`${ML_BASE}/train`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchMlTasks(limit = 20): Promise<MlTrainingTaskRecord[]> {
  const res = await apiFetch(`${ML_BASE}/tasks?limit=${limit}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchMlTask(taskId: string): Promise<MlTrainingTaskRecord> {
  const res = await apiFetch(`${ML_BASE}/tasks/${encodeURIComponent(taskId)}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function cancelMlTask(taskId: string): Promise<MlTrainingTaskRecord> {
  const res = await apiFetch(`${ML_BASE}/tasks/${encodeURIComponent(taskId)}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchMlModels(params?: {
  symbol?: string;
  model_family?: MlModelFamily;
  horizon?: number;
}): Promise<MlModelRecord[]> {
  const qs = new URLSearchParams();
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.model_family) qs.set('model_family', params.model_family);
  if (params?.horizon) qs.set('horizon', String(params.horizon));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${ML_BASE}/models${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function setDefaultMlModel(modelId: string): Promise<MlModelRecord> {
  const res = await apiFetch(`${ML_BASE}/models/${encodeURIComponent(modelId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ is_default: true }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function deleteMlModel(
  modelId: string,
): Promise<{ deleted: boolean; model_id: string }> {
  const res = await apiFetch(`${ML_BASE}/models/${encodeURIComponent(modelId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function runMlArena(req: {
  symbol: string;
  horizon?: number;
  families?: Array<MlModelFamily | string>;
  set_champion_default?: boolean;
}): Promise<MlTrainingTaskRecord> {
  const res = await apiFetch(`${ML_BASE}/arena/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchArenaLeaderboard(
  symbol: string,
  horizon?: number,
): Promise<ArenaRunRecord | null> {
  const qs = new URLSearchParams({ symbol });
  if (horizon !== undefined) qs.set('horizon', String(horizon));
  const res = await apiFetch(`${ML_BASE}/arena/leaderboard?${qs.toString()}`);
  if (res.status === 404) return null;
  if (!res.ok) await throwApiError(res);
  return (await res.json()) as ArenaRunRecord | null;
}

export async function exportArenaReport(
  symbol: string,
  horizon: number,
  format: 'json' | 'markdown',
): Promise<boolean> {
  const qs = new URLSearchParams({ symbol, horizon: String(horizon), format });
  const res = await apiFetch(`${ML_BASE}/arena/export?${qs.toString()}`);
  if (!res.ok) await throwApiError(res);
  const text = await res.text();
  const safeSym = symbol.toLowerCase().replace(/[^a-z0-9._-]+/g, '_');
  const ext = format === 'markdown' ? 'md' : 'json';
  const mime =
    format === 'markdown' ? 'text/markdown;charset=utf-8' : 'application/json;charset=utf-8';
  const blob = new Blob([text], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `arena_${safeSym}_h${horizon}.${ext}`;
  a.style.display = 'none';
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
  return true;
}

export async function fetchCustomPlugins(): Promise<import('./types').CustomPluginScanResponse> {
  const res = await apiFetch(`${ML_BASE}/plugins`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function scanCustomPlugins(): Promise<import('./types').CustomPluginScanResponse> {
  const res = await apiFetch(`${ML_BASE}/plugins/scan`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

// --------------------------------------------------------------------------- //
// Authoritative Direct News & Cloud LLM Gateway (0.7.1 - 0.7.3)
// --------------------------------------------------------------------------- //

const NEWS_BASE = '/api/v1/news';
const LLM_BASE = '/api/v1/llm';

export async function fetchNewsConfig(): Promise<import('./types').NewsConfigResponse> {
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
}): Promise<import('./types').NewsConfigResponse> {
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
}): Promise<import('./types').NewsSourceTestResult> {
  const res = await apiFetch(`${NEWS_BASE}/test-source`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function syncAuthoritativeNews(payload?: {
  categories?: import('./types').NewsCategory[];
  symbols?: string[];
  provider_ids?: string[];
  limit_per_provider?: number;
  auto_prune?: boolean;
}): Promise<import('./types').NewsSyncResponse> {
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
  category?: import('./types').NewsCategory;
  since?: string;
  until?: string;
  q?: string;
  source_tier?: string;
  provider_id?: string;
  limit?: number;
  offset?: number;
}): Promise<import('./types').NewsItemsResponse> {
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

export async function fetchNewsStatus(): Promise<import('./types').NewsStatusSummary> {
  const res = await apiFetch(`${NEWS_BASE}/status`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchLlmConfig(): Promise<import('./types').LLMGatewayConfigSummary> {
  const res = await apiFetch(`${LLM_BASE}/config`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateLlmConfig(payload: {
  provider_type: 'cloud';
  provider_preset?: import('./types').LLMProviderPreset;
  base_url?: string;
  model_name?: string;
  timeout_seconds?: number;
  max_concurrency?: number;
  min_interval_seconds?: number;
  enabled?: boolean;
  api_key?: string | null;
  clear_api_key?: boolean;
  fallback_enabled?: boolean;
  fallback_provider_preset?: import('./types').LLMProviderPreset;
  fallback_base_url?: string;
  fallback_model_name?: string;
  fallback_api_key?: string | null;
  clear_fallback_api_key?: boolean;
  primary_failover_timeout_seconds?: number;
}): Promise<import('./types').LLMGatewayConfigSummary> {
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
): Promise<import('./types').LLMGatewayConfigSummary> {
  const res = await apiFetch(`${LLM_BASE}/config?slot=${encodeURIComponent(slot)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function testLlmConnection(payload?: {
  slot?: 'primary' | 'fallback';
  provider_type?: 'cloud';
  provider_preset?: import('./types').LLMProviderPreset;
  base_url?: string;
  model_name?: string;
  api_key?: string;
  timeout_seconds?: number;
}): Promise<import('./types').LLMTestConnectionResult> {
  const res = await apiFetch(`${LLM_BASE}/test-connection`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ provider_type: 'cloud', ...(payload ?? {}) }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

// --------------------------------------------------------------------------- //
// AI News Analysis, Watchlist Daily Brief & Chart Event Markers (0.7.4)
// --------------------------------------------------------------------------- //

export async function fetchNewsAnalysis(
  newsId: string,
): Promise<import('./types').NewsAnalysisLookupResponse> {
  const res = await apiFetch(`${NEWS_BASE}/${encodeURIComponent(newsId)}/analysis`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function analyzeNewsItem(
  newsId: string,
  force = false,
): Promise<import('./types').NewsAnalysisResult> {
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
}): Promise<import('./types').NewsBriefResult> {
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
    min_importance?: import('./types').NewsImportanceLevel;
  },
): Promise<import('./types').MajorNewsEventsResponse> {
  const qs = new URLSearchParams({ symbol });
  if (params?.start_date) qs.set('start_date', params.start_date);
  if (params?.end_date) qs.set('end_date', params.end_date);
  if (params?.min_importance) qs.set('min_importance', params.min_importance);
  const res = await apiFetch(`${NEWS_BASE}/events?${qs.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

// Local-only portfolio ledger REST wrappers (0.7.5 + 0.7.6)
const PORTFOLIO_BASE = '/api/v1/portfolio';

export async function fetchPortfolioAccounts(): Promise<import('./types').PortfolioAccount[]> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/accounts`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function createPortfolioAccount(payload: {
  name: string;
  base_currency: import('./types').PortfolioCurrencyCode;
  initial_cash: string | number;
  notes?: string;
}): Promise<import('./types').PortfolioAccount> {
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
    base_currency?: import('./types').PortfolioCurrencyCode;
    initial_cash?: string | number;
    notes?: string;
  },
): Promise<import('./types').PortfolioAccount> {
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
}): Promise<import('./types').PortfolioTrade[]> {
  const qs = new URLSearchParams();
  if (params?.account_id) qs.set('account_id', params.account_id);
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.trade_type) qs.set('trade_type', params.trade_type);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${PORTFOLIO_BASE}/trades${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function createPortfolioTrade(payload: {
  account_id: string;
  trade_type: import('./types').PortfolioTradeType;
  symbol: string;
  currency?: import('./types').PortfolioCurrencyCode;
  price: string | number;
  quantity: string | number;
  fee?: string | number;
  fx_rate_override?: string | number | null;
  trade_date: string;
  notes?: string;
}): Promise<import('./types').PortfolioTrade> {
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
    trade_type?: import('./types').PortfolioTradeType;
    symbol?: string;
    currency?: import('./types').PortfolioCurrencyCode;
    price?: string | number;
    quantity?: string | number;
    fee?: string | number;
    fx_rate_override?: string | number | null;
    clear_fx_override?: boolean;
    trade_date?: string;
    notes?: string;
  },
): Promise<import('./types').PortfolioTrade> {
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
  base_currency?: import('./types').PortfolioCurrencyCode;
}): Promise<import('./types').PortfolioSummary> {
  const qs = new URLSearchParams();
  if (params?.account_id) qs.set('account_id', params.account_id);
  if (params?.base_currency) qs.set('base_currency', params.base_currency);
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${PORTFOLIO_BASE}/summary${suffix}`);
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

export async function fetchPortfolioRiskConfig(): Promise<import('./types').PortfolioRiskConfig> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/risk-config`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updatePortfolioRiskConfig(payload: {
  max_single_weight_pct: string | number;
  max_sector_weight_pct: string | number;
}): Promise<import('./types').PortfolioRiskConfig> {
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
): Promise<import('./types').PortfolioPriceAlert> {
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
  base_currency?: import('./types').PortfolioCurrencyCode | null;
  hours?: number;
  force?: boolean;
  language?: 'zh-CN' | 'zh-TW' | 'en-US';
}): Promise<import('./types').PortfolioHealthBriefResponse> {
  const res = await apiFetch(`${PORTFOLIO_BASE}/health-brief`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}
