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
} from '../api';
import type { AcquisitionTaskEventSnapshot, AcquisitionTaskRecord } from '../types';
import { useModalBehavior } from '../hooks/useDisplay';
import { parseApiError } from '../lib/errorMessages';
import { fmtClock } from '../lib/format';

interface TaskDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  activeTaskId: string | null;
  onSelectTaskId: (taskId: string) => void;
  onTaskCompleted: () => void;
}

const ACTIVE_STATES = ['PENDING', 'RUNNING'];

function fmtDuration(seconds: number | null | undefined, emptyText: string = '计算中'): string {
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
  if (status === 'SUCCESS') {
    return (
      <span className="chip chip--ok">
        <CheckCircle2 size={10} /> SUCCESS
      </span>
    );
  }
  if (status === 'RUNNING') {
    return (
      <span className="chip chip--warn">
        <RefreshCw size={10} className="spin" /> RUNNING
      </span>
    );
  }
  if (status === 'PARTIAL_SUCCESS') {
    return (
      <span className="chip chip--warn">
        <TriangleAlert size={10} /> PARTIAL
      </span>
    );
  }
  if (status === 'FAILED' || status === 'INTERRUPTED') {
    return (
      <span className="chip chip--danger">
        <XCircle size={10} /> {status}
      </span>
    );
  }
  if (status === 'PAUSED') {
    return (
      <span className="chip chip--warn">
        <Pause size={9} /> PAUSED
      </span>
    );
  }
  if (status === 'CANCELLED') {
    return (
      <span className="chip">
        <Square size={9} /> CANCELLED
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
  onSelectTaskId,
  onTaskCompleted,
}) => {
  const [task, setTask] = useState<AcquisitionTaskRecord | null>(null);
  const [recent, setRecent] = useState<AcquisitionTaskRecord[]>([]);
  const [loadingRecent, setLoadingRecent] = useState(false);
  const [message, setMessage] = useState<string | null>(null);
  const completedRef = useRef<string | null>(null);

  useModalBehavior(isOpen, onClose);

  const loadRecent = useCallback(async () => {
    setLoadingRecent(true);
    try {
      const res = await listAcquisitionTasks(12);
      setRecent(res.tasks ?? []);
    } catch {
      setRecent([]);
    } finally {
      setLoadingRecent(false);
    }
  }, []);

  useEffect(() => {
    if (!isOpen) return;
    void loadRecent();
  }, [isOpen, loadRecent]);

  // Stream live SSE progress for the selected task (with automatic polling fallback).
  useEffect(() => {
    if (!isOpen || !activeTaskId) {
      setTask(null);
      return;
    }
    let cancelled = false;
    let lastStatus = '';

    const loadFullDetail = async () => {
      try {
        const full = await fetchAcquisitionTask(activeTaskId);
        if (!cancelled) {
          setTask(full);
          lastStatus = full.status;
          if (
            (full.status === 'SUCCESS' ||
              (full.status === 'PARTIAL_SUCCESS' && full.completed_symbols > 0)) &&
            completedRef.current !== full.task_id
          ) {
            completedRef.current = full.task_id;
            onTaskCompleted();
          }
        }
      } catch {
        /* SSE handler or recent list handles availability */
      }
    };

    void loadFullDetail();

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
        if (snap.status !== lastStatus || terminal) {
          lastStatus = snap.status;
          void loadFullDetail();
        }
        if (
          (snap.status === 'SUCCESS' || (snap.status === 'PARTIAL_SUCCESS' && snap.completed_symbols > 0)) &&
          completedRef.current !== snap.task_id
        ) {
          completedRef.current = snap.task_id;
          onTaskCompleted();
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
  }, [isOpen, activeTaskId, onTaskCompleted, loadRecent]);

  if (!isOpen) return null;

  const act = async (fn: () => Promise<unknown>, okText: string, failText: string) => {
    try {
      await fn();
      setMessage(okText);
      if (activeTaskId) setTask(await fetchAcquisitionTask(activeTaskId));
      void loadRecent();
    } catch (err) {
      const friendly = parseApiError(err);
      setMessage(`${failText}: ${friendly.message}`);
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
      <aside className="drawer" role="dialog" aria-modal="true" aria-label="行情采集任务监视器">
        <div className="drawer__head">
          <div className="flex items-center gap-2">
            <Activity size={14} className="text-warm-600" />
            <div className="flex flex-col">
              <span className="eyebrow">ORCHESTRATION · 任务编排</span>
              <span className="text-[0.85rem] font-semibold text-warm-900">采集任务监视器</span>
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() =>
                act(cleanupZombieTasks, '僵尸任务巡检完成', '巡检失败')
              }
              title="清理失联超过 120 秒的任务"
            >
              <Trash2 size={11} />
              巡检
            </button>
            <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
              <X size={14} />
            </button>
          </div>
        </div>

        <div className="drawer__body">
          {message && (
            <div className="note note--info">
              <span className="flex-1">{message}</span>
              <button
                type="button"
                className="text-warm-400"
                onClick={() => setMessage(null)}
                aria-label="关闭提示"
              >
                <X size={11} />
              </button>
            </div>
          )}

          {task ? (
            <div className="task-card">
              <div className="task-card__head">
                <div className="flex min-w-0 flex-col gap-1">
                  <div className="flex items-center gap-2">
                    <span className="num text-[0.74rem] font-semibold text-warm-900">
                      {task.task_id}
                    </span>
                    <StatusChip status={task.status} />
                  </div>
                  <span className="eyebrow">
                    {task.timeframe} · {task.start_date} → {task.end_date} · 创建 {fmtClock(task.created_at)}
                  </span>
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                  {isRunning && (
                    <>
                      <button
                        type="button"
                        className="btn btn--ghost"
                        onClick={() =>
                          act(
                            () => pauseAcquisitionTask(task.task_id),
                            '已请求在检查点暂停任务',
                            '暂停失败',
                          )
                        }
                      >
                        <Pause size={10} />
                        暂停
                      </button>
                      <button
                        type="button"
                        className="btn btn--ghost"
                        onClick={() =>
                          act(
                            () => cancelAcquisitionTask(task.task_id),
                            '已发送取消任务请求',
                            '取消失败',
                          )
                        }
                      >
                        <Square size={10} />
                        取消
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
                      onClick={() =>
                        act(
                          () => resumeAcquisitionTask(task.task_id),
                          '已从检查点断点续传',
                          '续传失败',
                        )
                      }
                    >
                      <Play size={10} />
                      断点续传
                    </button>
                  )}
                  {failedCount > 0 && !isRunning && (
                    <button
                      type="button"
                      className="btn btn--ghost"
                      onClick={() =>
                        act(
                          () => retryFailedAcquisitionTask(task.task_id),
                          '已启动仅重试失败标的',
                          '重试失败',
                        )
                      }
                    >
                      <RotateCcw size={10} />
                      仅重试失败标的 ({failedCount})
                    </button>
                  )}
                </div>
              </div>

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
                  <span className="absolute inset-0 grid place-items-center num text-[0.74rem] font-semibold text-warm-900">
                    {clampedProgress.toFixed(0)}%
                  </span>
                </div>

                <div className="flex min-w-0 flex-1 flex-col gap-1.5">
                  <div className="flex items-baseline justify-between gap-2">
                    <span className="eyebrow">
                      {isRunning && task.current_symbol
                        ? `当前拉取 · ${task.current_symbol}`
                        : '执行进度'}
                    </span>
                    <span className="num text-[0.72rem] text-warm-700">
                      已完成 {completedCount} · 跳过 {skippedCount} · 失败 {failedCount} · 待处理{' '}
                      {pendingCount}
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
                  <div className="flex flex-wrap items-center justify-between gap-x-2 text-[0.62rem] num text-warm-400">
                    <span className="flex items-center gap-1">
                      <span className={'led ' + (isRunning ? 'led--live' : 'led--off')} />
                      已耗时 {fmtDuration(task.elapsed_seconds, '0s')}
                      {' · '}
                      预计剩余 {isRunning ? fmtDuration(task.eta_seconds) : '0s'}
                      {task.symbols_per_minute != null ? ` · ${task.symbols_per_minute} 只/分` : ''}
                    </span>
                    <span>心跳 {fmtClock(task.last_heartbeat_at)}</span>
                  </div>
                </div>
              </div>

              {task.failed_items && task.failed_items.length > 0 && (
                <div className="mx-3 mb-2 rounded-[0.45rem] border border-warm-200 bg-warm-100 p-2">
                  <div className="flex items-center justify-between text-[0.64rem] font-semibold text-warm-700">
                    <span>失败标的原因摘要 ({task.failed_items.length})</span>
                    <span>支持断点或仅失败重试</span>
                  </div>
                  <div className="mt-1 flex max-h-24 flex-col gap-1 overflow-y-auto text-[0.62rem] text-warm-500">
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
                  <span>{parseApiError(new Error(task.error_message)).message}</span>
                </div>
              )}

              {task.items && task.items.length > 0 && (
                <div className="border-t border-warm-200">
                  <div className="flex items-center justify-between px-3 py-1.5">
                    <span className="eyebrow">标的执行明细</span>
                    <span className="eyebrow">{task.items.length}</span>
                  </div>
                  <div className="max-h-56 overflow-y-auto">
                    {task.items.map((item) => (
                      <div className="task-item flex-col items-stretch gap-1" key={item.item_id}>
                        <div className="flex items-center justify-between gap-2">
                          <span className="flex items-center gap-2">
                            <span className="num text-[0.72rem] font-semibold text-warm-900">
                              {item.symbol}
                            </span>
                            {item.row_count > 0 && (
                              <span className="num text-[0.6rem] text-warm-400">
                                {item.row_count} 行
                              </span>
                            )}
                          </span>
                          <span className="flex items-center gap-2">
                            {item.execution_latency_ms != null && (
                              <span className="num text-[0.6rem] text-warm-400">
                                {item.execution_latency_ms.toFixed(0)}ms
                              </span>
                            )}
                            <StatusChip status={item.status} />
                          </span>
                        </div>
                        {item.error_message && (
                          <span className="text-[0.62rem] text-warm-500">
                            {parseApiError(new Error(item.error_message)).title}：{parseApiError(new Error(item.error_message)).message}
                          </span>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </div>
          ) : (
            <div className="panel-empty">
              <span className="text-[0.74rem] font-medium text-warm-600">暂无选中的采集任务</span>
              <span className="text-[0.66rem] text-warm-400">
                点击下方历史任务可切换监视目标，或在「更新行情」中创建新任务。
              </span>
            </div>
          )}

          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between">
              <span className="eyebrow">HISTORY · 历史与近期任务</span>
              {loadingRecent && <RefreshCw size={11} className="spin text-warm-400" />}
            </div>
            <div className="task-card">
              {recent.length === 0 ? (
                <div className="px-3 py-4 text-center text-[0.7rem] text-warm-400">
                  暂无任务记录
                </div>
              ) : (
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
                        <span className="num text-[0.7rem] font-semibold text-warm-900">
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
                      <span className="num text-[0.66rem] text-warm-600">
                        {item.completed_symbols}/{item.total_symbols}
                      </span>
                      <span className="eyebrow">{fmtClock(item.created_at)}</span>
                    </span>
                  </button>
                ))
              )}
            </div>
          </div>

          <div className="note">
            <span>
              任务状态由 SQLite WAL 事务表持久化，前端通过 SSE 实时推送进度（断线自动降级轮询），进程重启后可断点续传失败标的。
            </span>
          </div>
        </div>
      </aside>
    </>
  );
};
