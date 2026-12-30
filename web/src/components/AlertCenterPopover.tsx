import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Bell, Check, CheckCheck, Trash2, X } from 'lucide-react';
import {
  deleteAlertRule,
  fetchAlertEvents,
  fetchAlertRules,
  markAlertEventRead,
  markAllAlertEventsRead,
  subscribeSharedMarketAlerts,
  updateAlertRule,
} from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { clamp } from '../lib/format';
import type { AlertEventItem, AlertRuleItem } from '../types';
import { Tooltip } from './Tooltip';

export interface AlertCenterPopoverProps {
  selectedSymbol?: string;
  onSelectSymbol: (symbol: string) => void;
}

type CenterTab = 'unread' | 'all' | 'rules';

/**
 * TopBar Bell Alert Center popover (`v0.9.9`).
 * - Pure matte high-contrast dual theme (no blur overlays).
 * - `createPortal(..., document.body)` + viewport boundary clamping.
 * - Subscribes to `/api/v1/market/stream` (`include_indices: false, include_alerts: true`)
 *   for instant real-time unread badge updates, C5 Toast, and desktop toast bridge.
 */
export const AlertCenterPopover: React.FC<AlertCenterPopoverProps> = ({
  selectedSymbol,
  onSelectSymbol,
}) => {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [tab, setTab] = useState<CenterTab>('unread');
  const [events, setEvents] = useState<AlertEventItem[]>([]);
  const [rules, setRules] = useState<AlertRuleItem[]>([]);
  const [unreadCount, setUnreadCount] = useState(0);
  const [loading, setLoading] = useState(false);
  const [pos, setPos] = useState<{ top: number; left: number }>({ top: 48, left: 0 });
  const [sseState, setSseState] = useState<'connecting' | 'live' | 'paused' | 'reconnecting' | 'error'>(
    'connecting',
  );

  const btnRef = useRef<HTMLButtonElement | null>(null);
  const panelRef = useRef<HTMLDivElement | null>(null);

  const closePopover = useCallback(() => setOpen(false), []);

  useModalBehavior(open, closePopover, {
    containerRef: panelRef,
  });

  const refreshUnread = useCallback(async () => {
    try {
      const res = await fetchAlertEvents({ unread_only: false, limit: 40 });
      setEvents(res.events);
      setUnreadCount(res.unread_count);
    } catch {
      /* ignore transient offline bootstrap */
    }
  }, []);

  const refreshRules = useCallback(async () => {
    try {
      const res = await fetchAlertRules();
      setRules(res.rules);
    } catch {
      /* ignore transient offline bootstrap */
    }
  }, []);

  useEffect(() => {
    void refreshUnread();
  }, [refreshUnread]);

  useEffect(() => {
    const unsub = subscribeSharedMarketAlerts(
      (payload) => {
        setUnreadCount(payload.unread_count);
        setEvents((prev) => {
          if (prev.some((e) => e.event_id === payload.event.event_id)) return prev;
          return [payload.event, ...prev].slice(0, 60);
        });
        emitToast({
          variant: payload.event.severity === 'critical' ? 'error' : 'warning',
          message: t('alert.triggeredToast', { title: payload.event.title }),
        });
        const notify = window.pywebview?.api?.send_desktop_notification;
        if (typeof notify === 'function') {
          void notify(payload.event.title, payload.event.message, payload.event.symbol);
        }
      },
      setSseState,
    );
    return unsub;
  }, [selectedSymbol, t]);

  const computePos = useCallback(() => {
    const rect = btnRef.current?.getBoundingClientRect();
    if (!rect) return;
    const panelW = 360;
    const rawLeft = rect.right - panelW;
    const left = clamp(rawLeft, 12, Math.max(12, window.innerWidth - panelW - 12));
    const top = clamp(rect.bottom + 8, 8, Math.max(8, window.innerHeight - 120));
    setPos({ top, left });
  }, []);

  const handleToggle = useCallback(async () => {
    if (!open) {
      computePos();
      setOpen(true);
      setLoading(true);
      await Promise.all([refreshUnread(), refreshRules()]);
      setLoading(false);
    } else {
      setOpen(false);
    }
  }, [open, computePos, refreshUnread, refreshRules]);

  useEffect(() => {
    if (!open) return;
    const onResize = () => computePos();
    const onDocDown = (e: MouseEvent) => {
      const target = e.target as Node | null;
      if (!target) return;
      if (panelRef.current?.contains(target) || btnRef.current?.contains(target)) return;
      setOpen(false);
    };
    window.addEventListener('resize', onResize);
    window.addEventListener('mousedown', onDocDown);
    return () => {
      window.removeEventListener('resize', onResize);
      window.removeEventListener('mousedown', onDocDown);
    };
  }, [open, computePos]);

  const visibleEvents =
    tab === 'unread' ? events.filter((ev) => !ev.is_read) : events;

  const handleMarkRead = async (eventId: string) => {
    try {
      const res = await markAlertEventRead(eventId);
      setUnreadCount(res.unread_count);
      setEvents((prev) =>
        prev.map((ev) => (ev.event_id === eventId ? { ...ev, is_read: true } : ev)),
      );
    } catch {
      /* ignore transient error */
    }
  };

  const handleMarkAllRead = async () => {
    try {
      await markAllAlertEventsRead();
      setUnreadCount(0);
      setEvents((prev) => prev.map((ev) => ({ ...ev, is_read: true })));
    } catch {
      /* ignore transient error */
    }
  };

  const handleToggleRule = async (rule: AlertRuleItem) => {
    try {
      const updated = await updateAlertRule(rule.rule_id, { enabled: !rule.enabled });
      setRules((prev) => prev.map((r) => (r.rule_id === rule.rule_id ? updated : r)));
    } catch {
      /* ignore transient error */
    }
  };

  const handleDeleteRule = async (ruleId: string) => {
    try {
      await deleteAlertRule(ruleId);
      setRules((prev) => prev.filter((r) => r.rule_id !== ruleId));
      emitToast({ variant: 'info', message: t('alert.deletedToast') });
    } catch {
      /* ignore transient error */
    }
  };

  const ruleTypeLabel = (rt: string): string => {
    if (rt === 'price_breakout') return t('alert.typePriceBreakout');
    if (rt === 'daily_pct_change') return t('alert.typeDailyPct');
    if (rt === 'high_impact_news') return t('alert.typeHighImpactNews');
    if (rt === 'ai_direction_flip') return t('alert.typeAiFlip');
    return rt;
  };

  return (
    <>
      <Tooltip content={t('alert.bellAria')} side="bottom">
        <button
          ref={btnRef}
          type="button"
          className="btn btn--icon relative h-[1.95rem] w-[1.95rem] shrink-0 rounded-full"
          data-testid="topbar-alerts-btn"
          data-no-drag="true"
          aria-label={t('alert.bellAria')}
          aria-expanded={open}
          onClick={() => void handleToggle()}
        >
          <Bell size={13} />
          {unreadCount > 0 && (
            <span
              className="num absolute -top-0.5 -right-0.5 inline-flex min-w-[1rem] items-center justify-center rounded-full px-1 text-[0.75rem] font-bold leading-none"
              style={{
                background: 'var(--accent)',
                color: 'var(--accent-ink)',
                border: '1px solid var(--paper)',
              }}
              data-testid="topbar-alerts-badge"
            >
              {unreadCount > 99 ? '99+' : unreadCount}
            </span>
          )}
        </button>
      </Tooltip>

      {open &&
        createPortal(
          <div
            ref={panelRef}
            role="dialog"
            aria-label={t('alert.centerTitle')}
            data-testid="alert-center-popover"
            data-no-drag="true"
            className="fixed z-[1200] flex max-h-[70vh] w-[360px] max-w-[calc(100vw-24px)] flex-col overflow-hidden rounded-xl border border-[var(--line-strong)] bg-[var(--surface-elevated)] text-[var(--ink)] shadow-[var(--shadow-dialog)]"
            style={{ top: pos.top, left: pos.left }}
          >
            <div className="flex items-center justify-between border-b border-[var(--line)] px-3 py-2">
              <div className="flex items-center gap-2">
                <Bell size={13} />
                <span className="text-[length:var(--text-sm)] font-semibold">
                  {t('alert.centerTitle')}
                </span>
                <span
                  className="text-[length:var(--text-xs)] text-[var(--ink-faint)]"
                  title={sseState}
                >
                  {sseState === 'live'
                    ? t('prov.sseLive')
                    : sseState === 'paused'
                      ? t('prov.ssePaused')
                      : t('prov.sseReconnecting')}
                </span>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={closePopover}
                aria-label={t('alert.cancelBtn')}
              >
                <X size={13} />
              </button>
            </div>

            <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] px-3 py-1.5">
              <div className="seg">
                <button
                  type="button"
                  className="seg__item"
                  data-active={tab === 'unread'}
                  onClick={() => setTab('unread')}
                >
                  {t('alert.filterUnread')} ({unreadCount})
                </button>
                <button
                  type="button"
                  className="seg__item"
                  data-active={tab === 'all'}
                  onClick={() => setTab('all')}
                >
                  {t('alert.filterAll')}
                </button>
                <button
                  type="button"
                  className="seg__item"
                  data-active={tab === 'rules'}
                  onClick={() => setTab('rules')}
                >
                  {t('alert.tabRules')} ({rules.length})
                </button>
              </div>
              {tab !== 'rules' && unreadCount > 0 && (
                <button
                  type="button"
                  className="btn btn--ghost h-[1.5rem] px-2 text-[length:var(--text-xs)]"
                  onClick={() => void handleMarkAllRead()}
                >
                  <CheckCheck size={12} />
                  {t('alert.markAllRead')}
                </button>
              )}
            </div>

            <div className="flex-1 overflow-y-auto p-2">
              {loading ? (
                <div className="px-2 py-6 text-center text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                  …
                </div>
              ) : tab === 'rules' ? (
                rules.length === 0 ? (
                  <div className="px-2 py-6 text-center text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                    {t('alert.emptyRules')}
                  </div>
                ) : (
                  <ul className="flex flex-col gap-1.5">
                    {rules.map((r) => (
                      <li
                        key={r.rule_id}
                        className="flex items-center justify-between gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2.5 py-2"
                      >
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5">
                            <button
                              type="button"
                              className="num truncate text-[length:var(--text-xs)] font-semibold hover:underline"
                              onClick={() => {
                                if (r.symbol !== '*') {
                                  onSelectSymbol(r.symbol);
                                  setOpen(false);
                                }
                              }}
                            >
                              {r.symbol}
                            </button>
                            <span className="chip chip--quiet text-[0.75rem]">
                              {ruleTypeLabel(r.rule_type)}
                            </span>
                          </div>
                          {r.note && (
                            <p className="mt-0.5 truncate text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                              {r.note}
                            </p>
                          )}
                        </div>
                        <div className="flex shrink-0 items-center gap-1.5">
                          <input
                            type="checkbox"
                            className="checkbox"
                            checked={r.enabled}
                            aria-label={`${r.symbol} ${ruleTypeLabel(r.rule_type)}`}
                            onChange={() => void handleToggleRule(r)}
                          />
                          <button
                            type="button"
                            className="icon-btn"
                            aria-label={t('alert.deleteRule')}
                            onClick={() => void handleDeleteRule(r.rule_id)}
                          >
                            <Trash2 size={12} />
                          </button>
                        </div>
                      </li>
                    ))}
                  </ul>
                )
              ) : visibleEvents.length === 0 ? (
                <div className="px-2 py-6 text-center text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                  {t('alert.emptyEvents')}
                </div>
              ) : (
                <ul className="flex flex-col gap-1.5">
                  {visibleEvents.map((ev) => (
                    <li
                      key={ev.event_id}
                      className="rounded-lg border border-[var(--line)] bg-[var(--surface)] px-2.5 py-2"
                    >
                      <div className="flex items-start justify-between gap-2">
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center gap-1.5">
                            <span
                              className={
                                ev.severity === 'critical'
                                  ? 'chip chip--danger'
                                  : ev.severity === 'warning'
                                    ? 'chip chip--warn'
                                    : 'chip chip--quiet'
                              }
                            >
                              {ruleTypeLabel(ev.rule_type)}
                            </span>
                            <button
                              type="button"
                              className="num truncate text-[length:var(--text-xs)] font-semibold hover:underline"
                              onClick={() => {
                                if (ev.symbol !== '*') {
                                  onSelectSymbol(ev.symbol);
                                  setOpen(false);
                                }
                              }}
                            >
                              {ev.symbol}
                            </button>
                          </div>
                          <div className="mt-1 text-[length:var(--text-xs)] font-medium text-[var(--ink)]">
                            {ev.title}
                          </div>
                          <div className="mt-0.5 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                            {ev.message}
                          </div>
                          <div className="num mt-1 text-[0.75rem] text-[var(--ink-faint)]">
                            {ev.triggered_at.replace('T', ' ').slice(0, 19)}
                          </div>
                        </div>
                        {!ev.is_read && (
                          <button
                            type="button"
                            className="icon-btn shrink-0"
                            aria-label={t('alert.markRead')}
                            onClick={() => void handleMarkRead(ev.event_id)}
                          >
                            <Check size={12} />
                          </button>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>,
          document.body,
        )}
    </>
  );
};
