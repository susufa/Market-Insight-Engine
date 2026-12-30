import React, { useCallback, useEffect, useState } from 'react';
import { RefreshCw, BarChart2, Layers } from 'lucide-react';
import { fetchConstituents, fetchFundamentals, refreshFundamentals } from '../api';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import { emitToast } from '../hooks/useToast';
import type {
  ConstituentsResponse,
  FundamentalsResponse,
  PercentileStatusReason,
  ValuationPercentileItem,
} from '../types';

export interface FundamentalsTabProps {
  symbol: string;
  onSelectSymbol?: (symbol: string) => void;
}

function fmtMetric(val: number | null | undefined, digits = 2, suffix = ''): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  return `${val.toFixed(digits)}${suffix}`;
}

function fmtCap(val: number | null | undefined, currency: string): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  if (val >= 1e12) return `${(val / 1e12).toFixed(2)}T ${currency}`;
  if (val >= 1e8) return `${(val / 1e8).toFixed(1)}亿 ${currency}`;
  if (val >= 1e6) return `${(val / 1e6).toFixed(1)}M ${currency}`;
  return `${val.toFixed(0)} ${currency}`;
}

function reasonToKey(reason: PercentileStatusReason): TranslationKey {
  switch (reason) {
    case 'negative_earnings':
      return 'fund.reasonNegativeEarnings';
    case 'negative_book_value':
      return 'fund.reasonNegativeBookValue';
    case 'insufficient_history':
      return 'fund.reasonInsufficientHistory';
    default:
      return 'fund.reasonMissingMetric';
  }
}

export const FundamentalsTab: React.FC<FundamentalsTabProps> = ({ symbol, onSelectSymbol }) => {
  const { t } = useI18n();
  const [data, setData] = useState<FundamentalsResponse | null>(null);
  const [constituents, setConstituents] = useState<ConstituentsResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const loadAll = useCallback(async (sym: string) => {
    if (!sym) return;
    setLoading(true);
    try {
      const [fundRes, constRes] = await Promise.all([
        fetchFundamentals(sym),
        fetchConstituents(sym).catch(() => null),
      ]);
      setData(fundRes);
      setConstituents(constRes);
    } catch {
      setData(null);
      setConstituents(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll(symbol);
  }, [symbol, loadAll]);

  const handleRefresh = async () => {
    if (!symbol || refreshing) return;
    setRefreshing(true);
    try {
      const updated = await refreshFundamentals(symbol);
      setData(updated);
      const constRes = await fetchConstituents(symbol).catch(() => null);
      setConstituents(constRes);
      emitToast({
        message: t('fund.refreshedToast', { symbol }),
        variant: 'success',
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      emitToast({ message: msg, variant: 'error' });
    } finally {
      setRefreshing(false);
    }
  };

  const snap = data?.snapshot ?? null;
  const currency = data?.currency ?? 'CNY';

  const percentileEntries: Array<{ key: string; labelKey: TranslationKey; item?: ValuationPercentileItem }> = [
    { key: 'pe_3y', labelKey: 'fund.pctPe3y', item: data?.percentiles?.pe_3y },
    { key: 'pe_5y', labelKey: 'fund.pctPe5y', item: data?.percentiles?.pe_5y },
    { key: 'pb_3y', labelKey: 'fund.pctPb3y', item: data?.percentiles?.pb_3y },
    { key: 'pb_5y', labelKey: 'fund.pctPb5y', item: data?.percentiles?.pb_5y },
  ];

  const metrics: Array<{ label: string; value: string }> = [
    { label: t('fund.peTtm'), value: fmtMetric(snap?.pe_ttm, 2, '×') },
    { label: t('fund.pb'), value: fmtMetric(snap?.pb, 2, '×') },
    { label: t('fund.psTtm'), value: fmtMetric(snap?.ps_ttm, 2, '×') },
    { label: t('fund.divYield'), value: fmtMetric(snap?.dividend_yield, 2, '%') },
    { label: t('fund.roe'), value: fmtMetric(snap?.roe, 2, '%') },
    { label: t('fund.revYoy'), value: fmtMetric(snap?.revenue_yoy, 2, '%') },
    { label: t('fund.niYoy'), value: fmtMetric(snap?.net_income_yoy, 2, '%') },
    { label: t('fund.eps'), value: fmtMetric(snap?.eps_ttm, 2) },
    { label: t('fund.bvps'), value: fmtMetric(snap?.bvps, 2) },
    { label: t('fund.marketCap'), value: fmtCap(snap?.market_cap, currency) },
    { label: t('fund.floatCap'), value: fmtCap(snap?.float_market_cap, currency) },
  ];

  return (
    <div className="flex flex-col gap-3" data-testid="fundamentals-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <BarChart2 size={14} className="text-[var(--info-ink)]" aria-hidden="true" />
          <h3 className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
            {t('fund.title')}
          </h3>
          {snap?.as_of_date && (
            <span className="chip chip--quiet num">
              {t('fund.asOfLabel', { date: snap.as_of_date })}
            </span>
          )}
        </div>
        <button
          type="button"
          className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
          data-testid="fundamentals-refresh-btn"
          onClick={() => void handleRefresh()}
          disabled={refreshing || loading}
        >
          <RefreshCw size={12} className={refreshing ? 'spin' : undefined} aria-hidden="true" />
          <span>{refreshing ? t('fund.refreshingBtn') : t('fund.refreshBtn')}</span>
        </button>
      </div>

      {!loading && !data?.has_snapshot && (
        <div
          className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-soft)] px-3 py-3 text-[length:var(--text-xs)]"
          data-testid="fundamentals-empty"
        >
          <p className="font-semibold text-[var(--ink)]">{t('fund.emptyTitle')}</p>
          <p className="mt-1 text-[var(--ink-muted)]">{t('fund.emptyDesc')}</p>
        </div>
      )}

      {data?.has_snapshot && (
        <>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4 lg:grid-cols-6">
            {metrics.map((m) => (
              <div
                key={m.label}
                className="rounded-md border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-1.5"
              >
                <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">{m.label}</div>
                <div className="mt-0.5 font-mono text-[length:var(--text-sm)] font-semibold text-[var(--ink)] num">
                  {m.value}
                </div>
              </div>
            ))}
          </div>

          <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface)] p-3">
            <div className="mb-2 text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
              {t('fund.pctTitle')}
            </div>
            <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
              {percentileEntries.map(({ key, labelKey, item }) => {
                const isOk = item?.status_reason === 'ok' && item.percentile !== null;
                const pct = isOk ? Math.max(0, Math.min(100, item.percentile ?? 0)) : 0;
                const band = item?.band ?? null;
                const bandCls =
                  band === 'undervalued'
                    ? 'chip--info'
                    : band === 'elevated'
                      ? 'chip--warn'
                      : 'chip--quiet';
                const bandLabel =
                  band === 'undervalued'
                    ? t('fund.bandUndervalued')
                    : band === 'elevated'
                      ? t('fund.bandElevated')
                      : t('fund.bandFair');
                const barColor =
                  band === 'undervalued'
                    ? 'var(--info-ink)'
                    : band === 'elevated'
                      ? 'var(--warn-ink)'
                      : 'var(--ink-muted)';
                return (
                  <div
                    key={key}
                    className="flex flex-col gap-1 rounded-md border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-2"
                    data-testid={`fund-pct-${key}`}
                  >
                    <div className="flex items-center justify-between gap-2 text-[length:var(--text-xs)]">
                      <span className="font-medium text-[var(--ink)]">{t(labelKey)}</span>
                      {isOk ? (
                        <div className="flex items-center gap-1.5">
                          <span className="font-mono font-semibold text-[var(--ink)] num">
                            {pct.toFixed(1)}%
                          </span>
                          <span className={`chip ${bandCls}`}>{bandLabel}</span>
                        </div>
                      ) : (
                        <span className="chip chip--quiet" data-testid={`fund-pct-degraded-${key}`}>
                          {t(reasonToKey(item?.status_reason ?? 'missing_metric'))}
                        </span>
                      )}
                    </div>
                    <div
                      className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--line)]"
                      role="progressbar"
                      aria-label={t(labelKey)}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={isOk ? Math.round(pct) : undefined}
                    >
                      <div
                        className="h-full rounded-full transition-[width] duration-200"
                        style={{
                          width: isOk ? `${pct}%` : '0%',
                          background: barColor,
                        }}
                      />
                    </div>
                    {isOk && (
                      <div className="font-mono text-[length:var(--text-xs)] text-[var(--ink-muted)] num">
                        {t('fund.pctRange', {
                          min: fmtMetric(item?.min_value, 1),
                          med: fmtMetric(item?.median_value, 1),
                          max: fmtMetric(item?.max_value, 1),
                        })}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
        </>
      )}

      <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface)] p-3">
        <div className="mb-2 flex items-center justify-between gap-2">
          <span className="inline-flex items-center gap-1.5 text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
            <Layers size={13} className="text-[var(--ink-muted)]" aria-hidden="true" />
            {t('fund.constTitle')}
          </span>
          {constituents?.effective_date && (
            <span className="chip chip--quiet num">{constituents.effective_date}</span>
          )}
        </div>
        {!constituents || constituents.items.length === 0 ? (
          <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('fund.constEmpty')}
          </p>
        ) : (
          <div className="max-h-44 overflow-auto">
            <table className="w-full border-collapse text-left text-[length:var(--text-xs)]">
              <thead>
                <tr className="border-b border-[var(--hairline)] text-[var(--ink-muted)]">
                  <th className="py-1 pr-2 font-medium">{t('fund.constColSymbol')}</th>
                  <th className="py-1 pr-2 font-medium">{t('fund.constColName')}</th>
                  <th className="py-1 pr-2 text-right font-medium">{t('fund.constColWeight')}</th>
                  <th className="py-1 text-right font-medium">{t('fund.constColStatus')}</th>
                </tr>
              </thead>
              <tbody>
                {constituents.items.slice(0, 50).map((it) => {
                  const statusCls =
                    it.change_type === 'added'
                      ? 'chip--info'
                      : it.change_type === 'removed'
                        ? 'chip--warn'
                        : 'chip--quiet';
                  const statusLabel =
                    it.change_type === 'added'
                      ? t('fund.constAdded')
                      : it.change_type === 'removed'
                        ? t('fund.constRemoved')
                        : t('fund.constHeld');
                  return (
                    <tr
                      key={`${it.constituent_symbol}-${it.change_type}`}
                      className="border-b border-[var(--hairline)]/60"
                    >
                      <td className="py-1 pr-2 font-mono">
                        {onSelectSymbol ? (
                          <button
                            type="button"
                            className="text-[var(--info-ink)] hover:underline"
                            onClick={() => onSelectSymbol(it.constituent_symbol)}
                          >
                            {it.constituent_symbol}
                          </button>
                        ) : (
                          <span className="text-[var(--ink)]">{it.constituent_symbol}</span>
                        )}
                      </td>
                      <td className="py-1 pr-2 text-[var(--ink-soft)]">{it.constituent_name}</td>
                      <td className="py-1 pr-2 text-right font-mono text-[var(--ink)] num">
                        {fmtMetric(it.weight_pct, 2, '%')}
                      </td>
                      <td className="py-1 text-right">
                        <span className={`chip ${statusCls}`}>{statusLabel}</span>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};
