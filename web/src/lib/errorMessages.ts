import { getStoredLocale, translate } from '../i18n/I18nContext';
import type { Locale, TranslationKey } from '../i18n/types';
import type { BackendErrorPayload } from '../types';

export type ErrorActionKind =
  | 'open_update'
  | 'open_provider_settings'
  | 'retry'
  | 'wait_retry'
  | 'none';

export interface FriendlyError {
  code: string;
  title: string;
  message: string;
  hint?: string;
  actionKind: ErrorActionKind;
  actionLabel?: string;
  retryAfterSeconds?: number;
  requestId?: string;
}

export class ApiClientError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;
  readonly meta: Record<string, unknown>;
  readonly requestId?: string;
  readonly retryAfterSeconds?: number;

  constructor(options: {
    status: number;
    code: string;
    detail: string;
    meta?: Record<string, unknown>;
    requestId?: string;
    retryAfterSeconds?: number;
    message?: string;
  }) {
    super(options.message || options.detail || `HTTP ${options.status}`);
    this.name = 'ApiClientError';
    this.status = options.status;
    this.code = options.code;
    this.detail = options.detail;
    this.meta = options.meta ?? {};
    this.requestId = options.requestId;
    this.retryAfterSeconds = options.retryAfterSeconds ?? parseRetryAfter(this.meta);
  }
}

interface CatalogKeySpec {
  titleKey: TranslationKey;
  messageKey: TranslationKey;
  hintKey?: TranslationKey;
  actionKind: ErrorActionKind;
  actionKey?: TranslationKey;
}

const ERROR_SPEC_MAP: Record<string, CatalogKeySpec> = {
  AUTH_REQUIRED: {
    titleKey: 'err.AUTH_REQUIRED.title',
    messageKey: 'err.AUTH_REQUIRED.message',
    hintKey: 'err.AUTH_REQUIRED.hint',
    actionKind: 'retry',
    actionKey: 'err.AUTH_REQUIRED.action',
  },
  AUTH_INVALID_TOKEN: {
    titleKey: 'err.AUTH_INVALID_TOKEN.title',
    messageKey: 'err.AUTH_INVALID_TOKEN.message',
    hintKey: 'err.AUTH_INVALID_TOKEN.hint',
    actionKind: 'open_provider_settings',
    actionKey: 'err.AUTH_INVALID_TOKEN.action',
  },
  FORBIDDEN: {
    titleKey: 'err.FORBIDDEN.title',
    messageKey: 'err.FORBIDDEN.message',
    hintKey: 'err.FORBIDDEN.hint',
    actionKind: 'retry',
    actionKey: 'err.FORBIDDEN.action',
  },
  AUTH_LOCKED: {
    titleKey: 'err.AUTH_LOCKED.title',
    messageKey: 'err.AUTH_LOCKED.message',
    hintKey: 'err.AUTH_LOCKED.hint',
    actionKind: 'wait_retry',
    actionKey: 'err.AUTH_LOCKED.action',
  },
  RATE_LIMIT_EXCEEDED: {
    titleKey: 'err.RATE_LIMIT_EXCEEDED.title',
    messageKey: 'err.RATE_LIMIT_EXCEEDED.message',
    hintKey: 'err.RATE_LIMIT_EXCEEDED.hint',
    actionKind: 'wait_retry',
    actionKey: 'err.RATE_LIMIT_EXCEEDED.action',
  },
  DATA_SOURCE_RATE_LIMITED: {
    titleKey: 'err.DATA_SOURCE_RATE_LIMITED.title',
    messageKey: 'err.DATA_SOURCE_RATE_LIMITED.message',
    hintKey: 'err.DATA_SOURCE_RATE_LIMITED.hint',
    actionKind: 'wait_retry',
    actionKey: 'err.DATA_SOURCE_RATE_LIMITED.action',
  },
  DATA_SOURCE_SSL_ERROR: {
    titleKey: 'err.DATA_SOURCE_SSL_ERROR.title',
    messageKey: 'err.DATA_SOURCE_SSL_ERROR.message',
    hintKey: 'err.DATA_SOURCE_SSL_ERROR.hint',
    actionKind: 'open_provider_settings',
    actionKey: 'err.DATA_SOURCE_SSL_ERROR.action',
  },
  DATA_SOURCE_UNAVAILABLE: {
    titleKey: 'err.DATA_SOURCE_UNAVAILABLE.title',
    messageKey: 'err.DATA_SOURCE_UNAVAILABLE.message',
    hintKey: 'err.DATA_SOURCE_UNAVAILABLE.hint',
    actionKind: 'open_provider_settings',
    actionKey: 'err.DATA_SOURCE_UNAVAILABLE.action',
  },
  DATA_SOURCE_SCHEMA_CHANGED: {
    titleKey: 'err.DATA_SOURCE_SCHEMA_CHANGED.title',
    messageKey: 'err.DATA_SOURCE_SCHEMA_CHANGED.message',
    hintKey: 'err.DATA_SOURCE_SCHEMA_CHANGED.hint',
    actionKind: 'open_provider_settings',
    actionKey: 'err.DATA_SOURCE_SCHEMA_CHANGED.action',
  },
  NO_LOCAL_DATA: {
    titleKey: 'err.NO_LOCAL_DATA.title',
    messageKey: 'err.NO_LOCAL_DATA.message',
    hintKey: 'err.NO_LOCAL_DATA.hint',
    actionKind: 'open_update',
    actionKey: 'err.NO_LOCAL_DATA.action',
  },
  DATA_QUALITY_REJECTED: {
    titleKey: 'err.DATA_QUALITY_REJECTED.title',
    messageKey: 'err.DATA_QUALITY_REJECTED.message',
    hintKey: 'err.DATA_QUALITY_REJECTED.hint',
    actionKind: 'open_update',
    actionKey: 'err.DATA_QUALITY_REJECTED.action',
  },
  DATA_LEAKAGE_DETECTED: {
    titleKey: 'err.DATA_LEAKAGE_DETECTED.title',
    messageKey: 'err.DATA_LEAKAGE_DETECTED.message',
    hintKey: 'err.DATA_LEAKAGE_DETECTED.hint',
    actionKind: 'none',
  },
  STORAGE_ATOMIC_WRITE_FAILED: {
    titleKey: 'err.STORAGE_ATOMIC_WRITE_FAILED.title',
    messageKey: 'err.STORAGE_ATOMIC_WRITE_FAILED.message',
    hintKey: 'err.STORAGE_ATOMIC_WRITE_FAILED.hint',
    actionKind: 'retry',
    actionKey: 'err.STORAGE_ATOMIC_WRITE_FAILED.action',
  },
  STORAGE_CORRUPTION: {
    titleKey: 'err.STORAGE_CORRUPTION.title',
    messageKey: 'err.STORAGE_CORRUPTION.message',
    hintKey: 'err.STORAGE_CORRUPTION.hint',
    actionKind: 'open_update',
    actionKey: 'err.STORAGE_CORRUPTION.action',
  },
  STORAGE_DISK_SPACE_LOW: {
    titleKey: 'err.STORAGE_DISK_SPACE_LOW.title',
    messageKey: 'err.STORAGE_DISK_SPACE_LOW.message',
    hintKey: 'err.STORAGE_DISK_SPACE_LOW.hint',
    actionKind: 'none',
  },
  MODEL_INTEGRITY_ERROR: {
    titleKey: 'err.MODEL_INTEGRITY_ERROR.title',
    messageKey: 'err.MODEL_INTEGRITY_ERROR.message',
    hintKey: 'err.MODEL_INTEGRITY_ERROR.hint',
    actionKind: 'retry',
    actionKey: 'err.MODEL_INTEGRITY_ERROR.action',
  },
  PREDICTION_POOL_EXHAUSTED: {
    titleKey: 'err.PREDICTION_POOL_EXHAUSTED.title',
    messageKey: 'err.PREDICTION_POOL_EXHAUSTED.message',
    hintKey: 'err.PREDICTION_POOL_EXHAUSTED.hint',
    actionKind: 'retry',
    actionKey: 'err.PREDICTION_POOL_EXHAUSTED.action',
  },
  PREDICTION_TIMEOUT: {
    titleKey: 'err.PREDICTION_TIMEOUT.title',
    messageKey: 'err.PREDICTION_TIMEOUT.message',
    hintKey: 'err.PREDICTION_TIMEOUT.hint',
    actionKind: 'retry',
    actionKey: 'err.PREDICTION_TIMEOUT.action',
  },
  SMALL_SAMPLE_WARNING: {
    titleKey: 'err.SMALL_SAMPLE_WARNING.title',
    messageKey: 'err.SMALL_SAMPLE_WARNING.message',
    hintKey: 'err.SMALL_SAMPLE_WARNING.hint',
    actionKind: 'open_update',
    actionKey: 'err.SMALL_SAMPLE_WARNING.action',
  },
  GPU_UNAVAILABLE: {
    titleKey: 'err.GPU_UNAVAILABLE.title',
    messageKey: 'err.GPU_UNAVAILABLE.message',
    actionKind: 'retry',
    actionKey: 'err.GPU_UNAVAILABLE.action',
  },
  GPU_OOM: {
    titleKey: 'err.GPU_OOM.title',
    messageKey: 'err.GPU_OOM.message',
    actionKind: 'retry',
    actionKey: 'err.GPU_OOM.action',
  },
  VALIDATION_ERROR: {
    titleKey: 'err.VALIDATION_ERROR.title',
    messageKey: 'err.VALIDATION_ERROR.message',
    hintKey: 'err.VALIDATION_ERROR.hint',
    actionKind: 'none',
  },
  INVALID_REQUEST: {
    titleKey: 'err.INVALID_REQUEST.title',
    messageKey: 'err.INVALID_REQUEST.message',
    hintKey: 'err.INVALID_REQUEST.hint',
    actionKind: 'none',
  },
  NOT_FOUND: {
    titleKey: 'err.NOT_FOUND.title',
    messageKey: 'err.NOT_FOUND.message',
    hintKey: 'err.NOT_FOUND.hint',
    actionKind: 'open_update',
    actionKey: 'err.NOT_FOUND.action',
  },
  INTERNAL_ERROR: {
    titleKey: 'err.INTERNAL_ERROR.title',
    messageKey: 'err.INTERNAL_ERROR.message',
    hintKey: 'err.INTERNAL_ERROR.hint',
    actionKind: 'retry',
    actionKey: 'err.INTERNAL_ERROR.action',
  },
  MIE_ERROR: {
    titleKey: 'err.MIE_ERROR.title',
    messageKey: 'err.MIE_ERROR.message',
    actionKind: 'retry',
    actionKey: 'err.MIE_ERROR.action',
  },
  NETWORK_ERROR: {
    titleKey: 'err.NETWORK_ERROR.title',
    messageKey: 'err.NETWORK_ERROR.message',
    hintKey: 'err.NETWORK_ERROR.hint',
    actionKind: 'retry',
    actionKey: 'err.NETWORK_ERROR.action',
  },
  LLM_NETWORK_PROXY_REQUIRED: {
    titleKey: 'err.LLM_NETWORK_PROXY_REQUIRED.title',
    messageKey: 'err.LLM_NETWORK_PROXY_REQUIRED.message',
    hintKey: 'err.LLM_NETWORK_PROXY_REQUIRED.hint',
    actionKind: 'open_provider_settings',
    actionKey: 'err.LLM_NETWORK_PROXY_REQUIRED.action',
  },
  LLM_INVALID_API: {
    titleKey: 'err.LLM_INVALID_API.title',
    messageKey: 'err.LLM_INVALID_API.message',
    hintKey: 'err.LLM_INVALID_API.hint',
    actionKind: 'open_provider_settings',
    actionKey: 'err.LLM_INVALID_API.action',
  },
  LLM_RATE_LIMITED: {
    titleKey: 'err.LLM_RATE_LIMITED.title',
    messageKey: 'err.LLM_RATE_LIMITED.message',
    actionKind: 'wait_retry',
    actionKey: 'err.LLM_RATE_LIMITED.action',
  },
  LLM_UPSTREAM_ERROR: {
    titleKey: 'err.LLM_UPSTREAM_ERROR.title',
    messageKey: 'err.LLM_UPSTREAM_ERROR.message',
    actionKind: 'retry',
    actionKey: 'err.LLM_UPSTREAM_ERROR.action',
  },
};

function resolveCatalogEntry(code: string, locale: Locale): {
  title: string;
  message: string;
  hint?: string;
  actionKind: ErrorActionKind;
  actionLabel?: string;
} {
  const spec = ERROR_SPEC_MAP[code] ?? ERROR_SPEC_MAP.INTERNAL_ERROR;
  return {
    title: translate(locale, spec.titleKey),
    message: translate(locale, spec.messageKey),
    hint: spec.hintKey ? translate(locale, spec.hintKey) : undefined,
    actionKind: spec.actionKind,
    actionLabel: spec.actionKey ? translate(locale, spec.actionKey) : undefined,
  };
}

function sanitizeClientText(raw: string): string {
  return raw
    .replace(/[A-Za-z]:\\[^\s'"]+/g, '[path]')
    .replace(/\/(?:Users|home|var|etc|app|opt|srv|tmp)\/[^\s'"]+/g, '[path]')
    .slice(0, 220)
    .trim();
}

function parseRetryAfter(meta?: Record<string, unknown>): number | undefined {
  if (!meta) return undefined;
  const raw = meta.retry_after;
  if (typeof raw === 'number' && Number.isFinite(raw) && raw > 0) {
    return Math.ceil(raw);
  }
  if (typeof raw === 'string' && raw.trim()) {
    const parsed = Number(raw.trim());
    if (Number.isFinite(parsed) && parsed > 0) {
      return Math.ceil(parsed);
    }
  }
  return undefined;
}

function normalizeHttpCode(status: number): string {
  if (status === 401) return 'AUTH_REQUIRED';
  if (status === 403) return 'FORBIDDEN';
  if (status === 404) return 'NOT_FOUND';
  if (status === 422) return 'VALIDATION_ERROR';
  if (status === 429) return 'RATE_LIMIT_EXCEEDED';
  if (status >= 500) return 'INTERNAL_ERROR';
  return `HTTP_${status}`;
}

export function buildApiClientError(
  status: number,
  bodyText: string,
  retryAfterHeader?: string | null,
): ApiClientError {
  let code = normalizeHttpCode(status);
  let detail = '';
  let meta: Record<string, unknown> = {};
  let requestId: string | undefined;

  if (bodyText.trim()) {
    try {
      const parsed = JSON.parse(bodyText) as Partial<BackendErrorPayload> & {
        message?: unknown;
      };
      if (parsed && typeof parsed === 'object') {
        if (typeof parsed.error_code === 'string' && parsed.error_code.trim()) {
          code = parsed.error_code.trim().toUpperCase();
        } else if (typeof parsed.code === 'string' && parsed.code.trim()) {
          code = parsed.code.trim().toUpperCase();
        }
        if (typeof parsed.detail === 'string') {
          detail = sanitizeClientText(parsed.detail);
        } else if (typeof parsed.message === 'string') {
          detail = sanitizeClientText(parsed.message);
        }
        if (parsed.meta && typeof parsed.meta === 'object' && !Array.isArray(parsed.meta)) {
          meta = parsed.meta;
        }
        if (typeof parsed.request_id === 'string' && parsed.request_id.trim()) {
          requestId = parsed.request_id.trim();
        }
      }
    } catch {
      detail = sanitizeClientText(bodyText);
    }
  }

  let retryAfterSeconds = parseRetryAfter(meta);
  if (retryAfterSeconds === undefined && retryAfterHeader && retryAfterHeader.trim()) {
    const parsedHeader = Number(retryAfterHeader.trim());
    if (Number.isFinite(parsedHeader) && parsedHeader > 0) {
      retryAfterSeconds = Math.ceil(parsedHeader);
    }
  }

  const friendly = parseApiError({
    code,
    error_code: code,
    detail,
    meta,
    request_id: requestId,
  });

  return new ApiClientError({
    status,
    code,
    detail,
    meta,
    requestId,
    retryAfterSeconds,
    message: friendly.message,
  });
}

function isBackendPayload(val: unknown): val is Partial<BackendErrorPayload> {
  return (
    Boolean(val) &&
    typeof val === 'object' &&
    !Array.isArray(val) &&
    (typeof (val as Partial<BackendErrorPayload>).code === 'string' ||
      typeof (val as Partial<BackendErrorPayload>).error_code === 'string')
  );
}

export function parseApiError(err: unknown, localeOverride?: Locale): FriendlyError {
  const locale = localeOverride ?? getStoredLocale();
  if (err instanceof ApiClientError) {
    return parseApiError(
      {
        code: err.code,
        detail: err.detail,
        meta: err.meta,
        request_id: err.requestId,
      },
      locale,
    );
  }

  if (isBackendPayload(err)) {
    const rawCode = String(err.error_code || err.code || 'INTERNAL_ERROR')
      .trim()
      .toUpperCase();
    const mappedCode = rawCode.startsWith('HTTP_')
      ? normalizeHttpCode(Number(rawCode.slice(5)) || 500)
      : rawCode;
    const entry = resolveCatalogEntry(mappedCode, locale);
    const meta = err.meta && typeof err.meta === 'object' ? err.meta : undefined;
    const retryAfterSeconds = parseRetryAfter(meta);
    const symbol = typeof meta?.symbol === 'string' ? meta.symbol.trim() : '';
    const sourceId = typeof meta?.source_id === 'string' ? meta.source_id.trim() : '';

    let message = entry.message;
    if (symbol && (mappedCode === 'NO_LOCAL_DATA' || mappedCode === 'DATA_QUALITY_REJECTED')) {
      message =
        mappedCode === 'NO_LOCAL_DATA'
          ? translate(locale, 'err.dynamicNoLocalData', { symbol })
          : translate(locale, 'err.dynamicQualityRejected', { symbol });
    } else if (sourceId && mappedCode === 'DATA_SOURCE_RATE_LIMITED') {
      message = translate(locale, 'err.dynamicRateLimitedSource', { sourceId });
    }

    if (retryAfterSeconds !== undefined) {
      message = translate(locale, 'err.dynamicRetryAfterSuffix', {
        message,
        seconds: retryAfterSeconds,
      });
    }

    let hint = entry.hint;
    if (
      (mappedCode === 'INVALID_REQUEST' || mappedCode === 'VALIDATION_ERROR') &&
      typeof err.detail === 'string' &&
      err.detail.trim() &&
      /[\u4e00-\u9fff]/.test(err.detail)
    ) {
      hint = sanitizeClientText(err.detail);
    }

    return {
      code: rawCode,
      title: entry.title,
      message,
      hint,
      actionKind: entry.actionKind,
      actionLabel: entry.actionLabel,
      retryAfterSeconds,
      requestId: typeof err.request_id === 'string' ? err.request_id : undefined,
    };
  }

  if (err instanceof Error) {
    const rawMsg = err.message || '';
    if (
      err.name === 'TypeError' ||
      /failed to fetch|networkerror|load failed|err_connection/i.test(rawMsg)
    ) {
      const net = resolveCatalogEntry('NETWORK_ERROR', locale);
      return { code: 'NETWORK_ERROR', ...net };
    }
    const httpMatch = /\bHTTP\s+(\d{3})\b/i.exec(rawMsg);
    if (httpMatch) {
      const code = normalizeHttpCode(Number(httpMatch[1]));
      const entry = resolveCatalogEntry(code, locale);
      return { code, ...entry };
    }
    if (/insufficient sample|not enough.*(?:bars|samples)|require\s*>=\s*\d+/i.test(rawMsg)) {
      const entry = resolveCatalogEntry('SMALL_SAMPLE_WARNING', locale);
      return {
        code: 'SMALL_SAMPLE_WARNING',
        ...entry,
        hint: `${entry.hint ?? ''} (${sanitizeClientText(rawMsg)})`.trim(),
      };
    }
    if (/PREDICTION_TIMEOUT/i.test(rawMsg)) {
      return { code: 'PREDICTION_TIMEOUT', ...resolveCatalogEntry('PREDICTION_TIMEOUT', locale) };
    }
  }

  const fallback = resolveCatalogEntry('INTERNAL_ERROR', locale);
  return {
    code: 'INTERNAL_ERROR',
    ...fallback,
  };
}
