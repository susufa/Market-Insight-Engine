import React, {
  createContext,
  useCallback,
  useContext,
  useMemo,
  useRef,
  useState,
} from 'react';

export type ToastVariant = 'success' | 'info' | 'warning' | 'error';

export interface ToastInput {
  message: string;
  variant?: ToastVariant;
  actionLabel?: string;
  onAction?: () => void | Promise<void>;
  durationMs?: number;
}

export interface ToastItem extends Required<Pick<ToastInput, 'message' | 'variant' | 'durationMs'>> {
  id: string;
  actionLabel?: string;
  onAction?: () => void | Promise<void>;
  createdAt: number;
}

export interface ToastContextValue {
  toasts: ToastItem[];
  showToast: (input: ToastInput) => string;
  dismissToast: (id: string) => void;
}

export const DEFAULT_TOAST_DURATION_MS = 3000;
export const ACTION_TOAST_DURATION_MS = 5000;
export const MAX_VISIBLE_TOASTS = 3;
export const TOAST_DEDUPE_WINDOW_MS = 1500;

const NOOP_CONTEXT: ToastContextValue = {
  toasts: [],
  showToast: () => '',
  dismissToast: () => undefined,
};

const ToastContext = createContext<ToastContextValue>(NOOP_CONTEXT);

export function resolveToastDuration(input: ToastInput): number {
  if (typeof input.durationMs === 'number' && input.durationMs > 0) {
    return input.durationMs;
  }
  return input.actionLabel ? ACTION_TOAST_DURATION_MS : DEFAULT_TOAST_DURATION_MS;
}

export function clampVisibleToasts(queue: ToastItem[], maxVisible = MAX_VISIBLE_TOASTS): ToastItem[] {
  if (queue.length <= maxVisible) return queue;
  return queue.slice(queue.length - maxVisible);
}

/** Merges identical variant+message notifications within a short window to avoid noisy live-region repeats. */
export function deduplicateToast(queue: ToastItem[], next: ToastItem, windowMs = TOAST_DEDUPE_WINDOW_MS): ToastItem[] {
  const existingIdx = queue.findIndex(
    (item) =>
      item.variant === next.variant &&
      item.message === next.message &&
      next.createdAt - item.createdAt <= windowMs,
  );
  if (existingIdx < 0) {
    return clampVisibleToasts([...queue, next]);
  }
  const updated = [...queue];
  updated[existingIdx] = { ...next, id: queue[existingIdx].id };
  return updated;
}

let globalShowToast: ((input: ToastInput) => string) | null = null;
let globalDismissToast: ((id: string) => void) | null = null;

/** Imperative helper allowing hooks and non-context callbacks to emit a Toast. */
export function emitToast(input: ToastInput): string {
  return globalShowToast ? globalShowToast(input) : '';
}

export function dismissGlobalToast(id: string): void {
  globalDismissToast?.(id);
}

/**
 * Global lightweight Toast notification provider mounted at app root.
 */
export const ToastProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const seqRef = useRef(0);

  const dismissToast = useCallback((id: string) => {
    setToasts((prev) => prev.filter((item) => item.id !== id));
  }, []);

  const showToast = useCallback((input: ToastInput): string => {
    const id = `toast-${Date.now()}-${++seqRef.current}`;
    const nextItem: ToastItem = {
      id,
      message: input.message,
      variant: input.variant ?? 'info',
      durationMs: resolveToastDuration(input),
      actionLabel: input.actionLabel,
      onAction: input.onAction,
      createdAt: Date.now(),
    };
    setToasts((prev) => deduplicateToast(prev, nextItem));
    return id;
  }, []);

  React.useEffect(() => {
    globalShowToast = showToast;
    globalDismissToast = dismissToast;
    return () => {
      if (globalShowToast === showToast) globalShowToast = null;
      if (globalDismissToast === dismissToast) globalDismissToast = null;
    };
  }, [showToast, dismissToast]);

  const value = useMemo<ToastContextValue>(
    () => ({ toasts, showToast, dismissToast }),
    [toasts, showToast, dismissToast],
  );

  return <ToastContext.Provider value={value}>{children}</ToastContext.Provider>;
};

export function useToast(): ToastContextValue {
  return useContext(ToastContext);
}
