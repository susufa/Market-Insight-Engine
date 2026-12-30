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
  WatchlistItem,
  WatchlistResponse,
  ListingRegion,
  FxRatesResponse,
  OnlineSecurityResolveResponse,
  RegionCatalogSyncResponse,
} from '../types';
import {
  ApiClientError,
  apiFetch,
  throwApiError,
  getRuntimeApiToken,
  MARKET_BASE,
  ANALYSIS_BASE,
} from './client';

export async function fetchMarketProfiles(): Promise<import('../types').MarketProfilesResponse | null> {
  try {
    const res = await apiFetch(`${MARKET_BASE}/profiles`);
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
  region?: import('../types').ListingRegion | import('../types').ListingRegion[],
  signal?: AbortSignal,
): Promise<SecuritiesResponse> {
  const params = new URLSearchParams();
  if (market) params.append('market', market);
  if (region) {
    const regionVal = Array.isArray(region) ? region.join(',') : region;
    if (regionVal) params.append('region', regionVal);
  }
  if (search) params.append('search', search);
  params.append('limit', limit.toString());

  const res = await apiFetch(`${MARKET_BASE}/securities?${params.toString()}`, { signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchBars(
  symbol: string,
  timeframe: Timeframe = '1d',
  adjType: AdjustType = 'none',
  limit: number = 1000,
  signal?: AbortSignal
): Promise<BarsResponse> {
  const params = new URLSearchParams({
    symbol,
    timeframe,
    adj_type: adjType,
    limit: limit.toString(),
  });

  const res = await apiFetch(`${MARKET_BASE}/bars?${params.toString()}`, { signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchIndicesSummary(
  symbols?: string[]
): Promise<import('../types').GlobalIndicesSummaryResponse | null> {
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

export async function fetchTopbarIndicesConfig(): Promise<import('../types').TopbarIndicesConfigResponse | null> {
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
}): Promise<import('../types').TopbarIndicesConfigResponse> {
  const res = await apiFetch(`${MARKET_BASE}/indices/config`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchQuote(symbol: string, signal?: AbortSignal): Promise<QuoteResponse | null> {
  const res = await apiFetch(`${MARKET_BASE}/quote?symbol=${encodeURIComponent(symbol)}`, { signal });
  if (res.status === 404) return null;
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchIndicators(
  symbol: string,
  timeframe: Timeframe = '1d',
  adjType: AdjustType = 'qfq',
  limit: number = 500,
  signal?: AbortSignal,
): Promise<IndicatorsResponse> {
  const params = new URLSearchParams({
    symbol,
    timeframe,
    adj_type: adjType,
    limit: limit.toString(),
  });

  const res = await apiFetch(`${ANALYSIS_BASE}/indicators?${params.toString()}`, { signal });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchMarketBreadth(market: string = 'CN_A'): Promise<BreadthReport | null> {
  try {
    const res = await apiFetch(`${ANALYSIS_BASE}/breadth?market=${encodeURIComponent(market)}`);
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
    const res = await apiFetch(
      `${ANALYSIS_BASE}/sectors?benchmark_symbol=${encodeURIComponent(benchmarkSymbol)}`,
    );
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
  benchmarkSymbol: string = '000001.SH',
  signal?: AbortSignal,
): Promise<RelativePerformance | null> {
  const params = new URLSearchParams({
    symbol,
    benchmark_symbol: benchmarkSymbol,
  });

  try {
    const res = await apiFetch(`${ANALYSIS_BASE}/relative-performance?${params.toString()}`, { signal });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch (err) {
    if ((err as { name?: string } | null)?.name === 'AbortError') return null;
    console.warn('API fetchRelativePerformance failed:', err);
    return null;
  }
}

export async function fetchWatchlist(
  includeQuotes: boolean = false,
  groupName?: string | null,
): Promise<WatchlistResponse> {
  const qs = new URLSearchParams();
  if (includeQuotes) qs.set('include_quotes', 'true');
  if (groupName && groupName.trim() && groupName !== 'all') qs.set('group_name', groupName.trim());
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${MARKET_BASE}/watchlist${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function addWatchlistItem(
  symbol: string,
  note: string = '',
  sortOrder: number = 0,
  groupName: string = 'observation',
): Promise<WatchlistItem> {
  const res = await apiFetch(`${MARKET_BASE}/watchlist`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ symbol, note, sort_order: sortOrder, group_name: groupName }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function patchWatchlistItem(
  symbol: string,
  patch: { note?: string; group_name?: string; sort_order?: number },
): Promise<WatchlistItem> {
  const res = await apiFetch(`${MARKET_BASE}/watchlist/${encodeURIComponent(symbol)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(patch),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function reorderWatchlistItems(
  items: Array<{ symbol: string; sort_order: number; group_name?: string; note?: string }>,
): Promise<{ updated: number }> {
  const res = await apiFetch(`${MARKET_BASE}/watchlist/reorder`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ items }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export interface ChartDrawingPoint {
  ts: string;
  price: number;
}

export interface ChartDrawingRecord {
  drawing_id: string;
  symbol: string;
  timeframe: string;
  drawing_type: 'hline' | 'trendline' | 'ruler';
  points: ChartDrawingPoint[];
  style?: Record<string, unknown>;
  note?: string;
  created_at: string;
  updated_at: string;
}

export async function fetchChartDrawings(
  symbol: string,
  timeframe: string = '1d',
): Promise<{ symbol: string; timeframe: string; drawings: ChartDrawingRecord[] }> {
  const qs = new URLSearchParams({ symbol, timeframe });
  const res = await apiFetch(`${MARKET_BASE}/drawings?${qs.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function upsertChartDrawing(payload: {
  drawing_id?: string;
  symbol: string;
  timeframe: string;
  drawing_type: 'hline' | 'trendline' | 'ruler';
  points: ChartDrawingPoint[];
  style?: Record<string, unknown>;
  note?: string;
}): Promise<ChartDrawingRecord> {
  const res = await apiFetch(`${MARKET_BASE}/drawings`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function deleteChartDrawing(
  drawingId: string,
): Promise<{ deleted: boolean; drawing_id: string }> {
  const res = await apiFetch(`${MARKET_BASE}/drawings/${encodeURIComponent(drawingId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function clearChartDrawings(
  symbol: string,
  timeframe: string = '1d',
): Promise<{ deleted_count: number; symbol: string; timeframe: string }> {
  const qs = new URLSearchParams({ symbol, timeframe });
  const res = await apiFetch(`${MARKET_BASE}/drawings?${qs.toString()}`, { method: 'DELETE' });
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

export const MARKET_SSE_BACKOFF_SCHEDULE_MS = [1000, 2000, 4000, 8000, 30000] as const;

type MarketSseStatus = 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error';
type AlertListener = (payload: import('../types').MarketStreamAlertPayload) => void;
type StatusListener = (state: MarketSseStatus) => void;

const _sharedAlertListeners = new Set<AlertListener>();
const _sharedStatusListeners = new Set<StatusListener>();
let _sharedStreamStatus: MarketSseStatus = 'connecting';
let _sharedStreamActiveCount = 0;

export function emitSharedMarketAlert(
  payload: import('../types').MarketStreamAlertPayload,
): void {
  for (const fn of _sharedAlertListeners) fn(payload);
}

export function emitSharedMarketStatus(state: MarketSseStatus): void {
  _sharedStreamStatus = state;
  for (const fn of _sharedStatusListeners) fn(state);
}

export function subscribeSharedMarketAlerts(
  onAlert: AlertListener,
  onStatus?: StatusListener,
): () => void {
  _sharedAlertListeners.add(onAlert);
  if (onStatus) {
    _sharedStatusListeners.add(onStatus);
    onStatus(_sharedStreamStatus);
  }
  return () => {
    _sharedAlertListeners.delete(onAlert);
    if (onStatus) _sharedStatusListeners.delete(onStatus);
  };
}

export function hasSharedMarketStream(): boolean {
  return _sharedStreamActiveCount > 0;
}

export function subscribeMarketStream(
  params: {
    symbols?: string[];
    include_indices?: boolean;
    include_alerts?: boolean;
    interval_ms?: number;
  },
  handlers: {
    onQuoteDelta?: (payload: import('../types').MarketStreamQuoteDeltaPayload) => void;
    onIndicesDelta?: (payload: import('../types').GlobalIndicesSummaryResponse) => void;
    onAlertTriggered?: (payload: import('../types').MarketStreamAlertPayload) => void;
    onSystemStatus?: (payload: { status: string; version: string; error_count: number; ts: string }) => void;
    onStatus?: (state: 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error') => void;
  },
): () => void {
  let controller: AbortController | null = null;
  let stopped = false;
  let retryTimer = 0;
  let stableTimer = 0;
  let attempt = 0;
  _sharedStreamActiveCount += 1;

  const isHidden = () =>
    typeof document !== 'undefined' && document.visibilityState === 'hidden';

  const reportStatus = (state: MarketSseStatus) => {
    handlers.onStatus?.(state);
    emitSharedMarketStatus(state);
  };

  const cleanupConnection = () => {
    window.clearTimeout(retryTimer);
    window.clearTimeout(stableTimer);
    retryTimer = 0;
    stableTimer = 0;
    if (controller) {
      controller.abort();
      controller = null;
    }
  };

  const connect = async () => {
    if (stopped || isHidden()) {
      if (!stopped && isHidden()) reportStatus('paused');
      return;
    }
    cleanupConnection();
    const localController = new AbortController();
    controller = localController;
    reportStatus(attempt === 0 ? 'connecting' : 'reconnecting');

    const qs = new URLSearchParams();
    if (params.symbols && params.symbols.length > 0) {
      qs.set('symbols', params.symbols.join(','));
    }
    qs.set('include_indices', String(params.include_indices ?? true));
    qs.set('include_alerts', String(params.include_alerts ?? true));
    if (params.interval_ms) qs.set('interval_ms', String(params.interval_ms));

    try {
      const headers = new Headers({ Accept: 'text/event-stream' });
      if (getRuntimeApiToken()) {
        headers.set('Authorization', `Bearer ${getRuntimeApiToken()}`);
      }
      const res = await fetch(`${MARKET_BASE}/stream?${qs.toString()}`, {
        method: 'GET',
        headers,
        credentials: 'same-origin',
        signal: localController.signal,
      });
      if (!res.ok || !res.body) {
        if (res.status === 401 && typeof window !== 'undefined') {
          window.dispatchEvent(new CustomEvent('mie:auth-required'));
        }
        await throwApiError(res);
      }
      reportStatus('live');
      // Only reset backoff after a valid event arrives OR connection stays healthy >= 3s.
      stableTimer = window.setTimeout(() => {
        if (!stopped && !localController.signal.aborted) {
          attempt = 0;
        }
      }, 3000);

      const reader = res.body!.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let trailingCr = false;

      while (!stopped && !localController.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        const rawChunk = decoder.decode(value, { stream: true });
        const combined: string = trailingCr ? `\r${rawChunk}` : rawChunk;
        trailingCr = combined.endsWith('\r');
        const slice: string = trailingCr ? combined.slice(0, -1) : combined;
        buffer += slice.replace(/\r\n/g, '\n').replace(/\r/g, '\n');

        let sepIndex = buffer.indexOf('\n\n');
        while (sepIndex !== -1) {
          const block = buffer.slice(0, sepIndex);
          buffer = buffer.slice(sepIndex + 2);
          sepIndex = buffer.indexOf('\n\n');

          let eventName = 'message';
          const dataLines: string[] = [];
          for (const line of block.split('\n')) {
            if (!line || line.startsWith(':')) continue;
            if (line.startsWith('event:')) {
              eventName = line.slice(6).trim();
            } else if (line.startsWith('data:')) {
              dataLines.push(line.slice(5).trimStart());
            }
          }
          if (dataLines.length === 0) continue;
          try {
            const parsed = JSON.parse(dataLines.join('\n')) as unknown;
            attempt = 0;
            if (eventName === 'quote_delta') {
              handlers.onQuoteDelta?.(
                parsed as import('../types').MarketStreamQuoteDeltaPayload,
              );
            } else if (eventName === 'indices_delta') {
              handlers.onIndicesDelta?.(
                parsed as import('../types').GlobalIndicesSummaryResponse,
              );
            } else if (eventName === 'alert_triggered') {
              const alertPayload = parsed as import('../types').MarketStreamAlertPayload;
              handlers.onAlertTriggered?.(alertPayload);
              emitSharedMarketAlert(alertPayload);
            } else if (eventName === 'system_status') {
              handlers.onSystemStatus?.(
                parsed as { status: string; version: string; error_count: number; ts: string },
              );
            }
          } catch {
            /* ignore malformed SSE frame */
          }
        }
      }
    } catch (err) {
      if (stopped || localController.signal.aborted) return;
      reportStatus('error');
      if (
        err instanceof ApiClientError &&
        (err.status === 401 || err.status === 403 || err.status === 404)
      ) {
        stopped = true;
        return;
      }
    } finally {
      window.clearTimeout(stableTimer);
      stableTimer = 0;
    }

    if (!stopped && !localController.signal.aborted && !isHidden()) {
      const idx = Math.min(attempt, MARKET_SSE_BACKOFF_SCHEDULE_MS.length - 1);
      const base = MARKET_SSE_BACKOFF_SCHEDULE_MS[idx];
      const jitter = 0.8 + Math.random() * 0.4;
      const delayMs = Math.max(250, Math.round(base * jitter));
      attempt += 1;
      retryTimer = window.setTimeout(() => {
        void connect();
      }, delayMs);
    }
  };

  const handleVisibility = () => {
    if (stopped) return;
    if (isHidden()) {
      cleanupConnection();
      reportStatus('paused');
    } else {
      attempt = 0;
      void connect();
    }
  };

  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', handleVisibility);
  }
  void connect();

  return () => {
    stopped = true;
    _sharedStreamActiveCount = Math.max(0, _sharedStreamActiveCount - 1);
    if (typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', handleVisibility);
    }
    cleanupConnection();
  };
}

export async function fetchFundamentals(
  symbol: string,
): Promise<import('../types').FundamentalsResponse> {
  const res = await apiFetch(`/api/v1/fundamentals/${encodeURIComponent(symbol)}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function refreshFundamentals(
  symbol: string,
): Promise<import('../types').FundamentalsResponse> {
  const res = await apiFetch(`/api/v1/fundamentals/${encodeURIComponent(symbol)}/refresh`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchConstituents(
  symbol: string,
): Promise<import('../types').ConstituentsResponse> {
  const res = await apiFetch(`/api/v1/fundamentals/${encodeURIComponent(symbol)}/constituents`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchMacroCalendar(params?: {
  start_date?: string;
  end_date?: string;
  symbol?: string;
  symbols?: string[];
  category?: string;
  importance?: string;
  watchlist_only?: boolean;
  tz?: string;
  limit?: number;
}): Promise<import('../types').MacroCalendarResponse> {
  const qs = new URLSearchParams();
  if (params?.start_date) qs.set('start_date', params.start_date);
  if (params?.end_date) qs.set('end_date', params.end_date);
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.symbols && params.symbols.length > 0) qs.set('symbols', params.symbols.join(','));
  if (params?.category) qs.set('category', params.category);
  if (params?.importance) qs.set('importance', params.importance);
  if (params?.watchlist_only) qs.set('watchlist_only', 'true');
  if (params?.tz) qs.set('tz', params.tz);
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`/api/v1/news/calendar${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function refreshMacroCalendar(): Promise<{ status: string; upserted_count: number }> {
  const res = await apiFetch('/api/v1/news/calendar/refresh', { method: 'POST' });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}
