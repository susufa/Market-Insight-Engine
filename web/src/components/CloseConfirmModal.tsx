import React, { useRef } from 'react';
import { AlertTriangle, Minimize2, Power, RefreshCw, X } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { useModalBehavior } from '../hooks/useDisplay';
import { fmtClock } from '../lib/format';
import type { CloseReadinessState } from '../hooks/useUnifiedJobs';

export interface CloseConfirmModalProps {
  isOpen: boolean;
  hasUnsavedChanges: boolean;
  activeTaskCount: number;
  closeStatus?: CloseReadinessState;
  isCheckingClose?: boolean;
  lastJobsConfirmedAt?: string | null;
  trayAvailable: boolean;
  onCancel: () => void;
  onRetryCheck?: () => void;
  onMinimizeToTray: () => void;
  onForceExit: () => void;
}

/**
 * Pure-matte close guard modal preventing accidental loss of unsaved settings,
 * interruption of active background jobs, or silent exit when job state is unknown.
 */
export const CloseConfirmModal: React.FC<CloseConfirmModalProps> = ({
  isOpen,
  hasUnsavedChanges,
  activeTaskCount,
  closeStatus = activeTaskCount > 0 ? 'busy' : 'idle',
  isCheckingClose = false,
  lastJobsConfirmedAt = null,
  trayAvailable,
  onCancel,
  onRetryCheck,
  onMinimizeToTray,
  onForceExit,
}) => {
  const { t } = useI18n();
  const dialogRef = useRef<HTMLDivElement | null>(null);
  useModalBehavior(isOpen, onCancel, { containerRef: dialogRef });
  if (!isOpen) return null;

  const isUnknown = closeStatus === 'unknown';

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4"
      role="dialog"
      aria-modal="true"
      aria-label={isUnknown ? t('desktop.closeGuardUnknownTitle') : t('desktop.closeGuardTitle')}
      data-testid="close-confirm-modal"
      data-close-status={closeStatus}
    >
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="moss-card w-full max-w-md p-5 gap-4 border border-[var(--line-strong)] bg-[var(--surface)]"
      >
        <div className="flex items-start justify-between gap-3">
          <div className="flex items-center gap-2.5">
            <AlertTriangle size={18} style={{ color: 'var(--warn-ink)' }} />
            <h2 className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
              {isUnknown ? t('desktop.closeGuardUnknownTitle') : t('desktop.closeGuardTitle')}
            </h2>
          </div>
          <button
            type="button"
            className="btn btn--quiet h-7 w-7 p-0"
            aria-label={t('app.dismiss')}
            onClick={onCancel}
          >
            <X size={14} />
          </button>
        </div>

        <div className="flex flex-col gap-1.5 text-[length:var(--text-sm)] text-[var(--ink-soft)]">
          {isCheckingClose && (
            <p className="flex items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--ink-muted)]" role="status">
              <RefreshCw size={12} className="spin" />
              <span>{t('desktop.closeGuardChecking')}</span>
            </p>
          )}
          {isUnknown && (
            <p data-testid="close-guard-unknown" role="alert">
              {t('desktop.closeGuardUnknown')}
            </p>
          )}
          {activeTaskCount > 0 && (
            <p data-testid="close-guard-tasks">
              {t('desktop.closeGuardTasks', { count: activeTaskCount })}
            </p>
          )}
          {hasUnsavedChanges && (
            <p data-testid="close-guard-dirty">{t('desktop.closeGuardDirty')}</p>
          )}
          {lastJobsConfirmedAt && (
            <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)] num" data-testid="close-guard-last-confirmed">
              {t('desktop.closeGuardLastConfirmed', { time: fmtClock(lastJobsConfirmedAt) })}
            </p>
          )}
          <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('desktop.closeGuardHint')}
          </p>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
          <button
            type="button"
            className="btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]"
            data-testid="close-guard-cancel-btn"
            onClick={onCancel}
          >
            {t('desktop.closeGuardCancel')}
          </button>
          {isUnknown && onRetryCheck && (
            <button
              type="button"
              className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
              data-testid="close-guard-retry-btn"
              disabled={isCheckingClose}
              onClick={onRetryCheck}
            >
              <RefreshCw size={13} className={isCheckingClose ? 'spin' : undefined} />
              <span>{t('desktop.closeGuardRetry')}</span>
            </button>
          )}
          {trayAvailable && (
            <button
              type="button"
              className="btn btn--primary h-8 px-3 text-[length:var(--text-xs)]"
              data-testid="close-guard-tray-btn"
              onClick={onMinimizeToTray}
            >
              <Minimize2 size={13} />
              <span>{t('desktop.closeGuardTray')}</span>
            </button>
          )}
          <button
            type="button"
            className="btn h-8 border-[var(--warn-ink)] px-3 text-[length:var(--text-xs)] text-[var(--warn-ink)]"
            data-testid="close-guard-exit-btn"
            onClick={onForceExit}
          >
            <Power size={13} />
            <span>{isUnknown ? t('desktop.closeGuardExitAnyway') : t('desktop.closeGuardExit')}</span>
          </button>
        </div>
      </div>
    </div>
  );
};
