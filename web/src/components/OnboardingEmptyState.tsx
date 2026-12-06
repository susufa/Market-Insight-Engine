import React from 'react';
import {
  ChartCandlestick,
  Download,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';

interface OnboardingEmptyStateProps {
  mode: 'cold_start' | 'single_symbol';
  symbol: string;
  qualityStatus: string;
  onOpenProviders: () => void;
  onQuickDemoPull: () => void;
  onCustomPull: () => void;
  onOpenUpdate?: () => void;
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
  onOpenProviders,
  onQuickDemoPull,
  onCustomPull,
  onOpenUpdate,
}) => {
  const { t } = useI18n();
  if (mode === 'single_symbol') {
    return (
      <div className="empty-state">
        <div className="empty-state__badge">
          <ChartCandlestick size={16} strokeWidth={1.6} />
        </div>
        <div className="empty-state__title">{t('onboard.singleTitle', { symbol })}</div>
        <div className="empty-state__hint">
          {t('onboard.singleHint', { status: qualityStatus })}
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          <button type="button" className="btn btn--primary" onClick={onCustomPull}>
            <Download size={12} />
            {t('onboard.singleBtn', { symbol })}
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

        <p className="text-left text-[0.74rem] leading-relaxed text-[var(--ink-soft)]">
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
            <p className="text-[0.68rem] text-[var(--ink-muted)]">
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
            <p className="text-[0.68rem] text-[var(--ink-muted)]">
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
