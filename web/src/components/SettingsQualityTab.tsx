import React, { useCallback, useEffect, useState } from 'react';
import { CheckCircle2, RefreshCw, RotateCcw, ShieldAlert, Trash2 } from 'lucide-react';
import {
  dismissQuarantinedRecord,
  fetchQualityReports,
  fetchQualitySummary,
  fetchQuarantineRecords,
  refetchQuarantinedRecord,
  releaseQuarantinedRecord,
} from '../api';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type {
  QualityReportItem,
  QualitySummaryResponse,
  QuarantineRecordItem,
} from '../types';

function formatTsShort(iso?: string | null): string {
  if (!iso) return '—';
  return iso.slice(0, 19).replace('T', ' ').replace('Z', '');
}

export const SettingsQualityTab: React.FC = () => {
  const { locale, t } = useI18n();
  const [summary, setSummary] = useState<QualitySummaryResponse | null>(null);
  const [reports, setReports] = useState<QualityReportItem[]>([]);
  const [quarantine, setQuarantine] = useState<QuarantineRecordItem[]>([]);
  const [statusFilter, setStatusFilter] = useState<'QUARANTINED' | 'ALL'>('QUARANTINED');
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<FriendlyError | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [sum, reps, quar] = await Promise.all([
        fetchQualitySummary(),
        fetchQualityReports({ limit: 30 }).catch(() => ({ items: [], total: 0 })),
        fetchQuarantineRecords({ status: statusFilter, limit: 30 }).catch(() => ({
          items: [],
          total: 0,
        })),
      ]);
      if (sum) setSummary(sum);
      setReports(reps.items ?? []);
      setQuarantine(quar.items ?? []);
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setLoading(false);
    }
  }, [locale, statusFilter]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleRefetch = async (rec: QuarantineRecordItem) => {
    if (busyId) return;
    setBusyId(rec.quarantine_id);
    setNotice(null);
    setError(null);
    try {
      const res = await refetchQuarantinedRecord(rec.quarantine_id);
      setNotice(
        t('settings.dq.refetchDone', {
          symbol: rec.symbol,
          taskId: res.task_id ?? 'queued',
        }),
      );
      await loadAll();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyId(null);
    }
  };

  const handleRelease = async (rec: QuarantineRecordItem) => {
    if (busyId) return;
    setBusyId(rec.quarantine_id);
    setNotice(null);
    setError(null);
    try {
      const res = await releaseQuarantinedRecord(rec.quarantine_id);
      setNotice(
        t('settings.dq.releaseDone', {
          symbol: rec.symbol,
          rows: res.released_rows,
        }),
      );
      await loadAll();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyId(null);
    }
  };

  const handleDismiss = async (rec: QuarantineRecordItem) => {
    if (busyId) return;
    setBusyId(rec.quarantine_id);
    setNotice(null);
    setError(null);
    try {
      await dismissQuarantinedRecord(rec.quarantine_id);
      setNotice(t('settings.dq.dismissDone', { symbol: rec.symbol }));
      await loadAll();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="flex flex-col gap-3.5" data-testid="settings-panel-quality">
      <div className="moss-card p-4 gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
          <div className="flex flex-col gap-0.5">
            <div className="flex items-center gap-2">
              <ShieldAlert size={15} style={{ color: 'var(--accent)' }} />
              <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                {t('settings.dq.title')}
              </span>
            </div>
            <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('settings.dq.subtitle')}
            </span>
          </div>
          <button
            type="button"
            className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
            data-testid="dq-refresh-btn"
            disabled={loading}
            onClick={() => void loadAll()}
          >
            <RefreshCw size={12} className={loading ? 'spin' : undefined} />
            <span>{t('settings.dq.refreshBtn')}</span>
          </button>
        </div>

        <div className="grid grid-cols-2 gap-2.5 md:grid-cols-5">
          <div className="provider-card">
            <span className="eyebrow">{t('settings.dq.totalReports')}</span>
            <div className="num mt-1 text-[length:var(--text-base)] font-semibold text-[var(--ink)]">
              {summary ? summary.total_reports : '—'}
            </div>
          </div>
          <div className="provider-card">
            <span className="eyebrow">{t('settings.dq.passCount')}</span>
            <div className="num mt-1 text-[length:var(--text-base)] font-semibold text-market-green">
              {summary ? summary.pass_count : '—'}
            </div>
          </div>
          <div className="provider-card">
            <span className="eyebrow">{t('settings.dq.warningCount')}</span>
            <div className="num mt-1 text-[length:var(--text-base)] font-semibold text-[var(--accent)]">
              {summary ? summary.warning_count : '—'}
            </div>
          </div>
          <div className="provider-card">
            <span className="eyebrow">{t('settings.dq.rejectCount')}</span>
            <div className="num mt-1 text-[length:var(--text-base)] font-semibold text-market-red">
              {summary ? summary.reject_count : '—'}
            </div>
          </div>
          <div className="provider-card">
            <span className="eyebrow">{t('settings.dq.activeQuarantine')}</span>
            <div className="num mt-1 text-[length:var(--text-base)] font-semibold text-[var(--ink)]">
              {summary ? summary.active_quarantine_count : '—'}
            </div>
          </div>
        </div>

        {notice && (
          <div className="note note--info" data-testid="dq-action-notice">
            <span>{notice}</span>
          </div>
        )}
        {error && (
          <div className="note note--warn" data-testid="dq-action-error">
            <span>{error.title}: {error.message}</span>
          </div>
        )}
      </div>

      <div className="moss-card p-4 gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2">
          <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
            {t('settings.dq.quarantineTitle')}
          </span>
          <div className="seg seg--compact">
            <button
              type="button"
              className="seg__item"
              data-testid="quarantine-filter-active"
              data-active={statusFilter === 'QUARANTINED'}
              onClick={() => setStatusFilter('QUARANTINED')}
            >
              {t('settings.dq.filterQuarantined')}
            </button>
            <button
              type="button"
              className="seg__item"
              data-testid="quarantine-filter-all"
              data-active={statusFilter === 'ALL'}
              onClick={() => setStatusFilter('ALL')}
            >
              {t('settings.dq.filterAll')}
            </button>
          </div>
        </div>

        {quarantine.length === 0 ? (
          <div
            className="flex items-center gap-2 py-3 text-[length:var(--text-xs)] text-[var(--ink-faint)]"
            data-testid="quarantine-empty-state"
          >
            <CheckCircle2 size={14} className="text-market-green shrink-0" />
            <span>{t('settings.dq.quarantineEmpty')}</span>
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            {quarantine.map((rec) => {
              const isBusy = busyId === rec.quarantine_id;
              const isPending = rec.status === 'QUARANTINED';
              return (
                <div
                  key={rec.quarantine_id}
                  className="provider-card flex flex-col gap-2"
                  data-testid={`quarantine-row-${rec.quarantine_id}`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-mono text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                        {rec.symbol}
                      </span>
                      <span className="chip num">{rec.timeframe}</span>
                      <span className="chip">{rec.provider_id || rec.market}</span>
                      <span className="chip num">
                        {rec.row_count} {t('settings.dq.rowsUnit')}
                      </span>
                      <span className={`chip ${isPending ? 'chip--warn' : 'chip--ok'}`}>
                        {rec.status}
                      </span>
                    </div>
                    <span className="num text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                      {formatTsShort(rec.created_at)}
                    </span>
                  </div>

                  <p className="text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-soft)]">
                    {rec.reason_summary}
                  </p>

                  {isPending && (
                    <div className="flex flex-wrap items-center justify-end gap-2 pt-1">
                      <button
                        type="button"
                        className="btn btn--primary h-7 px-2.5 text-[length:var(--text-xs)]"
                        data-testid={`quarantine-refetch-${rec.quarantine_id}`}
                        disabled={isBusy}
                        onClick={() => void handleRefetch(rec)}
                      >
                        <RotateCcw size={11} />
                        <span>{t('settings.dq.refetchBtn')}</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
                        data-testid={`quarantine-release-${rec.quarantine_id}`}
                        disabled={isBusy}
                        onClick={() => void handleRelease(rec)}
                      >
                        <CheckCircle2 size={11} />
                        <span>{t('settings.dq.releaseBtn')}</span>
                      </button>
                      <button
                        type="button"
                        className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                        data-testid={`quarantine-dismiss-${rec.quarantine_id}`}
                        disabled={isBusy}
                        onClick={() => void handleDismiss(rec)}
                      >
                        <Trash2 size={11} />
                        <span>{t('settings.dq.dismissBtn')}</span>
                      </button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        )}
      </div>

      <div className="moss-card p-4 gap-3">
        <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
          {t('settings.dq.reportsTitle')}
        </span>
        {reports.length === 0 ? (
          <div className="py-2 text-[length:var(--text-xs)] text-[var(--ink-faint)]">
            {t('settings.dq.reportsEmpty')}
          </div>
        ) : (
          <div className="ledger">
            {reports.map((rep) => (
              <div key={rep.report_id} className="ledger-row">
                <span className="ledger-row__k">
                  <span className="font-mono font-semibold text-[var(--ink)]">{rep.symbol}</span>
                  <span className="chip num">{rep.timeframe}</span>
                  <span
                    className={`chip ${
                      rep.status === 'PASS'
                        ? 'chip--ok'
                        : rep.status === 'WARNING'
                          ? 'chip--warn'
                          : 'chip--warn'
                    }`}
                  >
                    {rep.status}
                  </span>
                </span>
                <span className="ledger-row__v num text-[length:var(--text-xs)]">
                  {t('settings.dq.barsChecked')}: {rep.total_bars_checked} ·{' '}
                  {t('settings.dq.violations')}: {rep.violation_count} ·{' '}
                  {formatTsShort(rep.checked_at)}
                </span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
