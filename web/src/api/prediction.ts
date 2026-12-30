import {
  Timeframe,
  PredictionResult,
  ModelEvaluationSummary,
  EvaluationRunRecord,
  ModelCatalogItem,
  PredictionRunRequest,
  PredictionRunResponse,
  PredictionTaskInfo,
  MlModelFamily,
  MlModelRecord,
  MlStatusResponse,
  MlTrainRequest,
  MlTrainingTaskRecord,
  ArenaRunRecord,
} from '../types';
import {
  ApiClientError,
  apiFetch,
  throwApiError,
  getRuntimeApiToken,
  ANALYSIS_BASE,
  PREDICTION_BASE,
  ML_BASE,
} from './client';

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

      const resp = await apiFetch(`${PREDICTION_BASE}/forecast?${params.toString()}`);
      if (resp.status === 404) return null;
      if (!resp.ok) await throwApiError(resp);
      return await resp.json();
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

export async function pruneMlModels(payload?: {
  symbol?: string;
  keep_latest?: number;
}): Promise<import('../types').MlPruneModelsResponse> {
  const res = await apiFetch(`${ML_BASE}/models/prune`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload ?? {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

const ML_TERMINAL_STATES = new Set(['completed', 'failed', 'cancelled']);

const ML_BACKOFF_STEPS_MS = [1000, 2000, 5000, 10000];

/**
 * Subscribe to live ML training / Arena task progress over fetch-based SSE.
 * Automatically sends Bearer runtime token & credentials, honors Retry-After /
 * capped exponential backoff (1s->2s->5s->10s), and aborts immediately on terminal/404.
 */
export function subscribeMlTaskEvents(
  taskId: string,
  onUpdate: (snapshot: MlTrainingTaskRecord) => void,
  onError?: (err: unknown) => void,
): () => void {
  const controller = new AbortController();
  let stopped = false;
  let retryTimer = 0;
  let retryAttempt = 0;
  const MAX_RETRIES = 6;

  const scheduleFallbackOrReconnect = (runner: () => Promise<void>, customDelayMs?: number) => {
    if (stopped || controller.signal.aborted) return;
    if (retryAttempt >= MAX_RETRIES) {
      stopped = true;
      return;
    }
    const baseMs =
      ML_BACKOFF_STEPS_MS[Math.min(retryAttempt, ML_BACKOFF_STEPS_MS.length - 1)];
    const delayMs = customDelayMs !== undefined ? Math.min(15000, Math.max(1000, customDelayMs)) : baseMs;
    retryAttempt += 1;
    window.clearTimeout(retryTimer);
    retryTimer = window.setTimeout(() => {
      void runner();
    }, delayMs);
  };

  const connectStream = async (): Promise<void> => {
    if (stopped || controller.signal.aborted) return;
    try {
      const headers = new Headers({ Accept: 'text/event-stream' });
      if (getRuntimeApiToken()) {
        headers.set('Authorization', `Bearer ${getRuntimeApiToken()}`);
      }
      const res = await fetch(`${ML_BASE}/tasks/${encodeURIComponent(taskId)}/events`, {
        method: 'GET',
        headers,
        credentials: 'same-origin',
        signal: controller.signal,
      });
      if (!res.ok) {
        await throwApiError(res);
      }
      if (!res.body) {
        const snap = await fetchMlTask(taskId);
        if (stopped || controller.signal.aborted) return;
        retryAttempt = 0;
        onUpdate(snap);
        if (ML_TERMINAL_STATES.has(snap.status)) {
          stopped = true;
          controller.abort();
          return;
        }
        scheduleFallbackOrReconnect(connectStream, 1000);
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let reachedTerminal = false;

      while (!stopped && !controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        retryAttempt = 0;
        buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n');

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
            const parsed = JSON.parse(dataLines.join('\n')) as Partial<MlTrainingTaskRecord> & {
              error?: string;
            };
            if (parsed.error === 'NOT_FOUND') {
              onError?.(
                new ApiClientError({
                  status: 404,
                  code: 'NOT_FOUND',
                  detail: `Training task ${taskId} not found`,
                }),
              );
              reachedTerminal = true;
              break;
            }
            if (parsed.task_id && parsed.status) {
              const snap = parsed as MlTrainingTaskRecord;
              onUpdate(snap);
              if (ML_TERMINAL_STATES.has(snap.status)) {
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

      if (reachedTerminal) {
        stopped = true;
        controller.abort();
      } else if (!stopped && !controller.signal.aborted) {
        scheduleFallbackOrReconnect(connectStream);
      }
    } catch (err) {
      if (stopped || controller.signal.aborted) return;
      if (
        err instanceof ApiClientError &&
        (err.status === 401 || err.status === 403 || err.status === 404)
      ) {
        stopped = true;
        controller.abort();
        onError?.(err);
        return;
      }
      onError?.(err);
      const retrySec =
        err instanceof ApiClientError && err.status === 429
          ? (err.retryAfterSeconds ?? 5)
          : undefined;
      scheduleFallbackOrReconnect(
        connectStream,
        retrySec !== undefined ? retrySec * 1000 : undefined,
      );
    }
  };

  void connectStream();

  return () => {
    stopped = true;
    window.clearTimeout(retryTimer);
    controller.abort();
  };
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
  signal?: AbortSignal,
): Promise<ArenaRunRecord | null> {
  const qs = new URLSearchParams({ symbol });
  if (horizon !== undefined) qs.set('horizon', String(horizon));
  const res = await apiFetch(`${ML_BASE}/arena/leaderboard?${qs.toString()}`, { signal });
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

export async function fetchCustomPlugins(): Promise<import('../types').CustomPluginScanResponse> {
  const res = await apiFetch(`${ML_BASE}/plugins`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function scanCustomPlugins(): Promise<import('../types').CustomPluginScanResponse> {
  const res = await apiFetch(`${ML_BASE}/plugins/scan`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchBacktestTemplates(): Promise<import('../types').BacktestTemplateSpec[]> {
  const res = await apiFetch(`${ANALYSIS_BASE}/backtest/templates`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function runStrategyBacktest(
  payload: import('../types').BacktestRunRequest,
): Promise<import('../types').BacktestRunResponse> {
  const res = await apiFetch(`${ANALYSIS_BASE}/backtest/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function exportResearchReport(
  payload: import('../types').ResearchReportExportRequest,
): Promise<{ blob: Blob; filename: string; sha256: string; version: string }> {
  const res = await apiFetch(`${ANALYSIS_BASE}/reports/export`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  const disp = res.headers?.get?.('Content-Disposition') || '';
  const match = /filename="?([^"]+)"?/i.exec(disp);
  const fallbackExt = payload.format === 'markdown' ? 'md' : payload.format;
  const filename = match?.[1] || `mie_report.${fallbackExt}`;
  return {
    blob: await res.blob(),
    filename,
    sha256: res.headers?.get?.('X-Report-SHA256') || '',
    version: res.headers?.get?.('X-App-Version') || '',
  };
}

export async function trustCustomPlugin(
  pluginId: string,
): Promise<import('../types').PluginTrustActionResponse> {
  const res = await apiFetch(`/api/v1/ml/plugins/${encodeURIComponent(pluginId)}/trust`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function disableCustomPlugin(
  pluginId: string,
): Promise<import('../types').PluginTrustActionResponse> {
  const res = await apiFetch(`/api/v1/ml/plugins/${encodeURIComponent(pluginId)}/disable`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function selfTestCustomPlugin(
  pluginId: string,
  timeoutSeconds = 5,
): Promise<import('../types').PluginSelfTestResponse> {
  const res = await apiFetch(
    `/api/v1/ml/plugins/${encodeURIComponent(pluginId)}/self-test?timeout_seconds=${timeoutSeconds}`,
    { method: 'POST' },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}
