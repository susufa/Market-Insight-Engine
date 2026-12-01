import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClientError, fetchWatchlist } from '../../api';

describe('api client open access & error handling', () => {
  beforeEach(() => {
    vi.stubGlobal('window', {
      dispatchEvent: vi.fn(() => true),
      clearTimeout: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('calls local API endpoints cleanly without Bearer auth headers', async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      expect(headers.get('Authorization')).toBeNull();
      return new Response(
        JSON.stringify({ total: 0, items: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const wl = await fetchWatchlist();
    expect(wl.total).toBe(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('throws structured ApiClientError on 4xx/5xx responses', async () => {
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
