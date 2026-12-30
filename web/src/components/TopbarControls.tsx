import React from 'react';
import { HelpCircle } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type { AcquisitionTaskEventSnapshot } from '../types';
import { Tooltip } from './Tooltip';

export interface TopbarTaskMenuProps {
  activeTask?: AcquisitionTaskEventSnapshot | null;
  activeTasks: AcquisitionTaskEventSnapshot[];
  unifiedExtraActive: number;
  totalActiveCount?: number;
  activeCountAuthoritative?: boolean;
  taskMenuOpen: boolean;
  onToggleTaskMenu: () => void;
  onCloseTaskMenu: () => void;
  onOpenMonitor: () => void;
  onSelectTaskId?: (taskId: string) => void;
}

export const TopbarTaskMenu: React.FC<TopbarTaskMenuProps> = ({
  activeTask,
  activeTasks,
  unifiedExtraActive,
  totalActiveCount,
  activeCountAuthoritative,
  taskMenuOpen,
  onToggleTaskMenu,
  onCloseTaskMenu,
  onOpenMonitor,
  onSelectTaskId,
}) => {
  const { t } = useI18n();
  const hasRunning =
    (typeof totalActiveCount === 'number' && totalActiveCount > 0) ||
    (activeTask && (activeTask.status === 'PENDING' || activeTask.status === 'RUNNING')) ||
    activeTasks.length > 0 ||
    unifiedExtraActive > 0;
  if (!hasRunning) return null;

  const runningList =
    activeTasks.length > 0
      ? activeTasks
      : activeTask && (activeTask.status === 'PENDING' || activeTask.status === 'RUNNING')
        ? [activeTask]
        : [];
  const isAuthoritative =
    activeCountAuthoritative !== undefined
      ? activeCountAuthoritative
      : typeof totalActiveCount === 'number';
  const totalActiveJobs =
    typeof totalActiveCount === 'number'
      ? totalActiveCount
      : runningList.length + unifiedExtraActive;
  const primaryTask =
    (activeTask && (activeTask.status === 'PENDING' || activeTask.status === 'RUNNING')
      ? activeTask
      : runningList[0]) ?? null;
  const pct = primaryTask ? primaryTask.progress_percent : 0;
  const countLabel = isAuthoritative
    ? t('top.runningTasksCount', { count: totalActiveJobs })
    : t('top.runningTasksAtLeast', { count: totalActiveJobs });

  return (
    <div className="relative shrink-0" data-no-drag="true">
      <button
        type="button"
        className="mini-progress"
        data-no-drag="true"
        data-testid="topbar-task-btn"
        data-count-authoritative={isAuthoritative ? 'true' : 'false'}
        data-active-count={totalActiveJobs}
        onClick={() => {
          if (runningList.length > 1) onToggleTaskMenu();
          else onOpenMonitor();
        }}
        title={countLabel}
        aria-label={t('top.miniProgressAria')}
      >
        <span className="led led--live" />
        <span className="num text-[length:var(--text-xs)] font-semibold">
          {primaryTask
            ? totalActiveJobs > 1
              ? `${isAuthoritative ? '' : '≥'}${totalActiveJobs} · ${pct.toFixed(0)}%`
              : `${pct.toFixed(0)}%`
            : countLabel}
        </span>
        {primaryTask && (
          <span className="mini-progress__track">
            <span
              className="mini-progress__fill"
              style={{
                width: `${Math.max(4, Math.min(100, pct))}%`,
              }}
            />
          </span>
        )}
      </button>
      {taskMenuOpen && runningList.length > 1 && (
        <div
          className="intraday-popover"
          role="menu"
          data-no-drag="true"
          style={{ minWidth: '14rem', right: 0, zIndex: 85 }}
        >
          {runningList.map((item) => (
            <button
              type="button"
              key={item.task_id}
              role="menuitem"
              className="intraday-menu-item"
              onClick={() => {
                onCloseTaskMenu();
                onSelectTaskId?.(item.task_id);
                onOpenMonitor();
              }}
            >
              <span className="num truncate">{item.task_id.slice(0, 12)}</span>
              <span className="num text-[length:var(--text-xs)] opacity-80">
                {item.progress_percent.toFixed(0)}%
              </span>
            </button>
          ))}
        </div>
      )}
    </div>
  );
};

export interface TopbarShortcutsPopoverProps {
  open: boolean;
  isMac: boolean;
  onToggle: () => void;
}

export const TopbarShortcutsPopover: React.FC<TopbarShortcutsPopoverProps> = ({
  open,
  isMac,
  onToggle,
}) => {
  const { t } = useI18n();
  return (
    <div className="relative" data-no-drag="true">
      <Tooltip content={t('top.shortcuts.tooltip')} side="bottom">
        <button
          type="button"
          className="btn btn--icon h-[1.95rem] w-[1.95rem] rounded-full"
          data-testid="topbar-shortcuts-btn"
          onClick={onToggle}
          aria-label={t('top.shortcuts.title')}
          aria-expanded={open}
        >
          <HelpCircle size={13} />
        </button>
      </Tooltip>
      {open && (
        <div
          className="absolute right-0 top-[2.3rem] z-50 w-56 rounded-lg border border-[var(--line)] bg-[var(--surface)] p-3 text-[length:var(--text-xs)] shadow-lg"
          role="dialog"
          aria-label={t('top.shortcuts.title')}
          data-testid="topbar-shortcuts-popover"
        >
          <div className="mb-1.5 font-semibold text-[var(--ink)]">{t('top.shortcuts.title')}</div>
          <div className="flex flex-col gap-1 text-[var(--ink-soft)]">
            <div className="flex justify-between">
              <span>{t('top.shortcuts.search')}</span>
              <kbd className="font-mono text-[var(--ink-muted)]">
                {isMac ? '⌘K' : 'Ctrl+K'} / /
              </kbd>
            </div>
            <div className="flex justify-between">
              <span>{t('top.shortcuts.dock')}</span>
              <kbd className="font-mono text-[var(--ink-muted)]">{isMac ? '⌘J' : 'Ctrl+J'}</kbd>
            </div>
            <div className="flex justify-between">
              <span>{t('top.shortcuts.help')}</span>
              <kbd className="font-mono text-[var(--ink-muted)]">?</kbd>
            </div>
            <div className="flex justify-between">
              <span>{t('top.shortcuts.close')}</span>
              <kbd className="font-mono text-[var(--ink-muted)]">Esc</kbd>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
