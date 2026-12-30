import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { CheckCircle2, Info, TriangleAlert, X, XCircle } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { useToast, type ToastItem } from '../hooks/useToast';

interface SingleToastProps {
  item: ToastItem;
  onDismiss: (id: string) => void;
}

const SingleToastCard: React.FC<SingleToastProps> = ({ item, onDismiss }) => {
  const { t } = useI18n();
  const [paused, setPaused] = useState(false);
  const remainingRef = useRef<number>(item.durationMs);
  const startedAtRef = useRef<number>(Date.now());

  useEffect(() => {
    if (paused) return;
    startedAtRef.current = Date.now();
    const waitMs = Math.max(120, remainingRef.current);
    const timer = window.setTimeout(() => {
      onDismiss(item.id);
    }, waitMs);
    return () => {
      const elapsed = Date.now() - startedAtRef.current;
      remainingRef.current = Math.max(0, remainingRef.current - elapsed);
      window.clearTimeout(timer);
    };
  }, [item.id, onDismiss, paused]);

  const icon =
    item.variant === 'success' ? (
      <CheckCircle2 size={14} className="shrink-0 text-[var(--ok-ink)]" />
    ) : item.variant === 'warning' ? (
      <TriangleAlert size={14} className="shrink-0 text-[var(--warn-ink)]" />
    ) : item.variant === 'error' ? (
      <XCircle size={14} className="shrink-0 text-[var(--err-ink)]" />
    ) : (
      <Info size={14} className="shrink-0 text-[var(--accent-text)]" />
    );

  return (
    <div
      className={`toast-card toast-card--${item.variant}`}
      data-testid={`toast-item-${item.variant}`}
      data-no-drag="true"
      onMouseEnter={() => setPaused(true)}
      onMouseLeave={() => setPaused(false)}
      onFocus={() => setPaused(true)}
      onBlur={() => setPaused(false)}
    >
      {icon}
      <span className="min-w-0 flex-1 text-[length:var(--text-xs)] leading-snug text-[var(--ink)]">
        {item.message}
      </span>
      {item.actionLabel && item.onAction && (
        <button
          type="button"
          className="toast-card__action"
          data-testid="toast-action-btn"
          onClick={() => {
            void item.onAction?.();
            onDismiss(item.id);
          }}
        >
          {item.actionLabel}
        </button>
      )}
      <button
        type="button"
        className="icon-btn toast-card__close"
        aria-label={t('app.dismiss')}
        onClick={() => onDismiss(item.id)}
      >
        <X size={12} />
      </button>
    </div>
  );
};

/**
 * Pure-matte bottom-right Toast portal (`role="status"`, `aria-live="polite"`).
 */
export const ToastHost: React.FC = () => {
  const { toasts, dismissToast } = useToast();
  if (typeof document === 'undefined' || !document.body) return null;

  return createPortal(
    <div
      className="toast-host"
      role="status"
      aria-live="polite"
      aria-atomic="false"
      data-testid="toast-host"
      data-no-drag="true"
    >
      {toasts.map((item) => (
        <SingleToastCard key={item.id} item={item} onDismiss={dismissToast} />
      ))}
    </div>,
    document.body,
  );
};
