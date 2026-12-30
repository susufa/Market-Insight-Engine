import React from 'react';
import type { IndicatorRow, MacroCalendarEventItem, MajorNewsEventDay } from '../types';
import { useI18n } from '../i18n/I18nContext';
import { fmtAmount, fmtPct, fmtPrice, fmtVolume, isNum } from '../lib/format';

export interface ChartOverlayTooltipProps {
  hoverBar: IndicatorRow;
  tooltipStyle: React.CSSProperties;
  tooltipValueColor: string;
  tooltipChange: number | null;
  fmtBarTs: (ts: string, short: boolean) => string;
  heroCurrency: string;
  isIntraday: boolean;
  showVwap: boolean;
  legendItems: Array<{ label: string; value: string }>;
  eventBucket?: MajorNewsEventDay;
  calendarEvents?: MacroCalendarEventItem[];
}

export const ChartOverlayTooltip: React.FC<ChartOverlayTooltipProps> = ({
  hoverBar,
  tooltipStyle,
  tooltipValueColor,
  tooltipChange,
  fmtBarTs,
  heroCurrency,
  isIntraday,
  showVwap,
  legendItems,
  eventBucket,
  calendarEvents,
}) => {
  const { locale, t } = useI18n();

  return (
    <div className="chart-tooltip" style={tooltipStyle}>
      <div className="tip-row">
        <span className="tip-row__k">{t('chart.tipDate')}</span>
        <span className="tip-row__v" data-testid="tooltip-ts-val">
          {fmtBarTs(hoverBar.ts, false)}
        </span>
      </div>
      <div className="tip-sep" />
      <div className="tip-row">
        <span className="tip-row__k">{t('chart.tipOpen')}</span>
        <span className="tip-row__v">{fmtPrice(hoverBar.open)}</span>
      </div>
      <div className="tip-row">
        <span className="tip-row__k">{t('chart.tipHigh')}</span>
        <span className="tip-row__v">{fmtPrice(hoverBar.high)}</span>
      </div>
      <div className="tip-row">
        <span className="tip-row__k">{t('chart.tipLow')}</span>
        <span className="tip-row__v">{fmtPrice(hoverBar.low)}</span>
      </div>
      <div className="tip-row">
        <span className="tip-row__k">{t('chart.tipClose')}</span>
        <span
          className="tip-row__v"
          data-testid="tooltip-close-val"
          style={{ color: tooltipValueColor }}
        >
          {fmtPrice(hoverBar.close)}
        </span>
      </div>
      <div className="tip-row">
        <span className="tip-row__k">{t('chart.tipChange')}</span>
        <span
          className="tip-row__v"
          data-testid="tooltip-change-val"
          style={{ color: tooltipValueColor }}
        >
          {fmtPct(tooltipChange)}
        </span>
      </div>
      <div className="tip-sep" />
      <div className="tip-row">
        <span className="tip-row__k">{t('chart.tipVolume')}</span>
        <span className="tip-row__v">{fmtVolume(hoverBar.volume, locale)}</span>
      </div>
      {isNum(hoverBar.amount) && (
        <div className="tip-row">
          <span className="tip-row__k">{t('chart.tipAmount')}</span>
          <span className="tip-row__v">{fmtAmount(hoverBar.amount, locale, heroCurrency)}</span>
        </div>
      )}
      {isIntraday && showVwap && isNum(hoverBar.vwap) && (
        <div className="tip-row" data-testid="tooltip-vwap-row">
          <span className="tip-row__k">{t('chart.tipVwap')}</span>
          <span className="tip-row__v" data-testid="tooltip-vwap-val">
            {fmtPrice(hoverBar.vwap)}
          </span>
        </div>
      )}
      {legendItems.map((item) => (
        <div className="tip-row" key={item.label}>
          <span className="tip-row__k">{item.label}</span>
          <span className="tip-row__v">{item.value}</span>
        </div>
      ))}
      {eventBucket && (
        <>
          <div className="tip-sep" />
          <div className="flex flex-col gap-0.5 pt-0.5 text-[length:var(--text-xs)]">
            <span className="font-semibold text-[var(--accent-text)]">
              {eventBucket.highest_importance} · {eventBucket.events[0]?.title.slice(0, 32)}
            </span>
          </div>
        </>
      )}
      {calendarEvents && calendarEvents.length > 0 && (
        <>
          <div className="tip-sep" />
          <div className="flex flex-col gap-0.5 pt-0.5 text-[length:var(--text-xs)]">
            {calendarEvents.slice(0, 2).map((ev) => (
              <div key={ev.event_key} className="flex flex-col">
                <span className="font-semibold text-[var(--info-ink)]">
                  ◆ {ev.local_time} · {ev.title.slice(0, 34)}
                </span>
                <span className="font-mono text-[var(--ink-muted)] num">
                  {`${t('chart.calendarPrev')} ${ev.previous ?? '—'} · ${t('chart.calendarFcst')} ${ev.forecast ?? '—'} · ${t('chart.calendarActual')} ${ev.actual ?? '—'}`}
                </span>
              </div>
            ))}
          </div>
        </>
      )}
    </div>
  );
};
