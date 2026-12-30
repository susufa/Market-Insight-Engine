import React from 'react';
import { BellPlus, Star } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { fmtPct, fmtPrice, fmtSigned } from '../lib/format';
import { formatQualityStatusLabel } from '../lib/labels';
import type { FxRatesResponse } from '../types';
import { Tooltip } from './Tooltip';

export interface ChartFxConversionRow {
  targetCurrency: string;
  symbol: string;
  convertedValue: number;
  unitRateText: string;
}

export interface ChartHeroHeaderProps {
  symbol: string;
  displaySecName: string;
  isWatchlisted: boolean;
  watchlistDisabled: boolean;
  watchlistDisabledReason: string;
  showAlertButton: boolean;
  onToggleWatchlist: (symbol: string) => void;
  onOpenAlertModal: () => void;
  heroDateText: string;
  marketStatus: 'trading' | 'closed' | string;
  localTimeText: string;
  qualityStatus: string;
  isCached?: boolean;
  dataOrigin?: string;
  heroPrice: number | null;
  heroPriceFlash: 'up' | 'down' | null;
  heroCurrency: string;
  fxConversions: ChartFxConversionRow[];
  fxRates?: FxRatesResponse | null;
  heroDeltaCls: string;
  heroArrow: string;
  heroChange: number | null;
  heroPct: number | null;
}

export const ChartHeroHeader: React.FC<ChartHeroHeaderProps> = ({
  symbol,
  displaySecName,
  isWatchlisted,
  watchlistDisabled,
  watchlistDisabledReason,
  showAlertButton,
  onToggleWatchlist,
  onOpenAlertModal,
  heroDateText,
  marketStatus,
  localTimeText,
  qualityStatus,
  isCached,
  dataOrigin,
  heroPrice,
  heroPriceFlash,
  heroCurrency,
  fxConversions,
  fxRates,
  heroDeltaCls,
  heroArrow,
  heroChange,
  heroPct,
}) => {
  const { locale, t } = useI18n();

  return (
    <div className="moss-hero-identity flex flex-col">
      <div className="moss-hero-eyebrow" data-testid="chart-hero-symbol-row">
        <span className="moss-hero-dot shrink-0" />
        <h1 className="moss-hero-title selectable">{displaySecName || symbol}</h1>
        {displaySecName && <span className="moss-hero-code selectable shrink-0">{symbol}</span>}
        <Tooltip
          content={
            watchlistDisabled
              ? watchlistDisabledReason
              : isWatchlisted
                ? t('wl.removeStarTitle')
                : t('wl.addStarTitle')
          }
          side="bottom"
          delayMs={60}
        >
          <button
            type="button"
            className="star-btn moss-hero-star"
            data-testid="chart-watchlist-star"
            data-starred={isWatchlisted}
            aria-disabled={watchlistDisabled}
            onClick={() => {
              if (watchlistDisabled) return;
              onToggleWatchlist(symbol);
            }}
            aria-label={isWatchlisted ? t('wl.removeStarTitle') : t('wl.addStarTitle')}
            aria-pressed={isWatchlisted}
          >
            <Star
              size={15}
              style={
                isWatchlisted
                  ? { color: 'var(--accent)', fill: 'var(--accent)' }
                  : undefined
              }
            />
          </button>
        </Tooltip>
        {showAlertButton && (
          <Tooltip content={t('alert.createBtn')} side="bottom" delayMs={60}>
            <button
              type="button"
              className="moss-pill h-[1.5rem] shrink-0 whitespace-nowrap px-2 text-[length:var(--text-xs)] font-medium"
              data-testid="chart-create-alert-btn"
              onClick={onOpenAlertModal}
            >
              <BellPlus size={12} />
              <span>{t('alert.createBtn')}</span>
            </button>
          </Tooltip>
        )}
      </div>
      <div className="moss-hero-submeta">
        <span
          className="eyebrow shrink-0 whitespace-nowrap"
          data-testid="chart-hero-date"
          title={heroDateText}
        >
          {t('chart.latestDataAsOf', { time: heroDateText })}
        </span>
        <span
          className="inline-flex shrink-0 items-center gap-1 whitespace-nowrap text-[length:var(--text-xs)] text-[var(--ink-faint)] num"
          data-testid="chart-market-status"
        >
          <span>
            {marketStatus === 'trading'
              ? t('chart.marketStatusTrading', { time: localTimeText })
              : t('chart.marketStatusClosed', { time: localTimeText })}
          </span>
        </span>
        {qualityStatus === 'PASS' ? (
          <span
            className="inline-flex min-h-[1.35rem] shrink-0 items-center gap-1 whitespace-nowrap text-[length:var(--text-xs)] leading-[1.25] text-[var(--ink-faint)]"
            title={qualityStatus}
            data-testid="chart-quality-status"
          >
            <span className="led led--live" aria-hidden="true" />
            {formatQualityStatusLabel(qualityStatus, locale)}
          </span>
        ) : qualityStatus ? (
          <span
            className="chip chip--warn min-h-[1.35rem] shrink-0 whitespace-nowrap px-2 text-[0.75rem]"
            title={qualityStatus}
            data-testid="chart-quality-status"
          >
            {formatQualityStatusLabel(qualityStatus, locale)}
          </span>
        ) : null}
        {isCached && (
          <span
            className="chip chip--quiet min-h-[1.35rem] shrink-0 whitespace-nowrap px-2 text-[0.75rem]"
            data-testid="chart-hero-cache-badge"
            title={dataOrigin || undefined}
          >
            {t('chart.originCached')}
          </span>
        )}
      </div>
      <div className="moss-hero-price-row selectable">
        <span className="fx-hover-wrap" tabIndex={0}>
          <span
            className={
              'hero-num hero-num--lg px-1 ' +
              (heroPrice === null
                ? 'text-[var(--ink-muted)] opacity-50 font-normal '
                : 'text-[var(--ink)] ') +
              (heroPriceFlash ? `moss-price-flash--${heroPriceFlash}` : '')
            }
            data-testid="chart-hero-price"
          >
            {heroPrice === null ? '--' : fmtPrice(heroPrice)}
          </span>
          <span
            className="fx-hover-badge num text-[0.75rem] text-[var(--ink-faint)]"
            data-testid="chart-currency-badge"
          >
            {heroCurrency}
          </span>
          {heroPrice !== null && fxConversions.length > 0 && fxRates && (
            <div className="fx-popover" role="tooltip" data-testid="fx-conversion-popover">
              <div className="mb-1 flex items-center justify-between gap-2 text-[0.75rem] font-semibold text-[var(--accent-text)]">
                <span>{t('chart.fxPopoverTitle')}</span>
                <span className="num text-[0.75rem] text-[var(--ink-faint)]">{heroCurrency}</span>
              </div>
              {fxConversions.map((row) => (
                <div className="tip-row py-0.5" key={row.targetCurrency}>
                  <span className="tip-row__k">
                    ≈ {row.targetCurrency} ({row.symbol})
                  </span>
                  <span className="tip-row__v">
                    {row.symbol}
                    {fmtPrice(row.convertedValue)}
                  </span>
                </div>
              ))}
              <div className="tip-sep my-1" />
              <div className="text-[0.75rem] text-[var(--ink-faint)]">
                {fxConversions.map((r) => r.unitRateText).join(' · ')}
              </div>
              <div className="mt-0.5 text-[0.75rem] text-[var(--ink-faint)]">
                {t('chart.fxUpdatedAt', {
                  source: fxRates.source,
                  time: fxRates.as_of.slice(0, 16).replace('T', ' '),
                })}
              </div>
              <div className="mt-0.5 text-[0.75rem] text-[var(--ink-faint)]">
                {t('chart.fxDisclaimer')}
              </div>
            </div>
          )}
        </span>
        {heroPrice !== null && (
          <span className={`moss-hero-delta num ${heroDeltaCls}`} data-testid="chart-hero-delta">
            <span aria-hidden="true">{heroArrow}</span>
            <span>{heroChange !== null ? fmtSigned(heroChange) : '—'}</span>
            <span>{heroPct !== null ? fmtPct(heroPct) : '—'}</span>
          </span>
        )}
      </div>
    </div>
  );
};
