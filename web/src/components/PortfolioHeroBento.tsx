import React from 'react';
import { useI18n } from '../i18n/I18nContext';
import { formatMaskedValue } from '../lib/portfolioMask';
import {
  formatMoneyWithCurrency,
  formatSignedMoney,
  formatSignedPct,
  resolvePortfolioPnlClass,
} from '../lib/portfolioUtils';
import type { ColorScheme, PortfolioCurrencyCode, PortfolioSummary } from '../types';

export interface PortfolioHeroBentoProps {
  summary: PortfolioSummary;
  displayCur: PortfolioCurrencyCode;
  colorScheme: ColorScheme;
  donutRadius: number;
  donutFill: number;
  donutCirc: number;
  posLevelLabel: string;
  maskAmounts?: boolean;
}

export const PortfolioHeroBento: React.FC<PortfolioHeroBentoProps> = ({
  summary,
  displayCur,
  colorScheme,
  donutRadius,
  donutFill,
  donutCirc,
  posLevelLabel,
  maskAmounts = false,
}) => {
  const { t } = useI18n();
  const m = (val: string) => formatMaskedValue(val, maskAmounts);

  return (
    <section className="grid grid-cols-1 gap-3 lg:grid-cols-3">
      <div className="moss-card flex flex-col justify-between p-4">
        <div>
          <span className="eyebrow">{t('portfolio.totalAssetsLabel')}</span>
          <div
            className="mt-2 text-[2rem] leading-none tracking-tight text-[var(--ink)] num selectable"
            style={{ fontFamily: 'var(--font-serif)' }}
            data-testid="portfolio-total-assets"
            data-masked={maskAmounts ? 'true' : 'false'}
          >
            {m(formatMoneyWithCurrency(summary.total_assets, displayCur))}
          </div>
        </div>
        <div className="mt-4 grid grid-cols-2 gap-2 border-t border-[var(--hairline)] pt-2.5 text-[length:var(--text-xs)]">
          <div>
            <div className="text-[var(--ink-faint)]">{t('portfolio.marketValueLabel')}</div>
            <div className="mt-0.5 font-mono font-medium text-[var(--ink)] num">
              {m(formatMoneyWithCurrency(summary.total_market_value, displayCur))}
            </div>
          </div>
          <div>
            <div className="text-[var(--ink-faint)]">{t('portfolio.availableCashLabel')}</div>
            <div className="mt-0.5 font-mono font-medium text-[var(--ink)] num">
              {m(formatMoneyWithCurrency(summary.available_cash, displayCur))}
            </div>
          </div>
        </div>
        <div
          className="mt-2 border-t border-[var(--hairline)] pt-1.5 text-[length:var(--text-xs)] text-[var(--ink-faint)] num"
          data-testid="portfolio-fx-basis-note"
        >
          {t('portfolio.fxBasisSummary', {
            currency: displayCur,
            asOf: summary.fx_as_of || '—',
            source: summary.fx_source || '—',
          })}
        </div>
      </div>

      <div className="moss-card flex items-center gap-4 p-4">
        <div className="relative h-24 w-24 shrink-0" data-testid="portfolio-donut-wrap">
          <svg
            viewBox="0 0 96 96"
            width="96"
            height="96"
            aria-label={t('portfolio.positionLevelTitle')}
          >
            <circle
              cx="48"
              cy="48"
              r={donutRadius}
              fill="none"
              stroke="var(--surface-sunk)"
              strokeWidth="10"
            />
            <circle
              cx="48"
              cy="48"
              r={donutRadius}
              fill="none"
              stroke="var(--accent)"
              strokeWidth="10"
              strokeLinecap="round"
              strokeDasharray={`${donutFill} ${donutCirc}`}
              transform="rotate(-90 48 48)"
            />
          </svg>
          <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
            <span className="font-mono text-[0.82rem] font-semibold text-[var(--ink)] num">
              {summary.position_ratio_pct}%
            </span>
          </div>
        </div>
        <div className="flex min-w-0 flex-col gap-1">
          <span className="eyebrow">{t('portfolio.positionLevelTitle')}</span>
          <div
            className="text-[0.9rem] font-semibold text-[var(--ink)]"
            data-testid="portfolio-position-cheng"
          >
            {posLevelLabel}
          </div>
          <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
            {t('portfolio.positionsEntriesSummary', {
              positions: summary.positions_count,
              trades: summary.trades_count,
            })}
          </div>
        </div>
      </div>

      <div className="moss-card selectable flex flex-col justify-between p-4">
        <div className="grid grid-cols-2 gap-3">
          <div>
            <span className="eyebrow">{t('portfolio.todayPnlLabel')}</span>
            <div
              className={`mt-1.5 font-mono text-[1.06rem] font-semibold num ${resolvePortfolioPnlClass(
                summary.today_estimated_pnl,
                colorScheme,
              )}`}
            >
              {maskAmounts
                ? m('')
                : `${
                    Number(summary.today_estimated_pnl) > 0
                      ? '▲ '
                      : Number(summary.today_estimated_pnl) < 0
                        ? '▼ '
                        : ''
                  }${formatSignedMoney(summary.today_estimated_pnl, displayCur)}`}
            </div>
            <div
              className={`font-mono text-[length:var(--text-xs)] num ${resolvePortfolioPnlClass(
                summary.today_estimated_pnl_pct,
                colorScheme,
              )}`}
            >
              {formatSignedPct(summary.today_estimated_pnl_pct)}
            </div>
          </div>
          <div>
            <span className="eyebrow">{t('portfolio.unrealizedPnlLabel')}</span>
            <div
              className={`mt-1.5 font-mono text-[1.06rem] font-semibold num ${resolvePortfolioPnlClass(
                summary.total_unrealized_pnl,
                colorScheme,
              )}`}
            >
              {maskAmounts
                ? m('')
                : `${
                    Number(summary.total_unrealized_pnl) > 0
                      ? '▲ '
                      : Number(summary.total_unrealized_pnl) < 0
                        ? '▼ '
                        : ''
                  }${formatSignedMoney(summary.total_unrealized_pnl, displayCur)}`}
            </div>
            <div
              className={`font-mono text-[length:var(--text-xs)] num ${resolvePortfolioPnlClass(
                summary.total_unrealized_pnl_pct,
                colorScheme,
              )}`}
            >
              {formatSignedPct(summary.total_unrealized_pnl_pct)}
            </div>
          </div>
        </div>
        <div className="mt-3 border-t border-[var(--hairline)] pt-2 text-[length:var(--text-xs)] text-[var(--ink-soft)] font-mono num">
          <div>
            {t('portfolio.realizedDividendLabel', {
              realized: m(formatSignedMoney(summary.total_realized_pnl, displayCur)),
              dividend: m(formatMoneyWithCurrency(summary.total_dividend_income, displayCur)),
            })}
          </div>
          <div className="mt-1 font-sans text-[var(--ink-faint)]">
            {t('portfolio.cashFlowPnlNote')}
          </div>
        </div>
      </div>
    </section>
  );
};
