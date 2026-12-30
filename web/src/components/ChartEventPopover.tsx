import React from 'react';
import { X } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { clamp } from '../lib/format';
import { resolveNewsSentimentDeltaClass } from '../lib/newsUtils';
import type { MajorNewsEventDay } from '../types';

export interface ChartEventPopoverProps {
  pinnedEvent: { day: MajorNewsEventDay; x: number; y: number };
  containerWidth: number;
  containerHeight: number;
  onClose: () => void;
  onOpenNewsEvent?: (newsId: string) => void;
}

export const ChartEventPopover: React.FC<ChartEventPopoverProps> = ({
  pinnedEvent,
  containerWidth,
  containerHeight,
  onClose,
  onOpenNewsEvent,
}) => {
  const { t } = useI18n();

  return (
    <div
      data-testid="chart-event-popover"
      className="absolute z-20 flex w-[21rem] max-w-[90%] flex-col gap-2 rounded-lg border border-[var(--line-strong)] bg-[var(--surface-elevated)] p-3"
      style={{
        left: clamp(pinnedEvent.x - 160, 10, Math.max(10, containerWidth - 346)),
        top: clamp(pinnedEvent.y - 110, 28, Math.max(28, containerHeight - 190)),
        backdropFilter: 'none',
        boxShadow: 'var(--shadow-pop)',
      }}
    >
      <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-1.5">
        <span className="font-mono text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
          {t('chart.eventsCardTitle', {
            date: pinnedEvent.day.trade_date,
            count: pinnedEvent.day.event_count,
          })}
        </span>
        <button
          type="button"
          className="icon-btn h-5 w-5"
          data-testid="chart-event-popover-close"
          aria-label={t('chart.eventsCloseAria')}
          onClick={onClose}
        >
          <X size={11} />
        </button>
      </div>
      <div className="flex max-h-[12rem] flex-col gap-2 overflow-y-auto">
        {pinnedEvent.day.events.map((ev) => (
          <div
            key={ev.news_id}
            className="flex flex-col gap-1.5 rounded border border-[var(--hairline)] bg-[var(--surface-sunk)] p-2"
          >
            <div className="flex flex-wrap items-center justify-between gap-1 text-[0.75rem]">
              <div className="flex items-center gap-1">
                <span
                  className={`chip ${
                    ev.importance_level === 'P0'
                      ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)] font-semibold'
                      : 'chip--quiet'
                  }`}
                >
                  {ev.importance_level}
                </span>
                <span className="font-mono text-[var(--ink-soft)] num">
                  {Math.round(ev.credibility_score)}/100
                </span>
              </div>
              <span className={`delta ${resolveNewsSentimentDeltaClass(ev.sentiment)}`}>
                {ev.sentiment === 'bullish'
                  ? t('news.sentBullish')
                  : ev.sentiment === 'bearish'
                    ? t('news.sentBearish')
                    : t('news.sentNeutral')}
              </span>
            </div>
            <div className="text-[length:var(--text-xs)] font-medium leading-snug text-[var(--ink)]">
              {ev.title}
            </div>
            <div className="flex items-center justify-between gap-2 pt-0.5">
              <span className="truncate text-[0.75rem] text-[var(--ink-faint)]">
                {ev.source_name}
                {ev.published_at ? ` · ${ev.published_at.slice(0, 16).replace('T', ' ')}` : ''}
              </span>
              {onOpenNewsEvent && (
                <button
                  type="button"
                  data-testid={`chart-event-jump-${ev.news_id}`}
                  className="btn btn--primary h-6 px-2 text-[length:var(--text-xs)]"
                  onClick={() => {
                    onClose();
                    onOpenNewsEvent(ev.news_id);
                  }}
                >
                  {t('chart.eventsJumpBtn')}
                </button>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
};
