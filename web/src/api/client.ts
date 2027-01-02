import { ApiClientError, buildApiClientError } from '../lib/errorMessages';

export { ApiClientError };

export const MARKET_BASE = '/api/v1/market';
export const ANALYSIS_BASE = '/api/v1/analysis';
export const PREDICTION_BASE = '/api/v1/prediction';
export const ACQUISITION_BASE = '/api/v1/acquisition';
export const SYSTEM_BASE = '/api/v1/system';
export const ML_BASE = '/api/v1/ml';
export const NEWS_BASE = '/api/v1/news';
export const LLM_BASE = '/api/v1/llm';
export const PORTFOLIO_BASE = '/api/v1/portfolio';
export const ALERTS_BASE = '/api/v1/alerts';

export const MIE_AUTH_REQUIRED_EVENT = 'mie:auth-required';

let runtimeApiToken: string | null = null;

/** Store API token in JS memory only (never localStorage/sessionStorage). */
export function setRuntimeApiToken(token: string | null | undefined): void {
  const clean = typeof token === 'string' ? token.trim() : '';
  runtimeApiToken = clean || null;
}

export function getRuntimeApiToken(): string | null {
  return runtimeApiToken;
}

export async function throwApiError(res: Response): Promise<never> {
  let rawText = '';
  try {
    rawText = await res.text();
  } catch {
    rawText = '';
  }
  const retryAfterHeader = res.headers?.get?.('Retry-After') ?? null;
  throw buildApiClientError(res.status, rawText, retryAfterHeader);
}

export async function apiFetch(
  input: string,
  init: RequestInit = {},
  options: { suppressAuthEvent?: boolean } = {},
): Promise<Response> {
  const headers = new Headers(init.headers);
  if (runtimeApiToken && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${runtimeApiToken}`);
  }
  const res = await fetch(input, {
    ...init,
    headers,
    credentials: init.credentials ?? 'same-origin',
  });
  if (
    res.status === 401 &&
    !options.suppressAuthEvent &&
    typeof window !== 'undefined' &&
    typeof window.dispatchEvent === 'function'
  ) {
    window.dispatchEvent(new CustomEvent(MIE_AUTH_REQUIRED_EVENT));
  }
  return res;
}

export function buildQuery(
  params: Record<string, string | number | boolean | null | undefined>,
): string {
  const qs = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') {
      qs.set(k, String(v));
    }
  }
  const s = qs.toString();
  return s ? `?${s}` : '';
}

export async function requestJson<T>(
  url: string,
  init: RequestInit = {},
  options: { suppressAuthEvent?: boolean } = {},
): Promise<T> {
  const res = await apiFetch(url, init, options);
  if (!res.ok) await throwApiError(res);
  return (await res.json()) as T;
}

export async function postJson<T>(url: string, body?: unknown, init: RequestInit = {}): Promise<T> {
  return requestJson<T>(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(init.headers as Record<string, string> | undefined) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    ...init,
  });
}

export async function putJson<T>(url: string, body?: unknown, init: RequestInit = {}): Promise<T> {
  return requestJson<T>(url, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ...(init.headers as Record<string, string> | undefined) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    ...init,
  });
}

export async function patchJson<T>(url: string, body?: unknown, init: RequestInit = {}): Promise<T> {
  return requestJson<T>(url, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json', ...(init.headers as Record<string, string> | undefined) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
    ...init,
  });
}

export async function deleteJson<T>(url: string, init: RequestInit = {}): Promise<T> {
  return requestJson<T>(url, { method: 'DELETE', ...init });
}

export const SSE_BACKOFF_SCHEDULE_MS = [1000, 2000, 4000, 8000, 30000] as const;

export interface SseSubscriptionOptions<T = unknown> {
  url: string;
  signal?: AbortSignal;
  suppressAuthEvent?: boolean;
  reconnect?: boolean;
  pauseWhenHidden?: boolean;
  emitReconnectOnSchedule?: boolean;
  onEvent: (eventName: string, data: T, raw: string) => void;
  onOpen?: () => void;
  onError?: (err: unknown) => void;
  onClose?: () => void;
  onStatus?: (state: 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error') => void;
}

export function isTerminalSseError(err: unknown): boolean {
  return (
    err instanceof ApiClientError &&
    (err.status === 401 || err.status === 403 || err.status === 404)
  );
}

/**
 * Shared fetch()-body SSE frame reader.
 * `crlfMode` preserves endpoint-specific CRLF quirks until any protocol fix is approved:
 * - `'buffered'` (default): buffers trailing CR across chunks and normalizes bare CR.
 * - `'buffer-crlf'`: joins chunk before replacing `\r\n` (handles split CRLF, keeps bare CR).
 * - `'chunk-crlf'`: replaces `\r\n` per chunk before appending (legacy `prediction.ts` quirk).
 */
export async function readSseStream(
  body: ReadableStream<Uint8Array>,
  options: {
    signal: AbortSignal;
    isStopped?: () => boolean;
    onChunk?: () => void;
    crlfMode?: 'buffered' | 'buffer-crlf' | 'chunk-crlf';
    onEvent: (eventName: string, parsed: unknown, raw: string) => boolean | void;
  },
): Promise<boolean> {
  if (options.isStopped?.() || options.signal.aborted) return false;
  const reader = body.getReader();
  const decoder = new TextDecoder('utf-8');
  const crlfMode = options.crlfMode ?? 'buffered';
  let buffer = '';
  let trailingCr = false;
  let reachedEarly = false;

  try {
    while (!options.isStopped?.() && !options.signal.aborted) {
      const { done, value } = await reader.read();
      if (done || options.isStopped?.() || options.signal.aborted) break;
      options.onChunk?.();
      const decoded = decoder.decode(value, { stream: true });
      if (crlfMode === 'buffered') {
        const next = appendSseChunk(trailingCr, buffer, decoded);
        buffer = next.buffer;
        trailingCr = next.trailingCr;
      } else if (crlfMode === 'buffer-crlf') {
        buffer = (buffer + decoded).replace(/\r\n/g, '\n');
      } else {
        buffer += decoded.replace(/\r\n/g, '\n');
      }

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
        const raw = dataLines.join('\n');
        let parsed: unknown;
        try {
          parsed = JSON.parse(raw);
        } catch {
          continue;
        }
        if (options.onEvent(eventName, parsed, raw) === true) {
          reachedEarly = true;
          return true;
        }
      }
    }
    return false;
  } finally {
    if (reachedEarly || options.isStopped?.() || options.signal.aborted) {
      void reader.cancel().catch(() => {});
    }
    try {
      reader.releaseLock();
    } catch {
      // ignore already-released reader locks
    }
  }
}

/** Normalize CRLF across chunk boundaries without dropping a split `\r` + `\n`. */
export function appendSseChunk(
  prevTrailingCr: boolean,
  prevBuffer: string,
  chunk: string,
): { buffer: string; trailingCr: boolean } {
  const combined = prevTrailingCr ? `\r${chunk}` : chunk;
  const endsWithCr = combined.endsWith('\r');
  const slice = endsWithCr ? combined.slice(0, -1) : combined;
  return {
    buffer: prevBuffer + slice.replace(/\r\n/g, '\n').replace(/\r/g, '\n'),
    trailingCr: endsWithCr,
  };
}

/**
 * Compute exponential backoff delay with +/- 20% jitter to avoid reconnect storms.
 */
export function computeSseBackoffMs(attempt: number): number {
  const idx = Math.min(Math.max(0, attempt), SSE_BACKOFF_SCHEDULE_MS.length - 1);
  const base = SSE_BACKOFF_SCHEDULE_MS[idx];
  const jitter = 0.8 + Math.random() * 0.4;
  return Math.max(250, Math.round(base * jitter));
}

/**
 * Unified fetch()-based SSE reader shared across API modules.
 * Uses `apiFetch` so `Authorization: Bearer` and `credentials: 'same-origin'`
 * are always applied consistently (never `X-MIE-Token` or query-string tokens).
 */
export function createSseSubscription<T = unknown>(
  options: SseSubscriptionOptions<T>,
): () => void {
  let controller: AbortController | null = null;
  let stopped = false;
  let retryTimer = 0;
  let stableTimer = 0;
  let attempt = 0;
  const externalSignal = options.signal;
  const shouldReconnect = Boolean(options.reconnect);
  const shouldPauseHidden = Boolean(options.pauseWhenHidden);

  const isHidden = () =>
    shouldPauseHidden &&
    typeof document !== 'undefined' &&
    document.visibilityState === 'hidden';

  const cleanupAttempt = () => {
    window.clearTimeout(retryTimer);
    window.clearTimeout(stableTimer);
    retryTimer = 0;
    stableTimer = 0;
    if (controller) {
      controller.abort();
      controller = null;
    }
  };

  const onExternalAbort = () => {
    stopped = true;
    cleanupAttempt();
  };
  if (externalSignal) {
    if (externalSignal.aborted) {
      return () => {};
    }
    externalSignal.addEventListener('abort', onExternalAbort, { once: true });
  }

  const scheduleReconnect = () => {
    if (stopped || !shouldReconnect || isHidden()) return;
    const delayMs = computeSseBackoffMs(attempt);
    attempt += 1;
    if (options.emitReconnectOnSchedule !== false) {
      options.onStatus?.('reconnecting');
    }
    retryTimer = window.setTimeout(() => {
      void connect();
    }, delayMs);
  };

  const connect = async () => {
    if (stopped) return;
    if (isHidden()) {
      options.onStatus?.('paused');
      return;
    }
    cleanupAttempt();
    const localController = new AbortController();
    controller = localController;
    options.onStatus?.(attempt === 0 ? 'connecting' : 'reconnecting');

    let receivedEvent = false;
    try {
      const res = await apiFetch(
        options.url,
        {
          method: 'GET',
          headers: { Accept: 'text/event-stream' },
          signal: localController.signal,
        },
        { suppressAuthEvent: options.suppressAuthEvent },
      );
      if (!res.ok || !res.body) {
        await throwApiError(res);
        return;
      }
      options.onOpen?.();
      options.onStatus?.('live');
      // Only reset backoff after a valid event arrives OR connection stays stable >= 3s.
      const localStableTimer = window.setTimeout(() => {
        if (!stopped && controller === localController && !localController.signal.aborted) {
          attempt = 0;
        }
      }, 3000);
      stableTimer = localStableTimer;

      await readSseStream(res.body, {
        signal: localController.signal,
        isStopped: () => stopped,
        onEvent: (eventName, parsed, raw) => {
          receivedEvent = true;
          attempt = 0;
          options.onEvent(eventName, parsed as T, raw);
        },
      });
      if (!stopped && !localController.signal.aborted) {
        options.onClose?.();
        if (shouldReconnect) {
          if (!receivedEvent) {
            window.clearTimeout(localStableTimer);
            if (stableTimer === localStableTimer) stableTimer = 0;
          }
          scheduleReconnect();
        }
      }
    } catch (err) {
      if (stopped || localController.signal.aborted) return;
      options.onStatus?.('error');
      options.onError?.(err);
      if (isTerminalSseError(err)) {
        stopped = true;
        return;
      }
      scheduleReconnect();
    } finally {
      if (controller === localController) {
        window.clearTimeout(stableTimer);
        stableTimer = 0;
      }
    }
  };

  const handleVisibility = () => {
    if (stopped || !shouldPauseHidden) return;
    if (isHidden()) {
      cleanupAttempt();
      options.onStatus?.('paused');
    } else {
      attempt = 0;
      void connect();
    }
  };

  if (shouldPauseHidden && typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', handleVisibility);
  }
  void connect();

  return () => {
    stopped = true;
    if (shouldPauseHidden && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', handleVisibility);
    }
    if (externalSignal) {
      externalSignal.removeEventListener('abort', onExternalAbort);
    }
    cleanupAttempt();
  };
}
