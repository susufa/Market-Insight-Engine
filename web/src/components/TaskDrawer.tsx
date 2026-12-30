import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  X,
  RefreshCw,
  Play,
  Pause,
  Square,
  Activity,
  CheckCircle2,
  TriangleAlert,
  XCircle,
  Clock,
  Trash2,
  RotateCcw,
} from 'lucide-react';
import {
  cancelAcquisitionTask,
  cleanupZombieTasks,
  fetchAcquisitionTask,
  listAcquisitionTasks,
  pauseAcquisitionTask,
  resumeAcquisitionTask,
  retryFailedAcquisitionTask,
  subscribeAcquisitionTaskEvents,
  subscribeUnifiedJobsEvents,
  fetchUnifiedJobs,
} from '../api';
import type { UnifiedJobsSnapshot } from '../api/jobs';
import type { AcquisitionTaskEventSnapshot, AcquisitionTaskRecord, MlTrainingTaskRecord, PredictionTaskInfo } from '../types';
import { PredictionJobsTab, TrainingJobsTab } from './TaskDrawerJobsTabs';
import { useModalBehavior } from '../hooks/useDisplay';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { parseApiError } from '../lib/errorMessages';
import { fmtClock } from '../lib/format';
import { SmartProgressBar } from './SmartProgressBar';
import { useI18n } from '../i18n/I18nContext';
import type { Locale } from '../i18n/types';

function formatTaskErrorText(rawMsg: string, locale: Locale): string {
  const cleaned = rawMsg.trim();
  if (!cleaned) return '';
  if (/unknown error/i.test(cleaned) || cleaned === '未知错误' || cleaned === '未知錯誤') {
    return parseApiError(new Error('INTERNAL_ERROR'), locale).message;
  }
  const parsed = parseApiError(new Error(cleaned), locale);
  if (parsed.code !== 'INTERNAL_ERROR') {
    return parsed.hint && !parsed.message.includes(cleaned)
      ? `${parsed.message} (${cleaned})`
      : parsed.message;
  }
  return cleaned;
}

interface TaskDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  activeTaskId: string | null;
  liveTaskSnap?: AcquisitionTaskEventSnapshot | null;
  externalUnifiedJobs?: UnifiedJobsSnapshot | null;
  jobsStreamState?: 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error';
  lastJobsConfirmedAt?: string | null;
  onSelectTaskId: (taskId: string) => void;
  onTaskCompleted: () => void;
}

const ACTIVE_STATES = ['PENDING', 'RUNNING'];

function fmtDuration(seconds: number | null | undefined, emptyText: string = '—'): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return emptyText;
  }
  const total = Math.max(0, Math.round(seconds));
  if (total < 60) return `${total}s`;
  const mins = Math.floor(total / 60);
  const secs = total % 60;
  return `${mins}m ${String(secs).padStart(2, '0')}s`;
}

function StatusChip({ status }: { status: string }) {
  const { t } = useI18n();
  if (status === 'SUCCESS') {
    return (
      <span className="chip chip--ok">
        <CheckCircle2 size={10} /> {t('task.status.SUCCESS')}
      </span>
    );
  }
  if (status === 'RUNNING') {
    return (
      <span className="chip chip--warn">
        <RefreshCw size={10} className="spin" /> {t('task.status.RUNNING')}
      </span>
    );
  }
  if (status === 'PARTIAL_SUCCESS') {
    return (
      <span className="chip chip--warn">
        <TriangleAlert size={10} /> {t('task.status.PARTIAL_SUCCESS')}
      </span>
    );
  }
  if (status === 'FAILED') {
    return (
      <span className="chip chip--danger">
        <XCircle size={10} /> {t('task.status.FAILED')}
      </span>
    );
  }
  if (status === 'INTERRUPTED') {
    return (
      <span className="chip chip--danger">
        <XCircle size={10} /> {t('task.status.INTERRUPTED')}
      </span>
    );
  }
  if (status === 'PAUSED') {
    return (
      <span className="chip chip--warn">
        <Pause size={9} /> {t('task.status.PAUSED')}
      </span>
    );
  }
  if (status === 'CANCELLED') {
    return (
      <span className="chip">
        <Square size={9} /> {t('task.status.CANCELLED')}
      </span>
    );
  }
  if (status === 'PENDING') {
    return (
      <span className="chip">
        <Clock size={10} /> {t('task.status.PENDING')}
      </span>
    );
  }
  return (
    <span className="chip">
      <Clock size={10} /> {status}
    </span>
  );
}

export const TaskDrawer: React.FC<TaskDrawerProps> = ({
  isOpen,
  onClose,
  activeTaskId,
  liveTaskSnap = null,
  externalUnifiedJobs,
  jobsStreamState,
  lastJobsConfirmedAt,
  onSelectTaskId,
  onTaskCompleted,
}) => {
  const { locale, t } = useI18n();
  const [task, setTask] = useState<AcquisitionTaskRecord | null>(null);
  const [recent, setRecent] = useState<AcquisitionTaskRecord[]>([]);
  const [loadingRecent, setLoadingRecent] = useState(false);
  const [hasLoadedRecent, setHasLoadedRecent] = useState(false);
  const [loadingTaskDetail, setLoadingTaskDetail] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [confirmCancelId, setConfirmCancelId] = useState<string | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [jobTab, setJobTab] = useState<'acquisition' | 'training' | 'prediction'>('acquisition');
  const [mlJobs, setMlJobs] = useState<MlTrainingTaskRecord[]>([]);
  const [predJobs, setPredJobs] = useState<PredictionTaskInfo[]>([]);
  const [jobCounts, setJobCounts] = useState({ acquisition: 0, training: 0, prediction: 0 });
  const lastLiveStatusRef = useRef<string>('');
  const completedRef = useRef<string | null>(null);
  const onTaskCompletedRef = useRef(onTaskCompleted);
  onTaskCompletedRef.current = onTaskCompleted;

  const refreshUnifiedJobs = useCallback(() => {
    void fetchUnifiedJobs(20)
      .then((snap) => {
        setMlJobs(snap.training ?? []);
        setPredJobs(snap.prediction ?? []);
        setJobCounts(snap.active_counts ?? { acquisition: 0, training: 0, prediction: 0 });
      })
      .catch(() => { /* ignore transient job snapshot failure */ });
  }, []);

  const hasExternalUnifiedJobs = externalUnifiedJobs !== undefined && externalUnifiedJobs !== null;
  const [localStreamState, setLocalStreamState] = useState<'connecting' | 'live' | 'paused' | 'reconnecting' | 'error'>('connecting');
  const [localConfirmedAt, setLocalConfirmedAt] = useState<string | null>(null);
  const effectiveStreamState = jobsStreamState ?? localStreamState;
  const effectiveConfirmedAt = lastJobsConfirmedAt ?? localConfirmedAt;
  useEffect(() => {
    if (!hasExternalUnifiedJobs || !externalUnifiedJobs) return;
    setMlJobs(externalUnifiedJobs.training ?? []);
    setPredJobs(externalUnifiedJobs.prediction ?? []);
    setJobCounts(externalUnifiedJobs.active_counts ?? { acquisition: 0, training: 0, prediction: 0 });
  }, [hasExternalUnifiedJobs, externalUnifiedJobs]);

  useEffect(() => {
    if (!isOpen) return;
    if (!hasExternalUnifiedJobs) {
      refreshUnifiedJobs();
      return subscribeUnifiedJobsEvents(
        (snap) => {
          setMlJobs(snap.training ?? []);
          setPredJobs(snap.prediction ?? []);
          setJobCounts(snap.active_counts ?? { acquisition: 0, training: 0, prediction: 0 });
          setLocalConfirmedAt(snap.ts || new Date().toISOString());
        },
        undefined,
        20,
        setLocalStreamState,
      );
    }
    return undefined;
  }, [isOpen, hasExternalUnifiedJobs, refreshUnifiedJobs]);
  const showRecentSlowProgress = useDelayedLoading(
    isOpen && (loadingRecent || (Boolean(activeTaskId) && loadingTaskDetail && !task)),
    250,
    280,
  );

  const drawerRef = useRef<HTMLElement | null>(null);

  useModalBehavior(isOpen, onClose, { containerRef: drawerRef });

  const loadRecent = useCallback(async () => {
    setLoadingRecent(true);
    try {
      const res = await listAcquisitionTasks(12);
      setRecent(res.tasks ?? []);
    } catch {
      setRecent((prev) => (prev.length > 0 ? prev : []));
    } finally {
      setHasLoadedRecent(true);
      setLoadingRecent(false);
    }
  }, []);

  useEffect(() => {
    if (!isOpen) {
      setHasLoadedRecent(false);
      return;
    }
    setHasLoadedRecent(false);
    void loadRecent();
  }, [isOpen, loadRecent]);

  // Consume App-owned liveTaskSnap to avoid opening a duplicate SSE stream.
  const hasExternalLiveSnap = Boolean(liveTaskSnap && liveTaskSnap.task_id === activeTaskId);

  const loadFullDetail = useCallback(async (taskId: string) => {
    try {
      const full = await fetchAcquisitionTask(taskId);
      setTask(full);
      lastLiveStatusRef.current = full.status;
    } catch {
      /* handled by recent list */
    } finally {
      setLoadingTaskDetail(false);
    }
  }, []);

  useEffect(() => {
    if (!isOpen || !activeTaskId) {
      setTask(null);
      setLoadingTaskDetail(false);
      setConfirmCancelId(null);
      return;
    }
    setConfirmCancelId(null);
    setLoadingTaskDetail(true);
    void loadFullDetail(activeTaskId);
  }, [isOpen, activeTaskId, loadFullDetail]);

  useEffect(() => {
    if (!isOpen || !activeTaskId || !liveTaskSnap || liveTaskSnap.task_id !== activeTaskId) {
      return;
    }
    const snap = liveTaskSnap;
    setTask((prev) =>
      prev && prev.task_id === snap.task_id
        ? {
            ...prev,
            status: snap.status,
            total_symbols: snap.total_symbols,
            completed_symbols: snap.completed_symbols,
            skipped_symbols: snap.skipped_symbols ?? snap.skipped_count ?? prev.skipped_symbols,
            completed_count: snap.completed_count ?? prev.completed_count,
            skipped_count: snap.skipped_count ?? prev.skipped_count,
            failed_symbols: snap.failed_symbols,
            failed_count: snap.failed_count ?? prev.failed_count,
            progress_percent: snap.progress_percent,
            elapsed_seconds: snap.elapsed_seconds,
            eta_seconds: snap.eta_seconds,
            symbols_per_minute: snap.symbols_per_minute ?? prev.symbols_per_minute,
            failed_items: snap.failed_items ?? prev.failed_items,
            current_symbol: snap.current_symbol,
          }
        : {
            task_id: snap.task_id,
            status: snap.status,
            symbols: snap.current_symbol ? [snap.current_symbol] : [],
            timeframe: '1d',
            start_date: '',
            end_date: '',
            total_symbols: snap.total_symbols,
            completed_symbols: snap.completed_symbols,
            skipped_symbols: snap.skipped_symbols ?? snap.skipped_count ?? 0,
            completed_count: snap.completed_count,
            skipped_count: snap.skipped_count,
            failed_symbols: snap.failed_symbols,
            failed_count: snap.failed_count,
            created_at: new Date().toISOString(),
            progress_percent: snap.progress_percent,
            elapsed_seconds: snap.elapsed_seconds,
            eta_seconds: snap.eta_seconds,
            symbols_per_minute: snap.symbols_per_minute,
            failed_items: snap.failed_items,
            current_symbol: snap.current_symbol,
          },
    );
    const terminal = !ACTIVE_STATES.includes(snap.status);
    if (snap.status !== lastLiveStatusRef.current || terminal) {
      lastLiveStatusRef.current = snap.status;
      void loadFullDetail(activeTaskId);
      if (terminal) void loadRecent();
    }
  }, [isOpen, activeTaskId, liveTaskSnap, loadFullDetail, loadRecent]);

  // Fallback SSE only when parent didn't pass an active live snapshot (standalone use).
  useEffect(() => {
    if (!isOpen || !activeTaskId || hasExternalLiveSnap) {
      return;
    }
    let cancelled = false;
    let lastStatus = '';
    const unsubscribe = subscribeAcquisitionTaskEvents(
      activeTaskId,
      (snap: AcquisitionTaskEventSnapshot) => {
        if (cancelled) return;
        setTask((prev) =>
          prev && prev.task_id === snap.task_id
            ? {
                ...prev,
                status: snap.status,
                total_symbols: snap.total_symbols,
                completed_symbols: snap.completed_symbols,
                skipped_symbols: snap.skipped_symbols ?? snap.skipped_count ?? prev.skipped_symbols,
                completed_count: snap.completed_count ?? prev.completed_count,
                skipped_count: snap.skipped_count ?? prev.skipped_count,
                failed_symbols: snap.failed_symbols,
                failed_count: snap.failed_count ?? prev.failed_count,
                progress_percent: snap.progress_percent,
                elapsed_seconds: snap.elapsed_seconds,
                eta_seconds: snap.eta_seconds,
                symbols_per_minute: snap.symbols_per_minute ?? prev.symbols_per_minute,
                failed_items: snap.failed_items ?? prev.failed_items,
                current_symbol: snap.current_symbol,
              }
            : prev,
        );
        const terminal = !ACTIVE_STATES.includes(snap.status);
        if (snap.status !== lastStatus || terminal) {
          lastStatus = snap.status;
          void loadFullDetail(activeTaskId);
        }
        if (
          (snap.status === 'SUCCESS' || (snap.status === 'PARTIAL_SUCCESS' && snap.completed_symbols > 0)) &&
          completedRef.current !== snap.task_id
        ) {
          completedRef.current = snap.task_id;
          onTaskCompletedRef.current();
          void loadRecent();
        } else if (terminal) {
          void loadRecent();
        }
      },
    );

    return () => {
      cancelled = true;
      unsubscribe();
    };
  }, [isOpen, activeTaskId, hasExternalLiveSnap, loadFullDetail, loadRecent]);

  if (!isOpen) return null;

  const act = async (actionKey: string, fn: () => Promise<unknown>, okText: string, failText: string) => {
    if (busyAction) return;
    setBusyAction(actionKey);
    try {
      await fn();
      setMessage(okText);
      setConfirmCancelId(null);
      if (activeTaskId) setTask(await fetchAcquisitionTask(activeTaskId));
      void loadRecent();
    } catch (err) {
      const friendly = parseApiError(err, locale);
      setMessage(`${failText}: ${friendly.message}`);
    } finally {
      setBusyAction(null);
    }
  };

  const skippedCount = task ? (task.skipped_count ?? task.skipped_symbols ?? 0) : 0;
  const completedCount = task ? (task.completed_count ?? Math.max(0, task.completed_symbols - skippedCount)) : 0;
  const failedCount = task ? (task.failed_count ?? task.failed_symbols) : 0;
  const progress = task
    ? task.progress_percent ??
      (task.total_symbols > 0
        ? ((task.completed_symbols + task.failed_symbols) / task.total_symbols) * 100
        : 0)
    : 0;
  const clampedProgress = Math.max(0, Math.min(100, progress));
  const pendingCount = task
    ? Math.max(0, task.total_symbols - completedCount - skippedCount - failedCount)
    : 0;
  const radius = 26;
  const circumference = 2 * Math.PI * radius;
  const isRunning = task !== null && ACTIVE_STATES.includes(task.status);
  const barToneColor =
    task?.status === 'FAILED'
      ? 'var(--danger-tint)'
      : task?.status === 'SUCCESS'
        ? 'var(--ok-tint)'
        : task?.status === 'PARTIAL_SUCCESS'
          ? 'var(--warn-tint)'
          : 'var(--accent)';

  return (
    <>
      <div className="drawer-scrim" onClick={onClose} aria-hidden="true" />
      <aside ref={drawerRef} className="drawer" role="dialog" aria-modal="true" aria-label={t('task.aria')}>
        <div className="drawer__head">
          <div className="flex items-center gap-2">
            <Activity size={14} className="text-warm-600" />
            <div className="flex flex-col">
              <span className="eyebrow">{t('task.eyebrow')}</span>
              <span className="text-[0.85rem] font-semibold text-warm-900">{t('task.title')}</span>
              {effectiveStreamState !== 'live' && (
                <span
                  className="text-[length:var(--text-xs)] text-[var(--warn-ink)]"
                  data-testid="task-drawer-stream-status"
                  data-stream-state={effectiveStreamState}
                  role="status"
                >
                  {effectiveStreamState === 'paused'
                    ? t('prov.ssePaused')
                    : effectiveStreamState === 'connecting'
                      ? t('prov.sseConnecting')
                      : effectiveStreamState === 'error'
                        ? t('prov.sseError')
                        : t('prov.sseReconnecting')}
                  {effectiveConfirmedAt ? ` · ${fmtClock(effectiveConfirmedAt)}` : ''}
                </span>
              )}
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost"
              disabled={busyAction !== null}
              onClick={() =>
                act('cleanup', cleanupZombieTasks, t('task.cleanupOk'), t('task.cleanupFail'))
              }
              title={t('task.cleanupTitle')}
            >
              <Trash2 size={11} />
              {t('task.cleanupBtn')}
            </button>
            <button type="button" className="icon-btn" onClick={onClose} aria-label={t('task.closeAria')}>
              <X size={14} />
            </button>
          </div>
        </div>

        <div className="drawer__body">
          <div className="seg seg--compact mb-2" role="tablist" data-testid="task-drawer-tabs">
            <button type="button" role="tab" aria-selected={jobTab === 'acquisition'} className="seg__item" data-active={jobTab === 'acquisition'} onClick={() => setJobTab('acquisition')}>
              {t('jobs.tabAcq')}{jobCounts.acquisition > 0 ? ` (${jobCounts.acquisition})` : ''}
            </button>
            <button type="button" role="tab" aria-selected={jobTab === 'training'} className="seg__item" data-active={jobTab === 'training'} onClick={() => setJobTab('training')}>
              {t('jobs.tabTrain')}{jobCounts.training > 0 ? ` (${jobCounts.training})` : ''}
            </button>
            <button type="button" role="tab" aria-selected={jobTab === 'prediction'} className="seg__item" data-active={jobTab === 'prediction'} onClick={() => setJobTab('prediction')}>
              {t('jobs.tabPred')}{jobCounts.prediction > 0 ? ` (${jobCounts.prediction})` : ''}
            </button>
          </div>
          {jobTab === 'training' && <TrainingJobsTab tasks={mlJobs} onRefresh={refreshUnifiedJobs} />}
          {jobTab === 'prediction' && <PredictionJobsTab tasks={predJobs} onRefresh={refreshUnifiedJobs} />}
          {jobTab === 'acquisition' && (<>
          {message && (
            <div className="note note--info">
              <span className="flex-1">{message}</span>
              <button
                type="button"
                className="text-warm-400"
                onClick={() => setMessage(null)}
                aria-label={t('task.closeNoticeAria')}
              >
                <X size={11} />
              </button>
            </div>
          )}

          {task ? (
            <div className="task-card">
              <div className="task-card__head">
                <div className="flex min-w-[14rem] flex-1 flex-col gap-1">
                  <div className="flex min-w-0 items-center gap-2">
                    <span
                      className="min-w-0 truncate num text-[length:var(--text-xs)] font-semibold text-warm-900"
                      title={task.task_id}
                    >
                      {task.task_id}
                    </span>
                    <span className="shrink-0">
                      <StatusChip status={task.status} />
                    </span>
                  </div>
                  <span className="eyebrow">
                    {task.timeframe} · {task.start_date} → {task.end_date} · {t('task.createdAt', { time: fmtClock(task.created_at) })}
                  </span>
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                  {isRunning && (
                    <>
                      <button
                        type="button"
                        className="btn btn--ghost"
                        disabled={busyAction !== null}
                        onClick={() =>
                          act(
                            'pause',
                            () => pauseAcquisitionTask(task.task_id),
                            t('task.pauseOk'),
                            t('task.pauseFail'),
                          )
                        }
                      >
                        <Pause size={10} />
                        {t('task.pauseBtn')}
                      </button>
                      <button
                        type="button"
                        className="btn btn--ghost"
                        disabled={busyAction !== null}
                        onClick={() => setConfirmCancelId(task.task_id)}
                      >
                        <Square size={10} />
                        {t('task.cancelBtn')}
                      </button>
                    </>
                  )}
                  {(task.status === 'PAUSED' ||
                    task.status === 'INTERRUPTED' ||
                    task.status === 'PARTIAL_SUCCESS' ||
                    task.status === 'FAILED') && (
                    <button
                      type="button"
                      className="btn btn--primary"
                      disabled={busyAction !== null}
                      onClick={() =>
                        act(
                          'resume',
                          () => resumeAcquisitionTask(task.task_id),
                          t('task.resumeOk'),
                          t('task.resumeFail'),
                        )
                      }
                    >
                      <Play size={10} />
                      {t('task.resumeBtn')}
                    </button>
                  )}
                  {failedCount > 0 && !isRunning && (
                    <button
                      type="button"
                      className="btn btn--ghost"
                      disabled={busyAction !== null}
                      onClick={() =>
                        act(
                          'retryFailed',
                          () => retryFailedAcquisitionTask(task.task_id),
                          t('task.retryFailedOk'),
                          t('task.retryFailedFail'),
                        )
                      }
                    >
                      <RotateCcw size={10} />
                      {t('task.retryFailedBtn', { count: failedCount })}
                    </button>
                  )}
                </div>
              </div>

              {confirmCancelId === task.task_id && isRunning && (
                <div className="note note--warn mx-3 mb-2 flex items-center justify-between gap-2" role="alert">
                  <span className="flex-1 text-[length:var(--text-xs)]">{t('task.cancelConfirmPrompt')}</span>
                  <div className="flex shrink-0 items-center gap-1.5">
                    <button
                      type="button"
                      className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                      disabled={busyAction !== null}
                      onClick={() => setConfirmCancelId(null)}
                    >
                      {t('task.cancelConfirmNo')}
                    </button>
                    <button
                      type="button"
                      className="btn btn--primary h-6 px-2 text-[length:var(--text-xs)]"
                      disabled={busyAction !== null}
                      onClick={() =>
                        act(
                          'cancel',
                          () => cancelAcquisitionTask(task.task_id),
                          t('task.cancelOk'),
                          t('task.cancelFail'),
                        )
                      }
                    >
                      {t('task.cancelConfirmYes')}
                    </button>
                  </div>
                </div>
              )}

              <div className="flex items-center gap-3 px-3 py-3">
                <div className="relative shrink-0">
                  <svg className="ring" width="64" height="64" viewBox="0 0 64 64">
                    <circle
                      className="ring__track"
                      cx="32"
                      cy="32"
                      r={radius}
                      fill="none"
                      strokeWidth="5"
                    />
                    <circle
                      className="ring__value"
                      cx="32"
                      cy="32"
                      r={radius}
                      fill="none"
                      strokeWidth="5"
                      strokeLinecap="round"
                      stroke={barToneColor}
                      strokeDasharray={circumference}
                      strokeDashoffset={circumference * (1 - clampedProgress / 100)}
                    />
                  </svg>
                  <span className="absolute inset-0 grid place-items-center num text-[length:var(--text-xs)] font-semibold text-warm-900">
                    {clampedProgress.toFixed(0)}%
                  </span>
                </div>

                <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="eyebrow">
                      {isRunning && task.current_symbol
                        ? t('task.currentPull', { symbol: task.current_symbol })
                        : t('task.execProgress')}
                    </span>
                    <span className="num text-[length:var(--text-xs)] text-warm-700">
                      {t('task.countsSummary', {
                        completed: completedCount,
                        skipped: skippedCount,
                        failed: failedCount,
                        pending: pendingCount,
                      })}
                    </span>
                  </div>
                  <div className="ratio-bar" style={{ height: '0.35rem' }}>
                    <div
                      className="h-full"
                      style={{
                        width: clampedProgress + '%',
                        background: barToneColor,
                        transition: 'width .35s cubic-bezier(.2,.7,.2,1)',
                      }}
                    />
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-x-2 text-[0.75rem] num text-warm-400">
                    <span className="flex items-center gap-1">
                      <span className={'led ' + (isRunning ? 'led--live' : 'led--off')} />
                      {t('task.elapsedLabel', {
                        duration: fmtDuration(task.elapsed_seconds, '0s'),
                      })}
                      {' · '}
                      {t('task.etaLabel', {
                        duration: isRunning
                          ? fmtDuration(task.eta_seconds, t('task.calculating'))
                          : '0s',
                      })}
                      {task.symbols_per_minute != null
                        ? ` · ${t('task.rateUnit', { rate: task.symbols_per_minute })}`
                        : ''}
                    </span>
                    <span>
                      {t('task.heartbeatLabel', { time: fmtClock(task.last_heartbeat_at) })}
                    </span>
                  </div>
                </div>
              </div>

              {task.failed_items && task.failed_items.length > 0 && (
                <div className="mx-3 mb-2 rounded-[0.45rem] border border-warm-200 bg-warm-100 p-2">
                  <div className="flex items-center justify-between text-[length:var(--text-xs)] font-semibold text-warm-700">
                    <span>{t('task.failedSummaryTitle', { count: task.failed_items.length })}</span>
                    <span>{t('task.failedSummaryHint')}</span>
                  </div>
                  <div className="mt-1 flex max-h-24 flex-col gap-1 overflow-y-auto text-[0.75rem] text-warm-500">
                    {task.failed_items.map((fi) => (
                      <div key={fi.symbol} className="flex items-center justify-between gap-2">
                        <span className="num font-semibold text-warm-900">{fi.symbol}</span>
                        <span className="min-w-0 flex-1 truncate">{fi.error_message}</span>
                        <span className="num shrink-0">×{fi.attempts}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {task.error_message && (
                <div className="note note--warn mx-3 mb-3">
                  <TriangleAlert size={11} className="mt-0.5 shrink-0" />
                  <span>{formatTaskErrorText(task.error_message, locale)}</span>
                </div>
              )}

              {task.items && task.items.length > 0 && (
                <div className="border-t border-warm-200">
                  <div className="flex items-center justify-between px-3 py-1.5">
                    <span className="eyebrow">{t('task.itemsHeader')}</span>
                    <span className="eyebrow">{task.items.length}</span>
                  </div>
                  <div className="max-h-56 overflow-y-auto">
                    {task.items.map((item) => (
                      <div className="task-item flex-col items-stretch gap-1" key={item.item_id}>
                        <div className="flex items-center justify-between gap-2">
                          <span className="flex items-center gap-2">
                            <span className="num text-[length:var(--text-xs)] font-semibold text-warm-900">
                              {item.symbol}
                            </span>
                            {item.row_count > 0 && (
                              <span className="num text-[0.75rem] text-warm-400">
                                {t('task.rowsUnit', { count: item.row_count })}
                              </span>
                            )}
                          </span>
                          <span className="flex items-center gap-2">
                            {item.execution_latency_ms != null && (
                              <span className="num text-[0.75rem] text-warm-400">
                                {item.execution_latency_ms.toFixed(0)}ms
                              </span>
                            )}
                            <StatusChip status={item.status} />
                          </span>
                        </div>
                        {item.error_message && (() => {
                          const displayErr = formatTaskErrorText(item.error_message, locale);
                          return (
                            <span className="text-[0.75rem] text-warm-500">
                              {displayErr}
                            </span>
                          );
                        })()}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : activeTaskId && loadingTaskDetail ? (
            <div className="task-card px-3 py-3" data-testid="task-detail-skeleton">
              <div className="flex flex-col gap-2">
                <div className="moss-skeleton-line w-40" />
                <div className="moss-skeleton-line w-full" />
              </div>
            </div>
          ) : (
            <div className="panel-empty">
              <span className="text-[length:var(--text-xs)] font-medium text-warm-600">{t('task.noSelectedTitle')}</span>
              <span className="text-[length:var(--text-xs)] text-warm-400">
                {t('task.noSelectedHint')}
              </span>
            </div>
          )}

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between">
              <span className="eyebrow">{t('task.historyHeader')}</span>
              {loadingRecent && <RefreshCw size={11} className="spin text-warm-400" />}
            </div>
            <div className="task-card" data-testid="task-history-card">
              <SmartProgressBar
                active={showRecentSlowProgress}
                variant="inline"
                label={t('task.historyProgress')}
                testId="task-drawer-progress"
              />
              {recent.length > 0 ? (
                recent.map((item) => (
                  <button
                    type="button"
                    key={item.task_id}
                    className="task-item w-full text-left"
                    style={
                      item.task_id === activeTaskId
                        ? { background: 'var(--surface-sunk)' }
                        : undefined
                    }
                    onClick={() => onSelectTaskId(item.task_id)}
                  >
                    <span className="flex min-w-0 flex-col gap-0.5">
                      <span className="flex items-center gap-1.5">
                        <span className="num text-[length:var(--text-xs)] font-semibold text-warm-900">
                          {item.task_id.slice(0, 14)}
                        </span>
                        <StatusChip status={item.status} />
                      </span>
                      <span className="eyebrow">
                        {item.symbols.slice(0, 3).join(' · ')}
                        {item.symbols.length > 3 ? ' +' + (item.symbols.length - 3) : ''}
                      </span>
                    </span>
                    <span className="flex shrink-0 flex-col items-end gap-0.5">
                      <span className="num text-[length:var(--text-xs)] text-warm-600">
                        {item.completed_symbols}/{item.total_symbols}
                      </span>
                      <span className="eyebrow">{fmtClock(item.created_at)}</span>
                    </span>
                  </button>
                ))
              ) : !hasLoadedRecent || loadingRecent ? (
                <div className="flex flex-col gap-2 px-3 py-3" data-testid="task-history-skeleton">
                  <div className="moss-skeleton-row">
                    <div className="moss-skeleton-line w-28" />
                    <div className="moss-skeleton-line w-12" />
                  </div>
                  <div className="moss-skeleton-row">
                    <div className="moss-skeleton-line w-36" />
                    <div className="moss-skeleton-line w-10" />
                  </div>
                  <div className="moss-skeleton-row">
                    <div className="moss-skeleton-line w-24" />
                    <div className="moss-skeleton-line w-14" />
                  </div>
                </div>
              ) : (
                <div className="px-3 py-4 text-center text-[length:var(--text-xs)] text-warm-400" data-testid="task-history-empty">
                  {t('task.historyEmpty')}
                </div>
              )}
            </div>
          </div>

          <div className="note">
            <span>{t('task.footerNote')}</span>
          </div>
          </>)}
        </div>
      </aside>
    </>
  );
};
