import React from 'react';
import {
  ChartCandlestick,
  Download,
  RefreshCw,
  SlidersHorizontal,
  Sparkles,
  Stethoscope,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { formatQualityStatusLabel } from '../lib/labels';

export type OnboardingStateKind =
  | 'cold_start'
  | 'single_symbol'
  | 'disconnected'
  | 'stale_cache'
  | 'provider_unready';

export function resolveOnboardingState(
  mode: 'cold_start' | 'single_symbol',
  qualityStatus: string,
  explicitKind?: OnboardingStateKind,
  isCached?: boolean,
): OnboardingStateKind {
  if (explicitKind) return explicitKind;
  if (qualityStatus === 'DISCONNECTED') return 'disconnected';
  if (qualityStatus === 'NO_PROVIDER' || qualityStatus === 'PROVIDER_UNREADY') {
    return 'provider_unready';
  }
  if (isCached && mode === 'single_symbol') return 'stale_cache';
  return mode;
}

interface OnboardingEmptyStateProps {
  mode: 'cold_start' | 'single_symbol';
  symbol: string;
  qualityStatus: string;
  stateKind?: OnboardingStateKind;
  isCached?: boolean;
  onOpenProviders: () => void;
  onQuickDemoPull: () => void;
  onCustomPull: () => void;
  onOpenUpdate?: () => void;
  onRetryConnection?: () => void;
  onQuickCheck?: () => void;
}

export const DEMO_STARTER_SYMBOLS = [
  '600519.SH',
  '000858.SZ',
  '300750.SZ',
  '601318.SH',
  '600036.SH',
];

export const OnboardingEmptyState: React.FC<OnboardingEmptyStateProps> = ({
  mode,
  symbol,
  qualityStatus,
  stateKind,
  isCached,
  onOpenProviders,
  onQuickDemoPull,
  onCustomPull,
  onOpenUpdate,
  onRetryConnection,
  onQuickCheck,
}) => {
  const { locale, t } = useI18n();
  const kind = resolveOnboardingState(mode, qualityStatus, stateKind, isCached);
  if (kind === 'disconnected') {
    return (
      <div className="empty-state" data-testid="onboarding-disconnected">
        <div className="empty-state__badge">
          <RefreshCw size={16} strokeWidth={1.6} />
        </div>
        <div className="empty-state__title">{t('onboard.singleTitle', { symbol })}</div>
        <div className="empty-state__hint" title={qualityStatus}>
          {t('onboard.singleHint', { status: formatQualityStatusLabel(qualityStatus, locale) })}
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          {onRetryConnection && (
            <button type="button" className="btn btn--primary" onClick={onRetryConnection}>
              <RefreshCw size={12} />
              {t('onboard.retryConnBtn')}
            </button>
          )}
          {onQuickCheck && (
            <button type="button" className="btn btn--ghost" onClick={onQuickCheck}>
              <Stethoscope size={12} />
              {t('app.quickCheckBtn')}
            </button>
          )}
        </div>
      </div>
    );
  }
  if (kind === 'provider_unready') {
    return (
      <div className="empty-state" data-testid="onboarding-provider-unready">
        <div className="empty-state__badge">
          <SlidersHorizontal size={16} strokeWidth={1.6} />
        </div>
        <div className="empty-state__title">{t('onboard.unreadyTitle')}</div>
        <div className="empty-state__hint">{t('onboard.unreadyHint')}</div>
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          <button type="button" className="btn btn--primary" onClick={onOpenProviders}>
            <SlidersHorizontal size={12} />
            {t('onboard.unreadyBtn')}
          </button>
          {onQuickCheck && (
            <button type="button" className="btn btn--ghost" onClick={onQuickCheck}>
              <Stethoscope size={12} />
              {t('app.quickCheckBtn')}
            </button>
          )}
        </div>
      </div>
    );
  }
  if (kind === 'stale_cache') {
    return (
      <div className="empty-state" data-testid="onboarding-stale-cache">
        <div className="empty-state__badge">
          <RefreshCw size={16} strokeWidth={1.6} />
        </div>
        <div className="empty-state__title">{t('onboard.staleTitle', { symbol })}</div>
        <div className="empty-state__hint" title={qualityStatus}>
          {t('onboard.staleHint', { status: formatQualityStatusLabel(qualityStatus, locale) })}
        </div>
        <div className="mt-1 text-[length:var(--text-xs)] text-[var(--ink-faint)]">
          {t('onboard.networkScopeNote')}
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          <button type="button" className="btn btn--primary" onClick={onCustomPull}>
            <Download size={12} />
            {t('onboard.staleBtn')}
          </button>
          <button type="button" className="btn btn--ghost" onClick={onOpenProviders}>
            <SlidersHorizontal size={12} />
            {t('onboard.step2ProvidersBtn')}
          </button>
        </div>
      </div>
    );
  }
  if (kind === 'single_symbol') {
    return (
      <div className="empty-state" data-testid="onboarding-single-symbol">
        <div className="empty-state__badge">
          <ChartCandlestick size={16} strokeWidth={1.6} />
        </div>
        <div className="empty-state__title">{t('onboard.singleTitle', { symbol })}</div>
        <div className="empty-state__hint" title={qualityStatus}>
          {t('onboard.singleHint', { status: formatQualityStatusLabel(qualityStatus, locale) })}
        </div>
        <div className="mt-1 text-[length:var(--text-xs)] text-[var(--ink-faint)]">
          {t('onboard.networkScopeNote')}
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          <button type="button" className="btn btn--primary" onClick={onCustomPull}>
            <Download size={12} />
            {t('onboard.singleBtn', { symbol })}
          </button>
          <button type="button" className="btn btn--ghost" onClick={onOpenProviders}>
            <SlidersHorizontal size={12} />
            {t('onboard.step2ProvidersBtn')}
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="empty-state">
      <div className="onboarding-card">
        <div className="flex items-center gap-2">
          <div className="empty-state__badge m-0">
            <Sparkles size={15} strokeWidth={1.7} />
          </div>
          <div className="text-left">
            <span className="eyebrow">{t('onboard.coldEyebrow')}</span>
            <h2 className="display text-[1rem] text-warm-900">{t('onboard.coldTitle')}</h2>
          </div>
        </div>

        <p className="text-left text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-soft)]">
          {t('onboard.coldDescPrefix')}
          <strong className="mx-1 text-[var(--ink)]">「+ {t('top.updateCta')}」</strong>
          {t('onboard.coldDescSuffix')}
        </p>

        <div className="onboarding-steps">
          <div className="onboarding-step">
            <div className="onboarding-step__head">
              <span className="eyebrow">{t('onboard.step1Eyebrow')}</span>
              <span className="chip chip--quiet">Parquet + SQLite</span>
            </div>
            <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
              {t('onboard.step1Desc')}
            </p>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              <button
                type="button"
                className="btn btn--primary"
                onClick={onOpenUpdate ?? onCustomPull}
              >
                <Download size={11} />
                {t('onboard.step1OpenUpdate')}
              </button>
              <button type="button" className="btn btn--ghost" onClick={onQuickDemoPull}>
                {t('onboard.step1QuickDemo')}
              </button>
            </div>
          </div>

          <div className="onboarding-step">
            <div className="onboarding-step__head">
              <span className="eyebrow">{t('onboard.step2Eyebrow')}</span>
              <span className="chip chip--ok">{t('onboard.step2Badge')}</span>
            </div>
            <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
              {t('onboard.step2Desc')}
            </p>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              <button type="button" className="btn btn--ghost" onClick={onOpenProviders}>
                <SlidersHorizontal size={11} />
                {t('onboard.step2ProvidersBtn')}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
