import {
  Timeframe,
  ProviderConfigPublicView,
  ProviderConfigUpdatePayload,
  ProviderTestRequest,
  ProviderTestResult,
  SystemOverview,
  SystemLogEntry,
  SystemLogsResponse,
  ListingRegion,
  SecurityRegisterResponse,
} from '../types';
import {
  ApiClientError,
  apiFetch,
  throwApiError,
  getRuntimeApiToken,
  MARKET_BASE,
  ACQUISITION_BASE,
  ALERTS_BASE,
  SYSTEM_BASE,
} from './client';

export interface AuthStatus {
  auth_required: boolean;
  read_auth_required: boolean;
  authenticated: boolean;
}

export async function fetchAuthStatus(): Promise<AuthStatus | null> {
  try {
    const headers = new Headers();
    if (getRuntimeApiToken()) {
      headers.set('Authorization', `Bearer ${getRuntimeApiToken()}`);
    }
    const res = await fetch(SYSTEM_BASE + '/auth-status', {
      headers,
      credentials: 'same-origin',
    });
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function createAuthSession(token: string): Promise<{
  authenticated: boolean;
  auth_required: boolean;
  session_ttl_seconds: number;
}> {
  const res = await apiFetch(
    SYSTEM_BASE + '/auth/session',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    },
    { suppressAuthEvent: true },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function clearAuthSession(): Promise<void> {
  const res = await apiFetch(
    SYSTEM_BASE + '/auth/session',
    { method: 'DELETE' },
    { suppressAuthEvent: true },
  );
  if (!res.ok) await throwApiError(res);
}

export interface QuickCheckResponse {
  status: 'ok' | 'degraded';
  checked_at_utc: string;
  version: string;
  step: string;
  proxy: {
    configured: boolean;
    status: string;
    host?: string;
    port?: number;
    error?: string;
  };
  providers: {
    open_breakers: string[];
    eastmoney_cooldown_active: boolean;
    eastmoney_cooldown_seconds: number;
    items: Array<{
      provider_id: string;
      enabled: boolean;
      configured: boolean;
      circuit_state: 'closed' | 'open' | 'half_open';
      cooldown_remaining_seconds: number;
      consecutive_failures: number;
    }>;
  };
  coverage: {
    securities_count: number;
    covered_symbols: number;
    watchlist_count: number;
    region_counts: Record<string, number>;
  };
}

export async function fetchQuickCheck(): Promise<QuickCheckResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/diagnostics/quick-check`, {}, { suppressAuthEvent: true });
  if (!res.ok) await throwApiError(res);
  return await res.json();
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

export async function fetchSecurityRegionCounts(): Promise<import('../types').RegionCountsResponse | null> {
  try {
    const res = await apiFetch(`${MARKET_BASE}/securities/counts`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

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

export async function fetchSystemInfo(): Promise<import('../types').SystemInfoResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/info`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchSystemOverview(): Promise<SystemOverview> {
  const res = await apiFetch(`${SYSTEM_BASE}/overview`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function compactStorage(
  force = false,
): Promise<import('../types').StorageCompactResponse> {
  const qs = force ? '?force=true' : '';
  const res = await apiFetch(`${SYSTEM_BASE}/storage/compact${qs}`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function clearSystemCache(): Promise<import('../types').CacheClearResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/cache/clear`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchStorageStats(): Promise<import('../types').StorageStatsResponse | null> {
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
): Promise<import('../types').IntradayPruneResponse> {
  const qs = dryRun ? '?dry_run=true' : '';
  const res = await apiFetch(`/api/v1/storage/intraday/prune${qs}`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchIntradayBars(
  payload: {
    symbol: string;
    timeframe: Timeframe;
    days?: number;
    force_refresh?: boolean;
  },
  signal?: AbortSignal,
): Promise<import('../types').IntradayFetchResponse> {
  const res = await apiFetch(`${MARKET_BASE}/intraday/fetch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
    signal,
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
  const MAX_LOG_RETRIES = 8;
  let forcedDelayMs = 0;

  const connect = async () => {
    if (stopped || controller.signal.aborted) return;
    forcedDelayMs = 0;
    onStatus?.(attempt === 0 ? 'connecting' : 'reconnecting');

    const qs = new URLSearchParams();
    if (params.level && params.level !== 'ALL') qs.set('level', params.level);
    if (params.module && params.module !== 'all') qs.set('module', params.module);
    if (params.q) qs.set('q', params.q);
    qs.set('tail', String(params.tail ?? 120));

    try {
      const headers = new Headers({ Accept: 'text/event-stream' });
      if (getRuntimeApiToken()) {
        headers.set('Authorization', `Bearer ${getRuntimeApiToken()}`);
      }
      const res = await fetch(`${SYSTEM_BASE}/logs/stream?${qs.toString()}`, {
        method: 'GET',
        headers,
        credentials: 'same-origin',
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
      if (
        err instanceof ApiClientError &&
        (err.status === 401 || err.status === 403 || err.status === 404)
      ) {
        stopped = true;
        return;
      }
      if (err instanceof ApiClientError && err.status === 429) {
        forcedDelayMs = Math.max(5000, (err.retryAfterSeconds ?? 5) * 1000);
      }
    }

    if (!stopped && !controller.signal.aborted) {
      attempt += 1;
      if (attempt > MAX_LOG_RETRIES) {
        stopped = true;
        onStatus?.('error');
        return;
      }
      const backoffMs = Math.min(10000, 1000 * Math.pow(2, Math.min(attempt - 1, 4)));
      const delayMs = forcedDelayMs > 0 ? forcedDelayMs : backoffMs;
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

export async function fetchProvidersHealth(): Promise<import('../types').ProviderHealthResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/providers/health`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function resetProviderCircuit(
  providerId: string,
): Promise<import('../types').ProviderHealthItem> {
  const res = await apiFetch(
    `${SYSTEM_BASE}/providers/${encodeURIComponent(providerId)}/reset-circuit`,
    { method: 'POST' },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateProvidersRouting(
  marketRouting: Record<string, string[]>,
): Promise<import('../types').ProviderRoutingResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/providers/routing`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ market_routing: marketRouting }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchAlertRules(
  symbol?: string,
  enabledOnly = false,
): Promise<import('../types').AlertRulesResponse> {
  const qs = new URLSearchParams();
  if (symbol) qs.set('symbol', symbol);
  if (enabledOnly) qs.set('enabled_only', 'true');
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${ALERTS_BASE}/rules${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function createAlertRule(payload: {
  symbol: string;
  rule_type: import('../types').AlertRuleType;
  params: Record<string, unknown>;
  enabled?: boolean;
  cooldown_minutes?: number;
  desktop_notify?: boolean;
  note?: string;
}): Promise<import('../types').AlertRuleItem> {
  const res = await apiFetch(`${ALERTS_BASE}/rules`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateAlertRule(
  ruleId: string,
  payload: {
    enabled?: boolean;
    params?: Record<string, unknown>;
    cooldown_minutes?: number;
    desktop_notify?: boolean;
    note?: string;
  },
): Promise<import('../types').AlertRuleItem> {
  const res = await apiFetch(`${ALERTS_BASE}/rules/${encodeURIComponent(ruleId)}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function deleteAlertRule(ruleId: string): Promise<{ ok: boolean }> {
  const res = await apiFetch(`${ALERTS_BASE}/rules/${encodeURIComponent(ruleId)}`, {
    method: 'DELETE',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchAlertEvents(params?: {
  unread_only?: boolean;
  symbol?: string;
  limit?: number;
  offset?: number;
}): Promise<import('../types').AlertEventsResponse> {
  const qs = new URLSearchParams();
  if (params?.unread_only) qs.set('unread_only', 'true');
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  if (params?.offset !== undefined) qs.set('offset', String(params.offset));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${ALERTS_BASE}/events${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function markAlertEventRead(
  eventId: string,
): Promise<{ ok: boolean; unread_count: number }> {
  const res = await apiFetch(`${ALERTS_BASE}/events/${encodeURIComponent(eventId)}/read`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function markAllAlertEventsRead(): Promise<{
  ok: boolean;
  updated_count: number;
  unread_count: number;
}> {
  const res = await apiFetch(`${ALERTS_BASE}/events/read-all`, { method: 'POST' });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function evaluateAlertRules(
  symbols?: string[],
): Promise<{ evaluated: boolean; triggered_count: number }> {
  const res = await apiFetch(`${ALERTS_BASE}/evaluate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ symbols: symbols ?? null }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export interface AlertWebhookSettings {
  enabled: boolean;
  channel: 'dingtalk' | 'feishu' | 'telegram' | 'bark';
  has_url: boolean;
  url_preview: string;
  has_secret: boolean;
  secret_preview: string;
  chat_id: string;
  updated_at?: string | null;
}

export async function fetchAlertWebhookSettings(): Promise<AlertWebhookSettings> {
  const res = await apiFetch(`${ALERTS_BASE}/webhook`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateAlertWebhookSettings(payload: {
  enabled?: boolean;
  channel?: string;
  url?: string;
  secret?: string;
  chat_id?: string;
}): Promise<AlertWebhookSettings> {
  const res = await apiFetch(`${ALERTS_BASE}/webhook`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function testAlertWebhookSettings(): Promise<{
  sent: boolean;
  channel?: string;
  status_code?: number;
  error?: string;
  skipped?: string;
}> {
  const res = await apiFetch(`${ALERTS_BASE}/webhook/test`, { method: 'POST' });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchSecurityStatus(): Promise<import('../types').SecurityStatusResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/security/status`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function toggleReadOnlyMode(payload: {
  enabled: boolean;
  pin?: string;
}): Promise<import('../types').SecurityStatusResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/security/read-only`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function updateSecurityPin(payload: {
  current_pin?: string;
  new_pin?: string;
}): Promise<{ ok: boolean; pin_enabled: boolean }> {
  const res = await apiFetch(`${SYSTEM_BASE}/security/pin`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function verifySecurityPin(pin: string): Promise<{ ok: boolean; pin_enabled: boolean }> {
  const res = await apiFetch(`${SYSTEM_BASE}/security/pin/verify`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ pin }),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchAuditLogs(params?: {
  action?: string;
  status?: string;
  target?: string;
  limit?: number;
  offset?: number;
}): Promise<import('../types').AuditLogsResponse> {
  const qs = new URLSearchParams();
  if (params?.action) qs.set('action', params.action);
  if (params?.status) qs.set('status', params.status);
  if (params?.target) qs.set('target', params.target);
  if (params?.limit !== undefined) qs.set('limit', String(params.limit));
  if (params?.offset !== undefined) qs.set('offset', String(params.offset));
  const suffix = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${SYSTEM_BASE}/audit-logs${suffix}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function exportAuditLogs(fmt: 'csv' | 'json'): Promise<Blob> {
  const res = await apiFetch(`${SYSTEM_BASE}/audit-logs/export?format=${fmt}`);
  if (!res.ok) await throwApiError(res);
  return await res.blob();
}

export async function fetchSystemMetrics(): Promise<import('../types').SystemMetricsSnapshot> {
  const res = await apiFetch(`${SYSTEM_BASE}/metrics`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function exportDiagnosticsBundle(): Promise<{ blob: Blob; filename: string }> {
  const res = await apiFetch(`${SYSTEM_BASE}/diagnostics/export`);
  if (!res.ok) await throwApiError(res);
  const disp = res.headers.get('content-disposition') || '';
  const match = /filename="?([^";]+)"?/i.exec(disp);
  const filename = match?.[1] || `mie_diagnostics.json`;
  const blob = await res.blob();
  return { blob, filename };
}
