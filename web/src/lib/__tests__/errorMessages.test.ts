import { describe, expect, it } from 'vitest';
import { ApiClientError, buildApiClientError, parseApiError } from '../errorMessages';

describe('errorMessages.parseApiError', () => {
  it('maps AUTH_REQUIRED and AUTH_LOCKED with safe localized actions', () => {
    const authErr = parseApiError({
      code: 'AUTH_REQUIRED',
      detail: 'Traceback (most recent call last): raw secret path C:\\secret\\token',
      request_id: 'req-auth-1',
    });
    expect(authErr.code).toBe('AUTH_REQUIRED');
    expect(authErr.actionKind).toBe('open_auth');
    expect(authErr.title).toContain('认证');
    expect(authErr.message).not.toContain('Traceback');
    expect(authErr.requestId).toBe('req-auth-1');

    const lockedErr = parseApiError({
      code: 'AUTH_LOCKED',
      detail: 'Locked out',
      meta: { retry_after: 42 },
    });
    expect(lockedErr.code).toBe('AUTH_LOCKED');
    expect(lockedErr.actionKind).toBe('wait_retry');
    expect(lockedErr.retryAfterSeconds).toBe(42);
    expect(lockedErr.message).toContain('42 秒');
  });

  it('interpolates meta.retry_after and meta.symbol cleanly', () => {
    const rateLimited = parseApiError({
      code: 'DATA_SOURCE_RATE_LIMITED',
      detail: 'HTTP 429 from upstream',
      meta: { source_id: 'akshare', retry_after: 15 },
    });
    expect(rateLimited.actionKind).toBe('wait_retry');
    expect(rateLimited.retryAfterSeconds).toBe(15);
    expect(rateLimited.message).toContain('akshare');
    expect(rateLimited.message).toContain('15 秒');

    const noData = parseApiError({
      code: 'NO_LOCAL_DATA',
      detail: 'Not found locally',
      meta: { symbol: '600519.SH' },
    });
    expect(noData.actionKind).toBe('open_update');
    expect(noData.message).toContain('600519.SH');
  });

  it('maps DATA_SOURCE_SSL_ERROR and PREDICTION_POOL_EXHAUSTED', () => {
    const sslErr = parseApiError({
      code: 'DATA_SOURCE_SSL_ERROR',
      detail: 'SSL: CERTIFICATE_VERIFY_FAILED',
    });
    expect(sslErr.actionKind).toBe('open_provider_settings');
    expect(sslErr.title).toContain('SSL');

    const poolErr = parseApiError({
      code: 'PREDICTION_POOL_EXHAUSTED',
      detail: 'Worker pool saturated',
      meta: { retry_after: 8 },
    });
    expect(poolErr.actionKind).toBe('retry');
    expect(poolErr.retryAfterSeconds).toBe(8);
  });

  it('maps NETWORK_ERROR and unknown errors without leaking raw stack traces', () => {
    const netErr = parseApiError(new TypeError('Failed to fetch'));
    expect(netErr.code).toBe('NETWORK_ERROR');
    expect(netErr.actionKind).toBe('retry');
    expect(netErr.message).not.toContain('Failed to fetch');

    const built = buildApiClientError(
      500,
      'Traceback (most recent call last): File "/app/secret.py", line 99',
    );
    expect(built).toBeInstanceOf(ApiClientError);
    expect(built.detail).toContain('[path]');
    expect(built.message).not.toContain('Traceback');
    expect(built.message).not.toContain('/app/secret.py');

    const unknown = parseApiError({ code: 'UNKNOWN_X', detail: 'File "/etc/passwd" line 12' });
    expect(unknown.code).toBe('UNKNOWN_X');
    expect(unknown.title.length).toBeGreaterThan(0);
    expect(unknown.message).not.toContain('/etc/passwd');
  });
});
