import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiClientError,
  MIE_AUTH_REQUIRED_EVENT,
  appendSseChunk,
  createSseSubscription,
  setRuntimeApiToken,
} from '../client';
import {
  MARKET_SSE_BACKOFF_SCHEDULE_MS,
  hasSharedMarketStream,
  subscribeMarketStream,
  subscribeSharedMarketAlerts,
} from '../market';
import {
  streamAcquisitionTaskEvents,
  subscribeAcquisitionTaskEvents,
} from '../acquisition';
import { subscribeMlTaskEvents } from '../prediction';
import { subscribeSystemLogs } from '../system';

const encoder = new TextEncoder();

function makeChunkStream(chunks: Array<string | Uint8Array>, keepOpen = false): ReadableStream<Uint8Array> {
  return new ReadableStream<Uint8Array>({
    start(controller) {
      for (const c of chunks) {
        controller.enqueue(typeof c === 'string' ? encoder.encode(c) : c);
      }
      if (!keepOpen) controller.close();
    },
  });
}

function makeControlledStream() {
  let ctrl!: ReadableStreamDefaultController<Uint8Array>;
  const stream = new ReadableStream<Uint8Array>({
    start(c) {
      ctrl = c;
    },
  });
  return {
    stream,
    push: (chunk: string | Uint8Array) => ctrl.enqueue(typeof chunk === 'string' ? encoder.encode(chunk) : chunk),
    close: () => ctrl.close(),
  };
}

function makeSseResponse(stream: ReadableStream<Uint8Array> | null, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    body: stream,
    headers: new Headers(),
    text: async () => '',
    json: async () => ({}),
  } as unknown as Response;
}

function makeErrorResponse(status: number, body = 'err', retryAfter?: string): Response {
  const headers = new Headers();
  if (retryAfter !== undefined) headers.set('Retry-After', retryAfter);
  return {
    ok: false,
    status,
    body: null,
    headers,
    text: async () => body,
    json: async () => ({ detail: body }),
  } as unknown as Response;
}

async function flushAsync(ticks = 8): Promise<void> {
  for (let i = 0; i < ticks; i += 1) {
    await Promise.resolve();
  }
}

describe('C09 SSE baseline & shared reader contracts', () => {
  let authEvents: number;
  let visibilityState: 'visible' | 'hidden';
  let visibilityListeners: Set<() => void>;

  beforeEach(() => {
    vi.useFakeTimers();
    vi.spyOn(Math, 'random').mockReturnValue(0.5);
    authEvents = 0;
    visibilityState = 'visible';
    visibilityListeners = new Set();
    setRuntimeApiToken('tok-test');

    vi.stubGlobal('window', {
      setTimeout: globalThis.setTimeout.bind(globalThis),
      clearTimeout: globalThis.clearTimeout.bind(globalThis),
      dispatchEvent: (ev: Event) => {
        if (ev?.type === MIE_AUTH_REQUIRED_EVENT) authEvents += 1;
        return true;
      },
    });
    vi.stubGlobal('document', {
      get visibilityState() {
        return visibilityState;
      },
      addEventListener: (ev: string, fn: () => void) => {
        if (ev === 'visibilitychange') visibilityListeners.add(fn);
      },
      removeEventListener: (ev: string, fn: () => void) => {
        if (ev === 'visibilitychange') visibilityListeners.delete(fn);
      },
    });
  });

  afterEach(() => {
    setRuntimeApiToken(null);
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it('appendSseChunk preserves split CRLF and normalizes standalone CR', () => {
    const step1 = appendSseChunk(false, '', 'event: quote_delta\r');
    expect(step1).toEqual({ buffer: 'event: quote_delta', trailingCr: true });
    const step2 = appendSseChunk(step1.trailingCr, step1.buffer, '\ndata: {"a":1}\r\r\n\n');
    expect(step2).toEqual({ buffer: 'event: quote_delta\ndata: {"a":1}\n\n\n', trailingCr: false });
  });

  it('createSseSubscription handles split CRLF, split UTF-8, comments, multiline data, malformed JSON, trailing fragment', async () => {
    const cjkBytes = encoder.encode('event: msg\ndata: {"text":"你好世界"}\n\n');
    const splitAt = cjkBytes.indexOf(0xe4) + 1;
    const stream = makeChunkStream([
      ': heartbeat\n\n\n\n',
      'event: alpha\r',
      '\ndata: {"k":\n',
      'data: 1}\r\r',
      'data: {bad json}\n\n',
      cjkBytes.slice(0, splitAt),
      cjkBytes.slice(splitAt),
      'data: {"trailing":true}',
    ]);

    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      expect(headers.get('Authorization')).toBe('Bearer tok-test');
      expect(headers.get('Accept')).toBe('text/event-stream');
      return makeSseResponse(stream);
    });
    vi.stubGlobal('fetch', fetchMock);

    const events: Array<[string, unknown, string]> = [];
    const statuses: string[] = [];
    let opened = 0;
    let closed = 0;
    const unsub = createSseSubscription({
      url: '/api/v1/test/stream',
      reconnect: false,
      onOpen: () => {
        opened += 1;
      },
      onClose: () => {
        closed += 1;
      },
      onStatus: (s) => statuses.push(s),
      onEvent: (name, data, raw) => events.push([name, data, raw]),
    });

    await flushAsync(20);
    unsub();

    expect(opened).toBe(1);
    expect(closed).toBe(1);
    expect(statuses).toEqual(['connecting', 'live']);
    expect(events).toEqual([
      ['alpha', { k: 1 }, '{"k":\n1}'],
      ['msg', { text: '你好世界' }, '{"text":"你好世界"}'],
    ]);
  });

  it('createSseSubscription respects pre-aborted signal, 401/403/404 stop, and emits reconnecting immediately on retry', async () => {
    const fetchMock = vi.fn();
    vi.stubGlobal('fetch', fetchMock);
    const preAborted = new AbortController();
    preAborted.abort();
    const unsubPre = createSseSubscription({
      url: '/api/v1/test/stream',
      signal: preAborted.signal,
      onEvent: () => {},
    });
    unsubPre();
    expect(fetchMock).not.toHaveBeenCalled();

    // 401 stops and dispatches auth event
    fetchMock.mockResolvedValueOnce(makeErrorResponse(401, 'unauth'));
    const errors: unknown[] = [];
    const statuses401: string[] = [];
    const unsub401 = createSseSubscription({
      url: '/api/v1/test/stream',
      reconnect: true,
      onStatus: (s) => statuses401.push(s),
      onError: (e) => errors.push(e),
      onEvent: () => {},
    });
    await flushAsync(12);
    await vi.advanceTimersByTimeAsync(10_000);
    unsub401();
    expect(authEvents).toBe(1);
    expect(errors).toHaveLength(1);
    expect(errors[0]).toBeInstanceOf(ApiClientError);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(statuses401).toEqual(['connecting', 'error']);

    // 500 emits error then immediately reconnecting
    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(makeErrorResponse(500, 'boom')).mockResolvedValueOnce(makeErrorResponse(404, 'gone'));
    const statuses500: string[] = [];
    const unsub500 = createSseSubscription({
      url: '/api/v1/test/stream',
      reconnect: true,
      onStatus: (s) => statuses500.push(s),
      onEvent: () => {},
    });
    await flushAsync(12);
    expect(statuses500).toEqual(['connecting', 'error', 'reconnecting']);
    await vi.advanceTimersByTimeAsync(1000);
    await flushAsync(12);
    unsub500();
    expect(statuses500).toEqual(['connecting', 'error', 'reconnecting', 'reconnecting', 'error']);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('market stream parses split CRLF, bare CR, UTF-8, fans out alerts/status, pauses when hidden, and delays reconnecting status until timer', async () => {
    expect([...MARKET_SSE_BACKOFF_SCHEDULE_MS]).toEqual([1000, 2000, 4000, 8000, 30000]);
    const cjk = encoder.encode('event: alert_triggered\ndata: {"symbol":"600519.SH","message":"突破高点"}\n\n');
    const cut = cjk.indexOf(0xe7) + 1;

    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeSseResponse(
          makeChunkStream([
            ': keepalive\n\n',
            'event: quote_delta\r',
            '\ndata: {"quotes":[{"symbol":"600519.SH","last_price":1500}]}\r\r',
            'event: indices_delta\ndata: {"items":[]}\n\n',
            'event: system_status\ndata: {"status":"ok","version":"0.12.7","error_count":0,"ts":"t"}\n\n',
            'event: quote_delta\ndata: {bad}\n\n',
            cjk.slice(0, cut),
            cjk.slice(cut),
            'event: quote_delta\ndata: {"incomplete":',
          ]),
        ),
      )
      .mockResolvedValueOnce(makeErrorResponse(500, 'fail'))
      .mockResolvedValueOnce(makeErrorResponse(403, 'forbidden'));
    vi.stubGlobal('fetch', fetchMock);

    const sharedAlerts: unknown[] = [];
    const sharedStatuses: string[] = [];
    const unsubShared = subscribeSharedMarketAlerts(
      (a) => sharedAlerts.push(a),
      (s) => sharedStatuses.push(s),
    );
    const localStatuses: string[] = [];
    const quotes: unknown[] = [];
    const indices: unknown[] = [];
    const alerts: unknown[] = [];
    const sysStatuses: unknown[] = [];

    const unsub = subscribeMarketStream(
      { symbols: ['600519.SH'], include_indices: true, include_alerts: true, interval_ms: 500 },
      {
        onQuoteDelta: (p) => quotes.push(p),
        onIndicesDelta: (p) => indices.push(p),
        onAlertTriggered: (p) => alerts.push(p),
        onSystemStatus: (p) => sysStatuses.push(p),
        onStatus: (s) => localStatuses.push(s),
      },
    );

    expect(hasSharedMarketStream()).toBe(true);
    await flushAsync(20);
    expect(quotes).toHaveLength(1);
    expect(indices).toHaveLength(1);
    expect(alerts).toEqual([{ symbol: '600519.SH', message: '突破高点' }]);
    expect(sharedAlerts).toEqual(alerts);
    expect(sysStatuses).toEqual([{ status: 'ok', version: '0.12.7', error_count: 0, ts: 't' }]);
    // Market stream does NOT emit 'reconnecting' immediately on EOF before retry timer fires
    expect(localStatuses).toEqual(['connecting', 'live']);

    // Timer fires -> reconnect attempt 2 fails with 500 -> emits 'error' (NOT 'reconnecting' yet)
    await vi.advanceTimersByTimeAsync(1000);
    await flushAsync(15);
    expect(localStatuses).toEqual(['connecting', 'live', 'reconnecting', 'error']);

    // Timer fires -> attempt 3 fails with 403 -> stops permanently
    await vi.advanceTimersByTimeAsync(2000);
    await flushAsync(15);
    expect(localStatuses).toEqual(['connecting', 'live', 'reconnecting', 'error', 'reconnecting', 'error']);
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // Visibility pause/resume does not fire after 403 stop
    visibilityState = 'hidden';
    for (const fn of visibilityListeners) fn();
    expect(fetchMock).toHaveBeenCalledTimes(3);

    unsub();
    unsubShared();
    expect(hasSharedMarketStream()).toBe(false);
    expect(sharedStatuses[0]).toBe('connecting');
  });

  it('market stream dispatches auth event on 401 and pauses/resumes on visibility change', async () => {
    const controlled = makeControlledStream();
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeSseResponse(controlled.stream))
      .mockResolvedValueOnce(makeErrorResponse(401, 'unauthorized'));
    vi.stubGlobal('fetch', fetchMock);

    const statuses: string[] = [];
    const unsub = subscribeMarketStream({}, { onStatus: (s) => statuses.push(s) });
    await flushAsync(12);
    expect(statuses).toEqual(['connecting', 'live']);

    visibilityState = 'hidden';
    for (const fn of visibilityListeners) fn();
    expect(statuses).toEqual(['connecting', 'live', 'paused']);

    visibilityState = 'visible';
    for (const fn of visibilityListeners) fn();
    await flushAsync(12);
    expect(authEvents).toBe(1);
    expect(statuses).toEqual(['connecting', 'live', 'paused', 'connecting', 'error']);
    unsub();
  });

  it('acquisition stream preserves alias, split CRLF, bare CR quirk, terminal stop, NOT_FOUND, 401 no-auth-event, 429 poll backoff', async () => {
    expect(streamAcquisitionTaskEvents).toBe(subscribeAcquisitionTaskEvents);

    // 1. Split CRLF works, UTF-8 split works, terminal stops ignoring second frame in same chunk
    const msg1 = encoder.encode('data: {"task_id":"acq1","status":"RUNNING","current_symbol":"茅台"}\r\n\r');
    const cut = msg1.indexOf(0xe8) + 1;
    const fetchMock = vi.fn().mockResolvedValueOnce(
      makeSseResponse(
        makeChunkStream([
          ': comment\n\n',
          msg1.slice(0, cut),
          msg1.slice(cut),
          '\ndata: {"task_id":"acq1","status":"SUCCESS"}\n\ndata: {"task_id":"acq1","status":"FAILED"}\n\n',
        ]),
      ),
    );
    vi.stubGlobal('fetch', fetchMock);
    const updates: unknown[] = [];
    const unsub1 = subscribeAcquisitionTaskEvents('acq1', (s) => updates.push(s));
    await flushAsync(20);
    await vi.advanceTimersByTimeAsync(10_000);
    unsub1();
    expect(updates).toEqual([
      { task_id: 'acq1', status: 'RUNNING', current_symbol: '茅台' },
      { task_id: 'acq1', status: 'SUCCESS' },
    ]);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 2. Bare CR quirk preserved (not split into two events)
    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(
      makeSseResponse(
        makeChunkStream(['data: {"task_id":"acq2","status":"RUNNING"}\r\rdata: {"task_id":"acq2","status":"SUCCESS"}\n\n']),
      ),
    );
    const bareUpdates: unknown[] = [];
    const unsubBare = subscribeAcquisitionTaskEvents('acq2', (s) => bareUpdates.push(s));
    await flushAsync(15);
    unsubBare();
    expect(bareUpdates).toEqual([]);

    // 3. NOT_FOUND payload -> 404 ApiClientError, no poll
    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(makeSseResponse(makeChunkStream(['data: {"error":"NOT_FOUND"}\n\n'])));
    const nfErrors: unknown[] = [];
    const unsubNf = subscribeAcquisitionTaskEvents('acq3', () => {}, (e) => nfErrors.push(e));
    await flushAsync(15);
    await vi.advanceTimersByTimeAsync(10_000);
    unsubNf();
    expect(nfErrors).toHaveLength(1);
    expect((nfErrors[0] as ApiClientError).status).toBe(404);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 4. 401 does NOT dispatch auth event and stops
    fetchMock.mockReset();
    authEvents = 0;
    fetchMock.mockResolvedValueOnce(makeErrorResponse(401, 'unauth'));
    const err401: unknown[] = [];
    const unsub401 = subscribeAcquisitionTaskEvents('acq4', () => {}, (e) => err401.push(e));
    await flushAsync(12);
    unsub401();
    expect(authEvents).toBe(0);
    expect(err401).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 5. 429 honors Retry-After before fallback poll, then caps at MAX_POLL_ERRORS=6
    fetchMock.mockReset();
    fetchMock
      .mockResolvedValueOnce(makeErrorResponse(429, 'rate limited', '7'))
      .mockResolvedValue(makeErrorResponse(500, 'server err'));
    const pollErrors: unknown[] = [];
    const unsub429 = subscribeAcquisitionTaskEvents('acq5', () => {}, (e) => pollErrors.push(e));
    await flushAsync(12);
    expect(pollErrors).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(6999);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    await flushAsync(12);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (let i = 0; i < 6; i += 1) {
      await vi.advanceTimersByTimeAsync(15_000);
      await flushAsync(12);
    }
    unsub429();
    // 1 SSE call + 6 failed polls = 7 total
    expect(fetchMock).toHaveBeenCalledTimes(7);
  });

  it('acquisition stream falls back to polling on empty body and clears timer on unsubscribe', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeSseResponse(null, 200))
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: new Headers(),
        json: async () => ({
          task_id: 'acq_poll',
          status: 'SUCCESS',
          total_symbols: 2,
          completed_symbols: 2,
          failed_symbols: 0,
        }),
      } as unknown as Response);
    vi.stubGlobal('fetch', fetchMock);
    const updates: Array<{ status: string; progress_percent: number }> = [];
    const unsub = subscribeAcquisitionTaskEvents('acq_poll', (s) =>
      updates.push({ status: s.status, progress_percent: s.progress_percent }),
    );
    await flushAsync(12);
    await vi.advanceTimersByTimeAsync(1500);
    await flushAsync(12);
    unsub();
    expect(updates).toEqual([{ status: 'SUCCESS', progress_percent: 100 }]);
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it('prediction ML stream preserves split-CRLF quirk, terminal abort, NOT_FOUND, 401 no-auth-event, empty-body fetch, and 429 retry', async () => {
    // 1. Split CRLF quirk preserved: chunk 1 ends in \r, chunk 2 starts with \n -> NOT emitted
    const fetchMock = vi.fn().mockResolvedValueOnce(
      makeSseResponse(
        makeChunkStream(['data: {"task_id":"m1","status":"completed"}\r\n\r', '\n']),
      ),
    );
    vi.stubGlobal('fetch', fetchMock);
    const splitUpdates: unknown[] = [];
    const unsubSplit = subscribeMlTaskEvents('m1', (s) => splitUpdates.push(s));
    await flushAsync(20);
    unsubSplit();
    expect(splitUpdates).toEqual([]);

    // 2. Normal CRLF in single chunk works, ignores trailing event after terminal
    fetchMock.mockReset();
    fetchMock.mockResolvedValueOnce(
      makeSseResponse(
        makeChunkStream([
          'data: {"task_id":"m2","status":"completed","progress_pct":100}\r\n\r\ndata: {"task_id":"m2","status":"failed"}\r\n\r\n',
        ]),
      ),
    );
    const okUpdates: unknown[] = [];
    const unsubOk = subscribeMlTaskEvents('m2', (s) => okUpdates.push(s));
    await flushAsync(20);
    await vi.advanceTimersByTimeAsync(10_000);
    unsubOk();
    expect(okUpdates).toEqual([{ task_id: 'm2', status: 'completed', progress_pct: 100 }]);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 3. Empty body fetches task directly and stops on terminal
    fetchMock.mockReset();
    fetchMock
      .mockResolvedValueOnce(makeSseResponse(null, 200))
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        headers: new Headers(),
        json: async () => ({ task_id: 'm3', status: 'cancelled' }),
      } as unknown as Response);
    const emptyUpdates: unknown[] = [];
    const unsubEmpty = subscribeMlTaskEvents('m3', (s) => emptyUpdates.push(s));
    await flushAsync(15);
    unsubEmpty();
    expect(emptyUpdates).toEqual([{ task_id: 'm3', status: 'cancelled' }]);

    // 4. 401 does NOT dispatch auth event, stops
    fetchMock.mockReset();
    authEvents = 0;
    fetchMock.mockResolvedValueOnce(makeErrorResponse(401, 'unauth'));
    const err401: unknown[] = [];
    const unsub401 = subscribeMlTaskEvents('m4', () => {}, (e) => err401.push(e));
    await flushAsync(12);
    unsub401();
    expect(authEvents).toBe(0);
    expect(err401).toHaveLength(1);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    // 5. 429 clamps Retry-After to [1000, 15000] and stops after MAX_RETRIES=6
    fetchMock.mockReset();
    fetchMock
      .mockResolvedValueOnce(makeErrorResponse(429, 'slow', '30'))
      .mockResolvedValue(makeErrorResponse(500, 'err'));
    const unsub429 = subscribeMlTaskEvents('m5', () => {}, () => {});
    await flushAsync(12);
    await vi.advanceTimersByTimeAsync(14_999);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    await flushAsync(12);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    for (let i = 0; i < 8; i += 1) {
      await vi.advanceTimersByTimeAsync(15_000);
      await flushAsync(12);
    }
    unsub429();
    // 1 initial + 6 retries = 7 total
    expect(fetchMock).toHaveBeenCalledTimes(7);
  });

  it('system logs stream preserves split CRLF, bare CR quirk, entry filter, 401 no-auth-event, 429 backoff, and max 8 retries', async () => {
    const cjk = encoder.encode('data: {"id":1,"message":"启动成功"}\r\n\r');
    const cut = cjk.indexOf(0xe5) + 1;
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeSseResponse(
          makeChunkStream([
            cjk.slice(0, cut),
            cjk.slice(cut),
            '\ndata: {"id":"bad","message":"skip"}\n\ndata: {"id":2}\n\ndata: {bad}\n\n',
            'data: {"id":3,"message":"a"}\r\rdata: {"id":4,"message":"b"}\n\n',
          ]),
        ),
      )
      .mockResolvedValueOnce(makeErrorResponse(429, 'slow', '6'))
      .mockResolvedValue(makeErrorResponse(500, 'err'));
    vi.stubGlobal('fetch', fetchMock);

    const entries: unknown[] = [];
    const statuses: string[] = [];
    const unsub = subscribeSystemLogs(
      { level: 'INFO', module: 'api', q: 'k', tail: 50 },
      (e) => entries.push(e),
      (s) => statuses.push(s),
    );
    await flushAsync(20);
    expect(entries).toEqual([{ id: 1, message: '启动成功' }]);
    expect(statuses).toEqual(['connecting', 'live']);

    // EOF triggers retry 1 (1000ms) -> 429 forces 6000ms before retry 2
    await vi.advanceTimersByTimeAsync(1000);
    await flushAsync(15);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(5999);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    await vi.advanceTimersByTimeAsync(1);
    await flushAsync(15);
    expect(fetchMock).toHaveBeenCalledTimes(3);

    // Exhaust up to MAX_LOG_RETRIES=8 (total calls: initial + 8 retries = 9)
    for (let i = 0; i < 10; i += 1) {
      await vi.advanceTimersByTimeAsync(15_000);
      await flushAsync(12);
    }
    unsub();
    expect(fetchMock).toHaveBeenCalledTimes(9);
    expect(statuses[statuses.length - 1]).toBe('error');

    // 401 does NOT dispatch auth event and stops
    fetchMock.mockReset();
    authEvents = 0;
    fetchMock.mockResolvedValueOnce(makeErrorResponse(401, 'unauth'));
    const s401: string[] = [];
    const unsub401 = subscribeSystemLogs({}, () => {}, (s) => s401.push(s));
    await flushAsync(12);
    unsub401();
    expect(authEvents).toBe(0);
    expect(s401).toEqual(['connecting', 'error']);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('unsubscribe aborts fetch signal and prevents late events across endpoints (real AbortSignal)', async () => {
    const c1 = makeControlledStream();
    let seenSignal: AbortSignal | undefined;
    const fetchMock = vi.fn().mockImplementationOnce(async (_url: string, init?: RequestInit) => {
      seenSignal = init?.signal ?? undefined;
      seenSignal?.addEventListener('abort', () => {
        try {
          c1.close();
        } catch {
          /* already closed */
        }
      });
      return makeSseResponse(c1.stream);
    });
    vi.stubGlobal('fetch', fetchMock);
    const seen: unknown[] = [];
    const unsub = createSseSubscription({
      url: '/api/v1/test/stream',
      onEvent: (_n, d) => seen.push(d),
    });
    await flushAsync(10);
    unsub();
    expect(seenSignal?.aborted).toBe(true);
    await flushAsync(10);
    expect(seen).toEqual([]);
  });

  it('readSseStream ignores a late chunk resolved after unsubscribe even without signal cancel', async () => {
    const c1 = makeControlledStream();
    const fetchMock = vi.fn().mockResolvedValueOnce(makeSseResponse(c1.stream));
    vi.stubGlobal('fetch', fetchMock);
    const seen: unknown[] = [];
    const unsub = createSseSubscription({
      url: '/api/v1/test/stream',
      onEvent: (_n, d) => seen.push(d),
    });
    await flushAsync(10);
    unsub();
    c1.push('data: {"late":true}\n\n');
    await flushAsync(10);
    expect(seen).toEqual([]);
  });
});
