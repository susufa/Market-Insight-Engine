import React, { useState } from 'react';
import { Square, CheckCircle2, XCircle, RefreshCw, Clock } from 'lucide-react';
import { cancelMlBatch, cancelMlTask, cancelPredictionTask } from '../api';
import { useI18n } from '../i18n/I18nContext';
import { fmtClock } from '../lib/format';
import { parseApiError } from '../lib/errorMessages';
import type { MlTrainingTaskRecord, PredictionTaskInfo } from '../types';

function MlStatusChip({ status }: { status: string }) {
  const { t } = useI18n();
  const st = status.toLowerCase();
  if (st === 'completed') {
    return <span className="chip chip--ok"><CheckCircle2 size={10} /> {t('jobs.status.completed')}</span>;
  }
  if (st === 'cancelling') {
    return <span className="chip chip--warn"><RefreshCw size={10} className="spin" /> {t('jobs.cancelling')}</span>;
  }
  if (st === 'running') {
    return <span className="chip chip--warn"><RefreshCw size={10} className="spin" /> {t('jobs.status.running')}</span>;
  }
  if (st === 'failed' || st === 'timeout') {
    return <span className="chip chip--danger"><XCircle size={10} /> {st === 'timeout' ? t('jobs.status.timeout') : t('jobs.status.failed')}</span>;
  }
  if (st === 'cancelled' || st === 'cancel_requested') {
    return <span className="chip"><Square size={9} /> {t('jobs.status.cancelled')}</span>;
  }
  if (st === 'interrupted') {
    return <span className="chip chip--warn"><XCircle size={10} /> {t('jobs.status.interrupted')}</span>;
  }
  if (st === 'queued') {
    return <span className="chip"><Clock size={10} /> {t('jobs.status.queued')}</span>;
  }
  return <span className="chip"><Clock size={10} /> {t('jobs.status.pending')}</span>;
}

export const TrainingJobsTab: React.FC<{
  tasks: MlTrainingTaskRecord[];
  onRefresh: () => void;
}> = ({ tasks, onRefresh }) => {
  const { locale, t } = useI18n();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  if (tasks.length === 0) {
    return (
      <div className="px-3 py-6 text-center text-[length:var(--text-xs)] text-warm-400" data-testid="jobs-train-empty">
        {t('jobs.emptyTrain')}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-2" data-testid="jobs-train-list">
      {notice && (
        <div className="note note--info text-[length:var(--text-xs)]" role="status">
          <span>{notice}</span>
        </div>
      )}
      {tasks.map((tk) => {
        const active = tk.status === 'queued' || tk.status === 'running';
        return (
          <div key={tk.task_id} className="task-card p-2.5 flex flex-col gap-1.5">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 min-w-0">
                <span className="num text-[length:var(--text-xs)] font-semibold text-warm-900">{tk.symbol}</span>
                <span className="chip">{tk.model_family}</span>
                {tk.batch_total && tk.batch_total > 1 ? (
                  <span className="chip">{t('jobs.batchLabel', { idx: tk.batch_index ?? 1, total: tk.batch_total })}</span>
                ) : null}
                <MlStatusChip status={tk.status} />
              </div>
              <span className="eyebrow shrink-0">{fmtClock(tk.created_at)}</span>
            </div>
            <div className="flex items-center justify-between gap-2 text-[length:var(--text-xs)] text-warm-500">
              <span>{tk.stage} · {tk.progress_pct}% {tk.total_folds ? `(${tk.current_fold ?? 0}/${tk.total_folds})` : ''}</span>
              {active && (
                <div className="flex items-center gap-1">
                  {tk.batch_id && tk.batch_total && tk.batch_total > 1 && (
                    <button
                      type="button"
                      className="btn btn--ghost"
                      disabled={busyId !== null}
                      onClick={async () => {
                        setBusyId(tk.batch_id!);
                        setNotice(null);
                        try {
                          await cancelMlBatch(tk.batch_id!);
                          setNotice(t('jobs.cancelRequestedNotice'));
                          onRefresh();
                        } catch (err) {
                          setNotice(t('jobs.cancelFailNotice', { message: parseApiError(err, locale).message }));
                        } finally {
                          setBusyId(null);
                        }
                      }}
                    >
                      {t('jobs.cancelBatch')}
                    </button>
                  )}
                  <button
                    type="button"
                    className="btn btn--ghost"
                    disabled={busyId !== null}
                    onClick={async () => {
                      setBusyId(tk.task_id);
                      setNotice(null);
                      try {
                        await cancelMlTask(tk.task_id);
                        setNotice(t('jobs.cancelRequestedNotice'));
                        onRefresh();
                      } catch (err) {
                        setNotice(t('jobs.cancelFailNotice', { message: parseApiError(err, locale).message }));
                      } finally {
                        setBusyId(null);
                      }
                    }}
                  >
                    <Square size={9} /> {t('task.cancelBtn')}
                  </button>
                </div>
              )}
            </div>
            <div className="h-1.5 w-full overflow-hidden rounded bg-[var(--surface-sunk)]">
              <div
                className="h-full bg-[var(--moss-600)] transition-all"
                style={{ width: `${Math.max(0, Math.min(100, tk.progress_pct || 0))}%` }}
              />
            </div>
            {tk.error && <div className="text-[length:var(--text-xs)] text-[var(--danger-fg)] truncate" title={tk.error}>{tk.error}</div>}
          </div>
        );
      })}
    </div>
  );
};

export const PredictionJobsTab: React.FC<{
  tasks: PredictionTaskInfo[];
  onRefresh: () => void;
}> = ({ tasks, onRefresh }) => {
  const { locale, t } = useI18n();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  if (tasks.length === 0) {
    return (
      <div className="px-3 py-6 text-center text-[length:var(--text-xs)] text-warm-400" data-testid="jobs-pred-empty">
        {t('jobs.emptyPred')}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-2" data-testid="jobs-pred-list">
      {notice && (
        <div className="note note--info text-[length:var(--text-xs)]" role="status">
          <span>{notice}</span>
        </div>
      )}
      {tasks.map((tk) => {
        const active = tk.status === 'pending' || tk.status === 'running' || tk.worker_active;
        return (
          <div key={tk.task_id} className="task-card p-2.5 flex flex-col gap-1">
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-1.5 min-w-0">
                <span className="num text-[length:var(--text-xs)] font-semibold text-warm-900">{tk.symbol}</span>
                <span className="chip">{tk.model_name}</span>
                <span className="chip">H{tk.horizon}</span>
                <MlStatusChip status={tk.status} />
              </div>
              <span className="eyebrow shrink-0">{fmtClock(tk.created_at)}</span>
            </div>
            <div className="flex items-center justify-between gap-2 text-[length:var(--text-xs)] text-warm-500">
              <span>{tk.operation} · {tk.stage || tk.status}</span>
              {active && !tk.cancel_requested && (
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={busyId !== null}
                  onClick={async () => {
                    setBusyId(tk.task_id);
                    setNotice(null);
                    try {
                      await cancelPredictionTask(tk.task_id);
                      setNotice(t('jobs.cancelRequestedNotice'));
                      onRefresh();
                    } catch (err) {
                      setNotice(t('jobs.cancelFailNotice', { message: parseApiError(err, locale).message }));
                    } finally {
                      setBusyId(null);
                    }
                  }}
                >
                  <Square size={9} /> {t('task.cancelBtn')}
                </button>
              )}
            </div>
            {tk.error && <div className="text-[length:var(--text-xs)] text-[var(--danger-fg)] truncate" title={tk.error}>{tk.error}</div>}
          </div>
        );
      })}
    </div>
  );
};
