import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowDownToLine,
  Check,
  Copy,
  Download,
  FolderOpen,
  PauseCircle,
  PlayCircle,
  RefreshCw,
  ScrollText,
  Search,
  Trash2,
} from 'lucide-react';
import { exportSystemLogs, fetchSystemLogs, subscribeSystemLogs } from '../api';
import { parseApiError } from '../lib/errorMessages';
import type { SystemLogEntry, SystemLogLevel, SystemLogModule } from '../types';
import { useI18n } from '../i18n/I18nContext';

interface LogsPageProps {
  onBackToMarket: () => void;
}

const MAX_LOG_ROWS = 1500;

type LevelFilter = 'ALL' | 'INFO' | 'WARNING' | 'ERROR';
type ModuleFilter = 'all' | SystemLogModule;

const LEVEL_OPTIONS: Array<{ id: LevelFilter; label: string }> = [
  { id: 'ALL', label: 'ALL' },
  { id: 'INFO', label: 'INFO' },
  { id: 'WARNING', label: 'WARN' },
  { id: 'ERROR', label: 'ERROR' },
];

const MODULE_OPTION_IDS: ModuleFilter[] = ['all', 'acquisition', 'storage', 'api', 'system'];

function moduleLabelKey(
  id: ModuleFilter,
): 'logs.modAll' | 'logs.modAcq' | 'logs.modStorage' | 'logs.modApi' | 'logs.modSystem' {
  if (id === 'acquisition') return 'logs.modAcq';
  if (id === 'storage') return 'logs.modStorage';
  if (id === 'api') return 'logs.modApi';
  if (id === 'system') return 'logs.modSystem';
  return 'logs.modAll';
}

function fmtLogClock(iso: string): string {
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso.slice(11, 23) || iso;
    const hh = String(d.getHours()).padStart(2, '0');
    const mm = String(d.getMinutes()).padStart(2, '0');
    const ss = String(d.getSeconds()).padStart(2, '0');
    const ms = String(d.getMilliseconds()).padStart(3, '0');
    return `${hh}:${mm}:${ss}.${ms}`;
  } catch {
    return iso;
  }
}

function renderHighlighted(text: string, needle: string): React.ReactNode {
  const q = needle.trim();
  if (!q) return text;
  const escaped = q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const parts = text.split(new RegExp(`(${escaped})`, 'gi'));
  return parts.map((part, idx) =>
    part.toLowerCase() === q.toLowerCase() ? (
      <mark key={idx} className="logs-highlight">
        {part}
      </mark>
    ) : (
      <React.Fragment key={idx}>{part}</React.Fragment>
    ),
  );
}

export const LogsPage: React.FC<LogsPageProps> = ({
  onBackToMarket,
}) => {
  const { locale, t } = useI18n();
  const [entries, setEntries] = useState<SystemLogEntry[]>([]);
  const [counts, setCounts] = useState<Record<string, number>>({
    ALL: 0,
    INFO: 0,
    WARNING: 0,
    ERROR: 0,
  });
  const [levelFilter, setLevelFilter] = useState<LevelFilter>('ALL');
  const [moduleFilter, setModuleFilter] = useState<ModuleFilter>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [clearedAfterId, setClearedAfterId] = useState(0);
  const [autoScroll, setAutoScroll] = useState(true);
  const [streamStatus, setStreamStatus] = useState<
    'connecting' | 'live' | 'reconnecting' | 'error'
  >('connecting');
  const [notice, setNotice] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const [exporting, setExporting] = useState(false);

  const viewportRef = useRef<HTMLDivElement | null>(null);
  const seenIdsRef = useRef<Set<number>>(new Set());

  const loadSnapshot = useCallback(async () => {
    try {
      const res = await fetchSystemLogs({ limit: 500, suppressAuthEvent: true });
      const seen = new Set<number>();
      for (const item of res.items) seen.add(item.id);
      seenIdsRef.current = seen;
      setEntries(res.items.slice(-MAX_LOG_ROWS));
      setCounts(res.counts);
    } catch (err) {
      const friendly = parseApiError(err);
      setNotice(friendly.message);
    }
  }, []);

  useEffect(() => {
    seenIdsRef.current.clear();
    void loadSnapshot();

    const unsub = subscribeSystemLogs(
      { tail: 200 },
      (entry) => {
        if (seenIdsRef.current.has(entry.id)) return;
        seenIdsRef.current.add(entry.id);
        setEntries((prev) => {
          const next = [...prev, entry];
          if (next.length > MAX_LOG_ROWS) {
            const dropped = next.splice(0, next.length - MAX_LOG_ROWS);
            for (const d of dropped) seenIdsRef.current.delete(d.id);
          }
          return next;
        });
        setCounts((prev) => ({
          ...prev,
          ALL: (prev.ALL ?? 0) + 1,
          [entry.level]: (prev[entry.level] ?? 0) + 1,
        }));
      },
      (status) => {
        setStreamStatus(status);
      },
    );

    return () => {
      unsub();
    };
  }, [loadSnapshot]);

  const visibleEntries = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return entries.filter((item) => {
      if (item.id <= clearedAfterId) return false;
      if (levelFilter !== 'ALL' && item.level !== levelFilter) return false;
      if (moduleFilter !== 'all' && item.module !== moduleFilter) return false;
      if (q) {
        return (
          item.message.toLowerCase().includes(q) ||
          item.logger.toLowerCase().includes(q) ||
          item.module.toLowerCase().includes(q)
        );
      }
      return true;
    });
  }, [entries, clearedAfterId, levelFilter, moduleFilter, searchQuery]);

  // Auto-follow newest log lines when enabled
  useEffect(() => {
    if (!autoScroll) return;
    const el = viewportRef.current;
    if (!el) return;
    el.scrollTop = el.scrollHeight;
  }, [visibleEntries, autoScroll]);

  const handleViewportScroll = () => {
    const el = viewportRef.current;
    if (!el) return;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    if (distanceFromBottom > 36 && autoScroll) {
      setAutoScroll(false);
    } else if (distanceFromBottom <= 12 && !autoScroll) {
      setAutoScroll(true);
    }
  };

  const jumpToBottom = () => {
    setAutoScroll(true);
    const el = viewportRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  };

  const handleClearView = () => {
    const maxId = entries.reduce((acc, cur) => Math.max(acc, cur.id), clearedAfterId);
    setClearedAfterId(maxId);
    setNotice(t('logs.clearNotice'));
  };

  const handleCopyAll = async () => {
    const text = visibleEntries
      .map(
        (it) =>
          `${it.ts} | ${it.level.padEnd(7)} | ${it.module.padEnd(11)} | ${it.logger} | ${it.message}`,
      )
      .join('\n');
    try {
      await navigator.clipboard.writeText(text || t('logs.copyEmpty'));
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setNotice(t('logs.copyFail'));
    }
  };

  const handleExport = async () => {
    setExporting(true);
    setNotice(null);
    try {
      const { blob, filename } = await exportSystemLogs({
        format: 'zip',
        level: levelFilter,
        module: moduleFilter,
        q: searchQuery.trim() || undefined,
      });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setNotice(t('logs.exportOk', { filename }));
    } catch (err) {
      const friendly = parseApiError(err, locale);
      setNotice(t('logs.exportFail', { message: friendly.message }));
    } finally {
      setExporting(false);
    }
  };

  const handleOpenLogsDir = async () => {
    const bridgeFn = window.pywebview?.api?.open_logs_dir;
    if (typeof bridgeFn === 'function') {
      try {
        await bridgeFn();
        setNotice(t('logs.openDirDesktopOk'));
        return;
      } catch {
        /* fallback cleanly to browser copy prompt */
      }
    }
    try {
      await navigator.clipboard.writeText('logs/');
      setNotice(t('logs.openDirBrowserOk'));
    } catch {
      setNotice(t('logs.openDirBrowserNoClip'));
    }
  };

  const levelBadgeClass = (lvl: SystemLogLevel) => `logs-lvl logs-lvl--${lvl}`;

  return (
    <section className="logs-page" aria-label={t('logs.aria')}>
      <div className="logs-toolbar">
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            className="moss-pill"
            onClick={onBackToMarket}
            title={t('logs.backTitle')}
          >
            <ArrowLeft size={11} />
            <span>{t('logs.backBtn')}</span>
          </button>

          <div className="flex items-center gap-2">
            <ScrollText size={15} style={{ color: 'var(--accent)' }} />
            <div className="flex flex-col">
              <span className="eyebrow">{t('logs.eyebrow')}</span>
              <span className="text-[0.8rem] font-semibold text-[var(--ink)]">
                {t('logs.title')}
              </span>
            </div>
          </div>

          <span className="moss-pill">
            <span
              className={
                'led ' +
                (streamStatus === 'live'
                  ? 'led--live'
                  : streamStatus === 'error'
                    ? 'led--off'
                    : 'led--warn')
              }
            />
            <span>
              {streamStatus === 'live'
                ? t('logs.sseLive')
                : streamStatus === 'reconnecting'
                  ? t('logs.sseReconnecting')
                  : streamStatus === 'error'
                    ? t('logs.sseError')
                    : t('logs.sseConnecting')}
            </span>
          </span>
        </div>

        <div className="flex flex-wrap items-center gap-1.5">

          <button
            type="button"
            className={'moss-pill ' + (autoScroll ? 'moss-pill--lime' : '')}
            onClick={() => (autoScroll ? setAutoScroll(false) : jumpToBottom())}
          >
            {autoScroll ? <PauseCircle size={11} /> : <PlayCircle size={11} />}
            <span>{autoScroll ? t('logs.autoScrollOn') : t('logs.autoScrollOff')}</span>
          </button>

          {!autoScroll && (
            <button type="button" className="moss-pill" onClick={jumpToBottom}>
              <ArrowDownToLine size={11} />
              <span>{t('logs.jumpBottom')}</span>
            </button>
          )}

          <button type="button" className="moss-pill" onClick={handleClearView}>
            <Trash2 size={11} />
            <span>{t('logs.clearView')}</span>
          </button>

          <button type="button" className="moss-pill" onClick={() => void handleCopyAll()}>
            {copied ? <Check size={11} /> : <Copy size={11} />}
            <span>{copied ? t('logs.copied') : t('logs.copyAll')}</span>
          </button>

          <button
            type="button"
            className="moss-pill moss-pill--lime"
            disabled={exporting}
            onClick={() => void handleExport()}
          >
            {exporting ? <RefreshCw size={11} className="spin" /> : <Download size={11} />}
            <span>{t('logs.exportBtn')}</span>
          </button>

          <button type="button" className="moss-pill" onClick={() => void handleOpenLogsDir()}>
            <FolderOpen size={11} />
            <span>{t('logs.openDirBtn')}</span>
          </button>
        </div>
      </div>

      <div className="logs-toolbar">
        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t('logs.levelGroup')}>
          {LEVEL_OPTIONS.map((opt) => (
            <button
              type="button"
              key={opt.id}
              className="logs-level-pill"
              data-active={levelFilter === opt.id}
              onClick={() => setLevelFilter(opt.id)}
            >
              <span>{opt.label}</span>
              <span className="num text-[0.58rem] text-[var(--ink-faint)]">
                {counts[opt.id] ?? 0}
              </span>
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label={t('logs.moduleGroup')}>
          {MODULE_OPTION_IDS.map((mod) => (
            <button
              type="button"
              key={mod}
              className="logs-level-pill"
              data-active={moduleFilter === mod}
              onClick={() => setModuleFilter(mod)}
            >
              {t(moduleLabelKey(mod))}
            </button>
          ))}
        </div>

        <div className="relative min-w-[14rem] flex-1 max-w-[24rem]">
          <Search
            size={12}
            className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-[var(--ink-faint)]"
          />
          <input
            type="text"
            className="input pl-7 py-1 text-[0.7rem]"
            placeholder={t('logs.searchPlaceholder')}
            value={searchQuery}
            onChange={(e) => setSearchQuery(e.target.value)}
          />
        </div>
      </div>

      {notice && (
        <div className="note note--info flex items-center justify-between gap-2 px-3 py-1.5 text-[0.68rem]">
          <span>{notice}</span>
          <button
            type="button"
            className="text-[var(--ink-faint)] hover:text-[var(--ink)]"
            onClick={() => setNotice(null)}
          >
            {t('logs.closeNotice')}
          </button>
        </div>
      )}

      <div
        ref={viewportRef}
        className="logs-viewport"
        onScroll={handleViewportScroll}
        role="log"
        aria-live="polite"
      >
        {visibleEntries.length === 0 ? (
          <div className="grid h-full place-items-center text-center text-[0.72rem] text-[var(--ink-faint)]">
            <span>{t('logs.emptyText')}</span>
          </div>
        ) : (
          visibleEntries.map((entry) => (
            <div key={entry.id} className="logs-line">
              <span className="num text-[var(--ink-faint)]">{fmtLogClock(entry.ts)}</span>
              <span className={levelBadgeClass(entry.level)}>{entry.level}</span>
              <span className="logs-mod-tag">{t(moduleLabelKey(entry.module))}</span>
              <span className="logs-line__logger truncate text-[var(--ink-muted)]" title={entry.logger}>
                {renderHighlighted(entry.logger, searchQuery)}
              </span>
              <span className="min-w-0 break-all text-[var(--ink-soft)]">
                {renderHighlighted(entry.message, searchQuery)}
              </span>
            </div>
          ))
        )}
      </div>
    </section>
  );
};
