import React, { useCallback, useEffect, useState } from 'react';
import { Clock, Play, RefreshCw } from 'lucide-react';
import {
  fetchMaintenanceSchedules,
  runMaintenanceSchedule,
  updateMaintenanceSchedule,
} from '../api';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type { MaintenanceScheduleItem } from '../types';

const INTERVAL_CHOICES: Array<{ seconds: number; labelKey: TranslationKey }> = [
  { seconds: 900, labelKey: 'settings.sched.interval15m' },
  { seconds: 3600, labelKey: 'settings.sched.interval1h' },
  { seconds: 21600, labelKey: 'settings.sched.interval6h' },
  { seconds: 86400, labelKey: 'settings.sched.interval24h' },
];

function getJobTitleKey(jobId: string): TranslationKey {
  if (jobId === 'auto_compaction') return 'settings.sched.job.auto_compaction';
  if (jobId === 'intraday_prune') return 'settings.sched.job.intraday_prune';
  if (jobId === 'retention_gc') return 'settings.sched.job.retention_gc';
  return 'settings.sched.job.daily_market_sync';
}

function getJobDescKey(jobId: string): TranslationKey {
  if (jobId === 'auto_compaction') return 'settings.sched.desc.auto_compaction';
  if (jobId === 'intraday_prune') return 'settings.sched.desc.intraday_prune';
  if (jobId === 'retention_gc') return 'settings.sched.desc.retention_gc';
  return 'settings.sched.desc.daily_market_sync';
}

function formatIsoShort(iso?: string | null): string {
  if (!iso) return '—';
  return iso.slice(0, 19).replace('T', ' ').replace('Z', ' UTC');
}

export const SettingsScheduleTab: React.FC = () => {
  const { locale, t } = useI18n();
  const [schedules, setSchedules] = useState<MaintenanceScheduleItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyJobId, setBusyJobId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<FriendlyError | null>(null);

  const loadSchedules = useCallback(async () => {
    setLoading(true);
    try {
      const list = await fetchMaintenanceSchedules();
      setSchedules(list);
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setLoading(false);
    }
  }, [locale]);

  useEffect(() => {
    void loadSchedules();
  }, [loadSchedules]);

  const handleToggle = async (job: MaintenanceScheduleItem) => {
    if (busyJobId) return;
    setBusyJobId(job.job_id);
    setNotice(null);
    setError(null);
    try {
      const updated = await updateMaintenanceSchedule(job.job_id, { enabled: !job.enabled });
      setSchedules((prev) => prev.map((it) => (it.job_id === updated.job_id ? updated : it)));
      setNotice(t('settings.sched.savedNotice'));
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyJobId(null);
    }
  };

  const handleIntervalChange = async (jobId: string, seconds: number) => {
    if (busyJobId) return;
    setBusyJobId(jobId);
    setNotice(null);
    setError(null);
    try {
      const updated = await updateMaintenanceSchedule(jobId, { interval_seconds: seconds });
      setSchedules((prev) => prev.map((it) => (it.job_id === updated.job_id ? updated : it)));
      setNotice(t('settings.sched.savedNotice'));
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyJobId(null);
    }
  };

  const handleRunNow = async (job: MaintenanceScheduleItem) => {
    if (busyJobId) return;
    setBusyJobId(job.job_id);
    setNotice(null);
    setError(null);
    try {
      const res = await runMaintenanceSchedule(job.job_id);
      setSchedules((prev) =>
        prev.map((it) => (it.job_id === res.schedule.job_id ? res.schedule : it)),
      );
      setNotice(
        t('settings.sched.runDone', {
          job: t(getJobTitleKey(job.job_id)),
          status: res.schedule.last_status,
        }),
      );
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyJobId(null);
    }
  };

  return (
    <div className="flex flex-col gap-3.5" data-testid="settings-panel-schedules">
      <div className="moss-card p-4 gap-3">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
          <div className="flex flex-col gap-0.5">
            <div className="flex items-center gap-2">
              <Clock size={15} style={{ color: 'var(--accent)' }} />
              <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                {t('settings.sched.title')}
              </span>
            </div>
            <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('settings.sched.subtitle')}
            </span>
          </div>
          <button
            type="button"
            className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
            data-testid="schedules-refresh-btn"
            disabled={loading}
            onClick={() => void loadSchedules()}
          >
            <RefreshCw size={12} className={loading ? 'spin' : undefined} />
            <span>{t('settings.dq.refreshBtn')}</span>
          </button>
        </div>

        {notice && (
          <div className="note note--info" data-testid="schedules-action-notice">
            <span>{notice}</span>
          </div>
        )}
        {error && (
          <div className="note note--warn" data-testid="schedules-action-error">
            <span>{error.title}: {error.message}</span>
          </div>
        )}

        {schedules.length === 0 ? (
          <div className="py-4 text-[length:var(--text-sm)] text-[var(--ink-faint)]">
            {t('settings.sched.empty')}
          </div>
        ) : (
          <div className="grid grid-cols-1 gap-2.5 md:grid-cols-2">
            {schedules.map((job) => {
              const isBusy = busyJobId === job.job_id;
              const statusUpper = (job.last_status || 'IDLE').toUpperCase();
              const chipCls =
                statusUpper === 'SUCCESS'
                  ? 'chip--ok'
                  : statusUpper === 'FAILED'
                    ? 'chip--warn'
                    : '';
              return (
                <div
                  key={job.job_id}
                  className="provider-card flex flex-col gap-2.5"
                  data-testid={`schedule-card-${job.job_id}`}
                >
                  <div className="flex items-start justify-between gap-2">
                    <div className="flex min-w-0 flex-col gap-0.5">
                      <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                        {t(getJobTitleKey(job.job_id))}
                      </span>
                      <span className="text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-soft)]">
                        {t(getJobDescKey(job.job_id))}
                      </span>
                    </div>
                    <span className={`chip shrink-0 num ${chipCls}`}>{statusUpper}</span>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--line)] pt-2">
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        role="switch"
                        aria-checked={job.enabled}
                        data-testid={`schedule-toggle-${job.job_id}`}
                        disabled={isBusy}
                        className={`moss-pill h-7 px-2.5 text-[length:var(--text-xs)] ${
                          job.enabled ? 'chip--ok font-semibold' : 'text-[var(--ink-muted)]'
                        }`}
                        onClick={() => void handleToggle(job)}
                      >
                        {job.enabled ? t('settings.sched.enabled') : t('settings.sched.paused')}
                      </button>

                      <label className="flex items-center gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                        <span>{t('settings.sched.intervalLabel')}</span>
                        <select
                          className="input h-7 px-2 py-0 text-[length:var(--text-xs)] num"
                          data-testid={`schedule-interval-${job.job_id}`}
                          value={job.interval_seconds}
                          disabled={isBusy}
                          onChange={(e) =>
                            void handleIntervalChange(job.job_id, Number(e.target.value))
                          }
                        >
                          {INTERVAL_CHOICES.map((c) => (
                            <option key={c.seconds} value={c.seconds}>
                              {t(c.labelKey)}
                            </option>
                          ))}
                        </select>
                      </label>
                    </div>

                    <button
                      type="button"
                      className="btn btn--primary h-7 px-2.5 text-[length:var(--text-xs)]"
                      data-testid={`schedule-run-${job.job_id}`}
                      disabled={isBusy}
                      onClick={() => void handleRunNow(job)}
                    >
                      {isBusy ? <RefreshCw size={11} className="spin" /> : <Play size={11} />}
                      <span>{isBusy ? t('settings.sched.runningBtn') : t('settings.sched.runNowBtn')}</span>
                    </button>
                  </div>

                  <div className="flex flex-wrap items-center justify-between gap-2 text-[length:var(--text-xs)] text-[var(--ink-faint)] num">
                    <span>
                      {t('settings.sched.lastRun')}:{' '}
                      {job.last_run_at ? formatIsoShort(job.last_run_at) : t('settings.sched.neverRun')}
                    </span>
                    <span>
                      {t('settings.sched.nextRun')}: {formatIsoShort(job.next_run_at)}
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </div>
  );
};
