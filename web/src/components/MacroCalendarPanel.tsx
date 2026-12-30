import React, { useCallback, useEffect, useState } from 'react';
import { CalendarDays, RefreshCw } from 'lucide-react';
import { fetchMacroCalendar, refreshMacroCalendar } from '../api';
import { useI18n } from '../i18n/I18nContext';
import { emitToast } from '../hooks/useToast';
import type { MacroCalendarEventItem } from '../types';

export interface MacroCalendarPanelProps {
  onSelectMarketSymbol: (symbol: string) => void;
}

const TIMEZONES = [
  'Asia/Shanghai',
  'America/New_York',
  'Europe/London',
  'Asia/Tokyo',
  'UTC',
] as const;

export const MacroCalendarPanel: React.FC<MacroCalendarPanelProps> = ({
  onSelectMarketSymbol,
}) => {
  const { t } = useI18n();
  const [events, setEvents] = useState<MacroCalendarEventItem[]>([]);
  const [category, setCategory] = useState<string>('');
  const [tz, setTz] = useState<string>('Asia/Shanghai');
  const [watchlistOnly, setWatchlistOnly] = useState(false);
  const [startDate, setStartDate] = useState('');
  const [endDate, setEndDate] = useState('');
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const loadCalendar = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetchMacroCalendar({
        category: category || undefined,
        watchlist_only: watchlistOnly || undefined,
        tz,
        start_date: startDate || undefined,
        end_date: endDate || undefined,
        limit: 200,
      });
      setEvents(res.items ?? []);
    } catch {
      setEvents([]);
    } finally {
      setLoading(false);
    }
  }, [category, tz, watchlistOnly, startDate, endDate]);

  useEffect(() => {
    void loadCalendar();
  }, [loadCalendar]);

  const handleRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    try {
      const res = await refreshMacroCalendar();
      emitToast({
        message: t('cal.refreshedToast', { count: res.upserted_count }),
        variant: 'success',
      });
      await loadCalendar();
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      emitToast({ message: msg, variant: 'error' });
    } finally {
      setRefreshing(false);
    }
  };

  const categoryLabel = (cat: string) => {
    if (cat === 'central_bank') return t('cal.catCentralBank');
    if (cat === 'earnings') return t('cal.catEarnings');
    return t('cal.catMacroData');
  };

  const importanceChip = (imp: string) => {
    if (imp === 'high') return { cls: 'chip--danger', label: t('cal.impHigh') };
    if (imp === 'low') return { cls: 'chip--quiet', label: t('cal.impLow') };
    return { cls: 'chip--warn', label: t('cal.impMedium') };
  };

  return (
    <section
      className="flex flex-1 min-h-0 flex-col gap-3 rounded-xl border border-[var(--hairline)] bg-[var(--surface)] p-4"
      data-testid="macro-calendar-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h2 className="inline-flex items-center gap-2 text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            <CalendarDays size={16} className="text-[var(--info-ink)]" aria-hidden="true" />
            <span>{t('cal.title')}</span>
          </h2>
          <p className="mt-0.5 text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('cal.subtitle')}
          </p>
        </div>

        <button
          type="button"
          className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
          data-testid="macro-calendar-refresh-btn"
          onClick={() => void handleRefresh()}
          disabled={refreshing || loading}
        >
          <RefreshCw size={12} className={refreshing ? 'spin' : undefined} aria-hidden="true" />
          <span>{refreshing ? t('cal.refreshingBtn') : t('cal.refreshBtn')}</span>
        </button>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <div className="seg seg--compact" role="tablist" aria-label={t('cal.colCategory')}>
          {[
            { id: '', label: t('cal.filterCategoryAll') },
            { id: 'central_bank', label: t('cal.catCentralBank') },
            { id: 'macro_data', label: t('cal.catMacroData') },
            { id: 'earnings', label: t('cal.catEarnings') },
          ].map((opt) => (
            <button
              key={opt.id || 'all'}
              type="button"
              role="tab"
              aria-selected={category === opt.id}
              data-active={category === opt.id}
              className="seg__item whitespace-nowrap"
              onClick={() => setCategory(opt.id)}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <label className="inline-flex items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
          <span>{t('cal.tzLabel')}</span>
          <select
            className="select h-7 w-auto py-0 text-[length:var(--text-xs)]"
            aria-label={t('cal.tzLabel')}
            value={tz}
            onChange={(e) => setTz(e.target.value)}
            data-testid="macro-calendar-tz-select"
          >
            {TIMEZONES.map((zone) => (
              <option key={zone} value={zone}>
                {zone}
              </option>
            ))}
          </select>
        </label>

        <input
          type="date"
          aria-label="start date"
          className="input h-7 w-auto py-0 text-[length:var(--text-xs)]"
          value={startDate}
          onChange={(e) => setStartDate(e.target.value)}
        />
        <span className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">—</span>
        <input
          type="date"
          aria-label="end date"
          className="input h-7 w-auto py-0 text-[length:var(--text-xs)]"
          value={endDate}
          onChange={(e) => setEndDate(e.target.value)}
        />

        <label className="inline-flex cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
          <input
            type="checkbox"
            checked={watchlistOnly}
            onChange={(e) => setWatchlistOnly(e.target.checked)}
            data-testid="macro-calendar-watchlist-only"
          />
          <span>{t('cal.watchlistOnly')}</span>
        </label>
      </div>

      {!loading && events.length === 0 ? (
        <div
          className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-soft)] px-4 py-6 text-center text-[length:var(--text-xs)]"
          data-testid="macro-calendar-empty"
        >
          <p className="font-semibold text-[var(--ink)]">{t('cal.emptyTitle')}</p>
          <p className="mt-1 text-[var(--ink-muted)]">{t('cal.emptyDesc')}</p>
        </div>
      ) : (
        <div className="min-h-0 flex-1 overflow-auto rounded-lg border border-[var(--hairline)]">
          <table className="w-full border-collapse text-left text-[length:var(--text-xs)]">
            <thead className="sticky top-0 bg-[var(--surface-elevated)] text-[var(--ink-muted)]">
              <tr className="border-b border-[var(--hairline)]">
                <th className="px-3 py-2 font-medium">{t('cal.colDateTime')}</th>
                <th className="px-3 py-2 font-medium">{t('cal.colCategory')}</th>
                <th className="px-3 py-2 font-medium">{t('cal.colTitle')}</th>
                <th className="px-3 py-2 font-medium">{t('cal.colMarket')}</th>
                <th className="px-3 py-2 text-right font-medium">{t('cal.colPrevious')}</th>
                <th className="px-3 py-2 text-right font-medium">{t('cal.colForecast')}</th>
                <th className="px-3 py-2 text-right font-medium">{t('cal.colActual')}</th>
                <th className="px-3 py-2 text-right font-medium">{t('cal.colImportance')}</th>
              </tr>
            </thead>
            <tbody>
              {events.map((ev) => {
                const imp = importanceChip(ev.importance);
                return (
                  <tr
                    key={ev.event_key}
                    className="border-b border-[var(--hairline)]/70 hover:bg-[var(--surface-soft)]"
                  >
                    <td className="whitespace-nowrap px-3 py-2 font-mono text-[var(--ink)] num">
                      {ev.local_date} {ev.local_time}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2">
                      <span className="chip chip--quiet">{categoryLabel(ev.category)}</span>
                    </td>
                    <td className="px-3 py-2 text-[var(--ink)]">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{ev.title}</span>
                        {ev.symbol && (
                          <button
                            type="button"
                            className="chip chip--info font-mono hover:underline"
                            aria-label={t('cal.jumpToSymbolAria', { symbol: ev.symbol })}
                            onClick={() => onSelectMarketSymbol(ev.symbol as string)}
                          >
                            {ev.symbol}
                          </button>
                        )}
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 font-mono text-[var(--ink-muted)]">
                      {ev.country_or_market}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-[var(--ink-muted)] num">
                      {ev.previous ?? '—'}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-right font-mono text-[var(--ink)] num">
                      {ev.forecast ?? '—'}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-right font-mono font-semibold text-[var(--info-ink)] num">
                      {ev.actual ?? '—'}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2 text-right">
                      <span className={`chip ${imp.cls}`}>{imp.label}</span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};
