/**
 * Lightweight monotonic sequence guard with optional AbortController support.
 * Reusable across portfolio, market, prediction, event-study, and i18n requests
 * so late responses from earlier A -> B -> A switches never overwrite newer state.
 */
export interface RequestTicket {
  readonly token: number;
  readonly key: string;
  readonly signal: AbortSignal;
}

export interface RequestGuard {
  /** Begin a new request for `key`, invalidating and aborting any prior in-flight request. */
  next(key?: string): RequestTicket;
  /** True only if `token` is still the latest issued request (and matches `key` when provided). */
  isCurrent(token: number, key?: string): boolean;
  /** Invalidate and abort the active request without starting a new one. */
  abort(): void;
  /** Current latest token (0 before first request). */
  currentToken(): number;
  /** Current latest key ('' before first request). */
  currentKey(): string;
}

export function createRequestGuard(): RequestGuard {
  let latestToken = 0;
  let latestKey = '';
  let activeController: AbortController | null = null;

  const abortActive = () => {
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
  };

  return {
    next(key = ''): RequestTicket {
      abortActive();
      latestToken += 1;
      latestKey = key;
      const controller = new AbortController();
      activeController = controller;
      return {
        token: latestToken,
        key: latestKey,
        signal: controller.signal,
      };
    },
    isCurrent(token: number, key?: string): boolean {
      if (token !== latestToken) return false;
      if (key !== undefined && key !== latestKey) return false;
      return true;
    },
    abort(): void {
      latestToken += 1;
      latestKey = '';
      abortActive();
    },
    currentToken(): number {
      return latestToken;
    },
    currentKey(): string {
      return latestKey;
    },
  };
}
