import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ApiClientError,
  addWatchlistItem,
  clearApiToken,
  fetchWatchlist,
  getApiToken,
  setApiToken,
} from '../../api';

describe('api client auth & error handling', () => {
  const sessionStore = new Map<string, string>();
  const localSetSpy = vi.fn();
  const dispatchedEvents: CustomEvent[] = [];

  beforeEach(() => {
    sessionStore.clear();
    dispatchedEvents.length = 0;

    vi.stubGlobal('sessionStorage', {
      getItem: vi.fn((k: string) => sessionStore.get(k) ?? null),
      setItem: vi.fn((k: string, v: string) => {
        sessionStore.set(k, v);
      }),
      removeItem: vi.fn((k: string) => {
        sessionStore.delete(k);
      }),
    });
    vi.stubGlobal('localStorage', {
      setItem: localSetSpy,
      getItem: vi.fn(() => null),
      removeItem: vi.fn(),
    });
    vi.stubGlobal('window', {
      dispatchEvent: vi.fn((evt: CustomEvent) => {
        dispatchedEvents.push(evt);
        return true;
      }),
      clearTimeout: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('stores API token strictly in sessionStorage and injects Bearer header', async () => {
    setApiToken('  secret-bearer-token  ');
    expect(getApiToken()).toBe('secret-bearer-token');
    expect(localSetSpy).not.toHaveBeenCalled();

    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      expect(headers.get('Authorization')).toBe('Bearer secret-bearer-token');
      return new Response(
        JSON.stringify({ total: 0, items: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const wl = await fetchWatchlist();
    expect(wl.total).toBe(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);

    clearApiToken();
    expect(getApiToken()).toBe('');
  });

  it('dispatches mie:auth-required on 401 and throws structured ApiClientError on 4xx/5xx', async () => {
    setApiToken('expired-token');

    const unauthMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          code: 'AUTH_INVALID_TOKEN',
          detail: 'Token rejected',
          meta: {},
          request_id: 'req-401-xyz',
        }),
        { status: 401, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', unauthMock);

    await expect(addWatchlistItem('600519.SH')).rejects.toMatchObject({
      name: 'ApiClientError',
      status: 401,
      code: 'AUTH_INVALID_TOKEN',
      requestId: 'req-401-xyz',
    });
    expect(dispatchedEvents).toHaveLength(1);
    expect(dispatchedEvents[0].type).toBe('mie:auth-required');

    const serverErrMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          code: 'NO_LOCAL_DATA',
          detail: 'Missing local parquet',
          meta: { symbol: '600519.SH' },
          request_id: 'req-404-abc',
        }),
        { status: 404, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', serverErrMock);

    try {
      await fetchWatchlist();
      expect.unreachable('Expected ApiClientError');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiClientError);
      const apiErr = err as ApiClientError;
      expect(apiErr.status).toBe(404);
      expect(apiErr.code).toBe('NO_LOCAL_DATA');
      expect(apiErr.meta).toEqual({ symbol: '600519.SH' });
      expect(apiErr.requestId).toBe('req-404-abc');
    }
  });
});
