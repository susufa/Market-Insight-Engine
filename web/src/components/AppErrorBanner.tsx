import React from 'react';
import type { FriendlyError } from '../lib/errorMessages';
import { useI18n } from '../i18n/I18nContext';

export interface AppErrorBannerProps {
  bannerError: FriendlyError | null;
  bannerHintOpen: boolean;
  onToggleHint: () => void;
  copiedRequestId: boolean;
  onCopyRequestId: (reqId: string) => void;
  quickCheckBusy: boolean;
  quickCheckNotice: string | null;
  onQuickCheck: () => void;
  retryCountdown: number;
  onFriendlyAction: (friendly: FriendlyError) => void;
  onDismiss: () => void;
}

export const AppErrorBanner: React.FC<AppErrorBannerProps> = ({
  bannerError,
  bannerHintOpen,
  onToggleHint,
  copiedRequestId,
  onCopyRequestId,
  quickCheckBusy,
  quickCheckNotice,
  onQuickCheck,
  retryCountdown,
  onFriendlyAction,
  onDismiss,
}) => {
  const { t } = useI18n();

  if (bannerError) {
    return (
      <div className="toast-banner" role="alert">
        <div className="flex flex-col gap-1.5 px-5">
          <div className="flex items-center justify-between gap-3">
            <div className="flex min-w-0 items-center gap-2">
              <span className="font-semibold">{bannerError.title}</span>
              <span className="truncate text-[var(--ink-soft)]">{bannerError.message}</span>
            </div>
            <div className="flex shrink-0 items-center gap-1.5">
              {bannerError.hint && (
                <button
                  type="button"
                  className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                  onClick={onToggleHint}
                >
                  {bannerHintOpen ? t('app.hideErrorHint') : t('app.showErrorHint')}
                </button>
              )}
              {bannerError.requestId && (
                <button
                  type="button"
                  className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)] num"
                  onClick={() => onCopyRequestId(bannerError.requestId!)}
                >
                  {copiedRequestId ? t('app.requestIdCopied') : t('app.copyRequestId')}
                </button>
              )}
              <button
                type="button"
                className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                disabled={quickCheckBusy}
                onClick={onQuickCheck}
              >
                {quickCheckBusy ? t('app.quickCheckRunning') : t('app.quickCheckBtn')}
              </button>
              {(bannerError.actionKind === 'wait_retry' ||
                (bannerError.actionKind !== 'none' && bannerError.actionLabel)) && (
                <button
                  type="button"
                  className="btn btn--primary h-6 px-2 text-[length:var(--text-xs)]"
                  disabled={bannerError.actionKind === 'wait_retry' && retryCountdown > 0}
                  onClick={() => onFriendlyAction(bannerError)}
                >
                  {bannerError.actionKind === 'wait_retry' && retryCountdown > 0
                    ? t('app.retryInSeconds', { seconds: retryCountdown })
                    : (bannerError.actionLabel ?? t('onboard.retryConnBtn'))}
                </button>
              )}
              <button
                type="button"
                className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                onClick={onDismiss}
              >
                {t('app.dismiss')}
              </button>
            </div>
          </div>
          {bannerHintOpen && bannerError.hint && (
            <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
              {bannerError.hint}
              {bannerError.requestId ? ` (${bannerError.requestId})` : ''}
            </div>
          )}
          {quickCheckNotice && (
            <div className="text-[length:var(--text-xs)] text-[var(--accent-text)]">
              {quickCheckNotice}
            </div>
          )}
        </div>
      </div>
    );
  }

  if (quickCheckNotice) {
    return (
      <div className="toast-banner" role="status">
        <div className="flex items-center justify-between gap-3 px-5">
          <span className="text-[length:var(--text-xs)]">{quickCheckNotice}</span>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
            onClick={onDismiss}
          >
            {t('app.dismiss')}
          </button>
        </div>
      </div>
    );
  }

  return null;
};
