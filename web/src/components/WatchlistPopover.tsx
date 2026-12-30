import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ArrowDown, ArrowUp, ArrowUpDown, Download, Pin, PinOff, Search, Star, X } from 'lucide-react';
import {
  cycleWatchlistSymbol,
  sortWatchlistItems,
  useWatchlistShortcuts,
  type WatchlistSortMode,
} from '../hooks/useWatchlistShortcuts';
import { useI18n } from '../i18n/I18nContext';
import { clamp, fmtPct, fmtPrice, formatSecurityDisplayName, tone } from '../lib/format';
import type { ColorScheme, Security, WatchlistItem } from '../types';

export const WATCHLIST_PINNED_STORAGE_KEY = 'mie.watchlistPinned';

function readWatchlistPinned(): boolean {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage.getItem(WATCHLIST_PINNED_STORAGE_KEY) === 'true';
    }
  } catch {
    /* ignore restricted storage */
  }
  return false;
}

function writeWatchlistPinned(next: boolean): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(WATCHLIST_PINNED_STORAGE_KEY, String(next));
    }
  } catch {
    /* ignore restricted storage */
  }
}

export interface WatchlistPopoverProps {
  watchlistItems: WatchlistItem[];
  securities: Security[];
  selectedSymbol: string;
  colorScheme: ColorScheme;
  watchlistBusy?: boolean;
  onOpenPopover?: () => void;
  onSelectSymbol: (symbol: string) => void;
  onRemoveWatchlistItem: (symbol: string) => void;
  onUpdateWatchlistBatch: () => void;
  onReorderWatchlist?: (items: Array<{ symbol: string; sort_order: number; group_name?: string }>) => void;
  onUpdateWatchlistMeta?: (symbol: string, patch: { note?: string; group_name?: string }) => void;
}

export function inferWatchlistRegionTag(
  symbol: string,
  market?: string | null,
  explicitRegion?: string | null,
): string {
  if (explicitRegion) return explicitRegion;
  if (market) {
    if (market === 'CN_A' || market === 'CN') return 'CN';
    if (market === 'CN_HK') return 'HK';
    if (market !== 'INDEX') return market;
  }
  const upper = symbol.toUpperCase();
  if (upper.endsWith('.SH') || upper.endsWith('.SZ') || upper.endsWith('.BJ')) return 'CN';
  if (upper.endsWith('.HK')) return 'HK';
  if (upper.endsWith('.TW') || upper.endsWith('.TWO')) return 'TW';
  if (upper.endsWith('.JP') || upper.endsWith('.T')) return 'JP';
  if (upper.endsWith('.KR') || upper.endsWith('.KS') || upper.endsWith('.KQ')) return 'KR';
  return 'US';
}

export function inferWatchlistCurrencyTag(
  regionTag: string,
  explicitCurrency?: string | null,
): string {
  if (explicitCurrency) return explicitCurrency;
  switch (regionTag) {
    case 'CN':
      return 'CNY';
    case 'HK':
      return 'HKD';
    case 'TW':
      return 'TWD';
    case 'JP':
      return 'JPY';
    case 'KR':
      return 'KRW';
    default:
      return 'USD';
  }
}

export function filterWatchlistItems(
  items: readonly WatchlistItem[],
  securities: readonly Security[],
  query: string,
): WatchlistItem[] {
  const kw = query.trim().toLowerCase();
  if (!kw) return [...items];

  const secBySym = new Map<string, Security>();
  for (const sec of securities) {
    secBySym.set(sec.symbol, sec);
  }

  return items.filter((item) => {
    const sec = secBySym.get(item.symbol);
    return (
      item.symbol.toLowerCase().includes(kw) ||
      (item.name || '').toLowerCase().includes(kw) ||
      (item.note || '').toLowerCase().includes(kw) ||
      (sec?.name || '').toLowerCase().includes(kw) ||
      (sec?.en_name || '').toLowerCase().includes(kw) ||
      (sec?.pinyin_initials || '').toLowerCase().includes(kw)
    );
  });
}

/**
 * TopBar right-side trigger pill and matte Portal popover listing watchlisted
 * symbols with on-demand local quote snapshots and cross-page navigation.
 */
export const WatchlistPopover: React.FC<WatchlistPopoverProps> = ({
  watchlistItems,
  securities,
  selectedSymbol,
  colorScheme,
  watchlistBusy = false,
  onOpenPopover,
  onSelectSymbol,
  onRemoveWatchlistItem,
  onUpdateWatchlistBatch,
  onReorderWatchlist,
  onUpdateWatchlistMeta,
}) => {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [sortMode, setSortMode] = useState<WatchlistSortMode>('default');
  const [pinned, setPinned] = useState<boolean>(readWatchlistPinned);
  const [activeGroup, setActiveGroup] = useState<string>('all');
  const [dragSymbol, setDragSymbol] = useState<string | null>(null);
  const [editingNoteSym, setEditingNoteSym] = useState<string | null>(null);
  const [noteDraft, setNoteDraft] = useState<string>('');
  const [popPos, setPopPos] = useState<{ top: number; left: number; width: number }>({
    top: 56,
    left: 240,
    width: 416,
  });

  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const filterInputRef = useRef<HTMLInputElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const scrollTopRef = useRef<number>(0);

  void colorScheme;
  const currentInWatchlist = useMemo(
    () => watchlistItems.some((item) => item.symbol === selectedSymbol),
    [watchlistItems, selectedSymbol],
  );

  const secBySym = useMemo(() => {
    const map = new Map<string, Security>();
    for (const sec of securities) {
      map.set(sec.symbol, sec);
    }
    return map;
  }, [securities]);

  const filteredItems = useMemo(
    () =>
      sortWatchlistItems(
        filterWatchlistItems(
          activeGroup === 'all'
            ? watchlistItems
            : watchlistItems.filter((it) => (it.group_name || 'observation') === activeGroup),
          securities,
          query,
        ),
        sortMode,
      ),
    [watchlistItems, securities, query, sortMode, activeGroup],
  );

  const shortcutSymbols = useMemo(
    () => sortWatchlistItems(watchlistItems, sortMode).map((it) => it.symbol),
    [watchlistItems, sortMode],
  );

  const cycleBadge = useWatchlistShortcuts({
    symbols: shortcutSymbols,
    selectedSymbol,
    onSelectSymbol,
  });

  const cycleSortMode = () => {
    setSortMode((prev) =>
      prev === 'default' ? 'pct_desc' : prev === 'pct_desc' ? 'pct_asc' : 'default',
    );
  };

  const togglePinned = () => {
    setPinned((prev) => {
      const next = !prev;
      writeWatchlistPinned(next);
      return next;
    });
  };

  const updatePopoverPosition = useCallback(() => {
    const btn = triggerRef.current;
    if (!btn || typeof window === 'undefined') return;
    const rect = btn.getBoundingClientRect();
    const popWidth = Math.min(416, Math.round(window.innerWidth * 0.92));
    const maxHeight = Math.min(Math.round(window.innerHeight * 0.68), 520);
    const clampedLeft = clamp(
      rect.right - popWidth,
      12,
      Math.max(12, window.innerWidth - popWidth - 12),
    );
    const clampedTop = clamp(
      rect.bottom + 8,
      12,
      Math.max(12, window.innerHeight - maxHeight - 12),
    );
    setPopPos({ top: clampedTop, left: clampedLeft, width: popWidth });
  }, []);

  useEffect(() => {
    if (!open) return;
    updatePopoverPosition();
    const focusTimer = window.requestAnimationFrame(() => {
      if (listRef.current && scrollTopRef.current > 0) {
        listRef.current.scrollTop = scrollTopRef.current;
      }
      filterInputRef.current?.focus();
    });
    const onResize = () => updatePopoverPosition();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
        window.requestAnimationFrame(() => triggerRef.current?.focus());
        return;
      }
      if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
        const syms = filteredItems.map((it) => it.symbol);
        const cycled = cycleWatchlistSymbol(
          syms,
          selectedSymbol,
          event.key === 'ArrowDown' ? 1 : -1,
        );
        if (cycled) {
          event.preventDefault();
          onSelectSymbol(cycled.nextSymbol);
        }
        return;
      }
      if (event.key === 'Enter' && document.activeElement === filterInputRef.current) {
        if (filteredItems.some((it) => it.symbol === selectedSymbol)) {
          event.preventDefault();
          setOpen(false);
        } else if (filteredItems[0]) {
          event.preventDefault();
          onSelectSymbol(filteredItems[0].symbol);
          setOpen(false);
        }
      }
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) {
        return;
      }
      setOpen(false);
    };
    window.addEventListener('resize', onResize);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('pointerdown', onPointerDown, true);
    return () => {
      window.cancelAnimationFrame(focusTimer);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('pointerdown', onPointerDown, true);
    };
  }, [open, updatePopoverPosition, filteredItems, selectedSymbol, onSelectSymbol]);

  const canReorder = Boolean(onReorderWatchlist) && sortMode === 'default' && !query.trim() && activeGroup === 'all';
  const moveItemByDelta = useCallback(
    (symbol: string, delta: -1 | 1) => {
      if (!canReorder || !onReorderWatchlist) return;
      const ordered = [...filteredItems];
      const fromIdx = ordered.findIndex((x) => x.symbol === symbol);
      const toIdx = fromIdx + delta;
      if (fromIdx < 0 || toIdx < 0 || toIdx >= ordered.length) return;
      const [moved] = ordered.splice(fromIdx, 1);
      ordered.splice(toIdx, 0, moved);
      onReorderWatchlist(
        ordered.map((x, idx) => ({
          symbol: x.symbol,
          sort_order: idx,
          group_name: x.group_name || 'observation',
        })),
      );
    },
    [canReorder, filteredItems, onReorderWatchlist],
  );

  const handleToggleTrigger = () => {
    const nextOpen = !open;
    setOpen(nextOpen);
    if (nextOpen) {
      onOpenPopover?.();
    }
  };

  const priceToneClass = (pct: number | null | undefined): string => tone(pct);

  return (
    <>
      <button
        ref={triggerRef}
        type="button"
        className="moss-watchlist-trigger"
        data-testid="topbar-watchlist-btn"
        data-no-drag="true"
        data-open={open}
        data-active={currentInWatchlist}
        aria-expanded={open}
        aria-haspopup="dialog"
        title={t('wl.triggerTitle')}
        onClick={handleToggleTrigger}
      >
        <Star
          size={13}
          className="shrink-0"
          style={
            currentInWatchlist
              ? { color: 'var(--accent)', fill: 'var(--accent)' }
              : { color: 'var(--ink-soft)' }
          }
        />
        <span>{t('wl.triggerLabel')}</span>
        <span className="moss-watchlist-trigger__badge num">{watchlistItems.length}</span>
        {cycleBadge && (
          <span
            className="chip chip--quiet num ml-0.5 px-1.5 py-0 text-[length:var(--text-xs)]"
            data-testid="watchlist-cycle-badge"
          >
            {cycleBadge.index}/{cycleBadge.total}
          </span>
        )}
      </button>

      {open &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            ref={popoverRef}
            className="moss-watchlist-pop"
            data-testid="topbar-watchlist-popover"
            data-no-drag="true"
            role="dialog"
            aria-label={t('wl.popoverTitle', { count: watchlistItems.length })}
            style={{ top: popPos.top, left: popPos.left, width: popPos.width }}
          >
            <div className="moss-watchlist-pop__head">
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-1.5">
                  <Star
                    size={14}
                    className="shrink-0"
                    style={{ color: 'var(--accent)', fill: 'var(--accent)' }}
                  />
                  <span className="truncate text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                    {t('wl.popoverTitle', { count: watchlistItems.length })}
                  </span>
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                  <button
                    type="button"
                    className="moss-pill shrink-0"
                    data-testid="watchlist-sort-btn"
                    onClick={cycleSortMode}
                    title={t('wl.sortTitle')}
                  >
                    <ArrowUpDown size={11} />
                    <span>
                      {sortMode === 'pct_desc'
                        ? t('wl.sortDesc')
                        : sortMode === 'pct_asc'
                          ? t('wl.sortAsc')
                          : t('wl.sortDefault')}
                    </span>
                  </button>
                  <button
                    type="button"
                    className="moss-pill shrink-0"
                    data-testid="watchlist-pin-btn"
                    data-active={pinned}
                    aria-pressed={pinned}
                    onClick={togglePinned}
                    title={pinned ? t('wl.unpinRail') : t('wl.pinRail')}
                  >
                    {pinned ? <PinOff size={11} /> : <Pin size={11} />}
                    <span>{pinned ? t('wl.unpinRail') : t('wl.pinRail')}</span>
                  </button>
                  <button
                    type="button"
                    className="moss-pill shrink-0"
                    data-testid="watchlist-batch-update-btn"
                    disabled={watchlistItems.length === 0}
                    title={t('wl.batchTitle')}
                    onClick={() => {
                      setOpen(false);
                      onUpdateWatchlistBatch();
                    }}
                  >
                    <Download size={12} />
                    <span>{t('wl.batchUpdateAll')}</span>
                  </button>
                </div>
              </div>

              <div className="flex items-center gap-1.5 rounded-md border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5">
                <Search size={13} className="shrink-0 text-[var(--ink-faint)]" />
                <input
                  ref={filterInputRef}
                  type="text"
                  className="min-w-0 flex-1 bg-transparent text-[length:var(--text-xs)] text-[var(--ink)] outline-none placeholder:text-[var(--ink-faint)]"
                  data-testid="watchlist-filter-input"
                  value={query}
                  spellCheck={false}
                  autoComplete="off"
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={t('wl.searchPlaceholder')}
                  aria-label={t('wl.searchPlaceholder')}
                />
              </div>

              <div className="mt-1.5 flex flex-wrap gap-1" role="group" data-testid="watchlist-group-pills">
                {[
                  { id: 'all', label: t('wl.groupAll') },
                  { id: 'observation', label: t('wl.groupObservation') },
                  { id: 'core', label: t('wl.groupCore') },
                  { id: 'sector', label: t('wl.groupSector') },
                ].map((grp) => (
                  <button
                    key={grp.id}
                    type="button"
                    className="moss-pill px-2 py-0.5 text-[0.75rem]"
                    data-active={activeGroup === grp.id}
                    onClick={() => setActiveGroup(grp.id)}
                  >
                    {grp.label}
                  </button>
                ))}
                {(query.trim() || activeGroup !== 'all') && (
                  <button
                    type="button"
                    className="moss-pill px-2 py-0.5 text-[0.75rem]"
                    data-testid="watchlist-clear-filter-btn"
                    onClick={() => {
                      setQuery('');
                      setActiveGroup('all');
                    }}
                  >
                    {t('wl.clearFilterBtn')}
                  </button>
                )}
              </div>
              {onReorderWatchlist && !canReorder && watchlistItems.length > 1 && (
                <div
                  className="mt-1 text-[length:var(--text-xs)] text-[var(--ink-faint)]"
                  data-testid="watchlist-reorder-hint"
                >
                  {t('wl.reorderDisabledHint')}
                </div>
              )}
            </div>

            <div
              ref={listRef}
              className="moss-watchlist-pop__list"
              onScroll={(e) => {
                scrollTopRef.current = e.currentTarget.scrollTop;
              }}
            >
              {watchlistItems.length === 0 ? (
                <div className="moss-wl-empty" data-testid="watchlist-empty-state">
                  <div className="moss-wl-empty__icon" aria-hidden="true">
                    <Star size={16} />
                  </div>
                  <div className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                    {t('wl.emptyTitle')}
                  </div>
                  <div className="max-w-[18rem] text-center text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-muted)]">
                    {t('wl.emptyHint')}
                  </div>
                </div>
              ) : filteredItems.length === 0 ? (
                <div
                  className="px-3 py-6 text-center text-[length:var(--text-xs)] text-[var(--ink-faint)]"
                  data-testid="watchlist-no-match"
                >
                  {t('wl.noMatch')}
                </div>
              ) : (
                filteredItems.map((item, itemIdx) => {
                  const sec = secBySym.get(item.symbol);
                  const isSelected = item.symbol === selectedSymbol;
                  const regionTag = inferWatchlistRegionTag(
                    item.symbol,
                    item.market || sec?.market,
                    item.region,
                  );
                  const ccyTag = inferWatchlistCurrencyTag(
                    regionTag,
                    item.currency || sec?.currency,
                  );
                  const displayName =
                    formatSecurityDisplayName(
                      item.symbol,
                      item.name || sec?.name || '',
                      sec?.en_name,
                    ) || item.symbol;
                  const hasQuote = Boolean(item.has_data && item.last_price != null);

                  return (
                    <div
                      key={item.symbol}
                      className="moss-wl-item"
                      data-testid={`watchlist-item-${item.symbol}`}
                      data-active={isSelected}
                      draggable={canReorder}
                      onDragStart={() => {
                        if (query.trim() || activeGroup !== 'all') return;
                        setDragSymbol(item.symbol);
                      }}
                      onDragOver={(e) => {
                        if (dragSymbol && dragSymbol !== item.symbol) e.preventDefault();
                      }}
                      onDrop={() => {
                        if (!dragSymbol || dragSymbol === item.symbol || !onReorderWatchlist || query.trim() || activeGroup !== 'all') return;
                        const ordered = [...filteredItems];
                        const fromIdx = ordered.findIndex((x) => x.symbol === dragSymbol);
                        const toIdx = ordered.findIndex((x) => x.symbol === item.symbol);
                        if (fromIdx >= 0 && toIdx >= 0) {
                          const [moved] = ordered.splice(fromIdx, 1);
                          ordered.splice(toIdx, 0, moved);
                          onReorderWatchlist(
                            ordered.map((x, idx) => ({
                              symbol: x.symbol,
                              sort_order: idx,
                              group_name: x.group_name || 'observation',
                            })),
                          );
                        }
                        setDragSymbol(null);
                      }}
                      onDragEnd={() => setDragSymbol(null)}
                    >
                      <button
                        type="button"
                        className="moss-wl-item__main"
                        onClick={() => {
                          onSelectSymbol(item.symbol);
                          setOpen(false);
                        }}
                      >
                        <span
                          aria-hidden="true"
                          className="h-7 w-[3px] shrink-0 rounded-full"
                          style={{
                            background:
                              hasQuote && item.pct_change != null
                                ? tone(item.pct_change) === 'up'
                                  ? 'var(--up)'
                                  : tone(item.pct_change) === 'down'
                                    ? 'var(--down)'
                                    : 'var(--line-strong)'
                                : isSelected
                                  ? 'var(--accent-text)'
                                  : 'var(--line-strong)',
                          }}
                        />

                        <div className="min-w-0 flex-1 text-left">
                          <div className="flex items-center gap-1.5">
                            <span className="truncate text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                              {displayName}
                            </span>
                            {isSelected && (
                              <span className="moss-wl-item__badge inline-flex items-center gap-1">
                                <Star size={10} style={{ color: 'var(--accent-text)', fill: 'var(--accent-text)' }} />
                                {t('wl.currentBadge')}
                              </span>
                            )}
                          </div>
                          <div className="num truncate text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                            {item.symbol} · {regionTag} · {ccyTag}
                            {item.note ? ` · ${item.note}` : ''}
                          </div>
                        </div>

                        <div className="moss-wl-item__quote num">
                          {hasQuote ? (
                            <>
                              <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                                {fmtPrice(item.last_price)}
                              </span>
                              <span
                                className={`text-[length:var(--text-xs)] font-semibold ${priceToneClass(item.pct_change)}`}
                              >
                                {item.pct_change != null
                                  ? `${tone(item.pct_change) === 'up' ? '▲ ' : tone(item.pct_change) === 'down' ? '▼ ' : ''}${fmtPct(item.pct_change)}`
                                  : '--'}
                              </span>
                            </>
                          ) : (
                            <span className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">--</span>
                          )}
                        </div>
                      </button>

                      {onUpdateWatchlistMeta && editingNoteSym === item.symbol && (
                        <div
                          className="mt-1 flex items-center gap-1 px-2 pb-1"
                          onClick={(e) => e.stopPropagation()}
                        >
                          <input
                            type="text"
                            className="input h-6 text-[0.75rem] px-1.5 flex-1"
                            placeholder={t('wl.notePlaceholder')}
                            value={noteDraft}
                            onChange={(e) => setNoteDraft(e.target.value)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter') {
                                onUpdateWatchlistMeta(item.symbol, { note: noteDraft.trim() });
                                setEditingNoteSym(null);
                              } else if (e.key === 'Escape') {
                                setEditingNoteSym(null);
                              }
                            }}
                          />
                          <select
                            className="select h-6 text-[0.75rem] px-1"
                            value={item.group_name || 'observation'}
                            onChange={(e) =>
                              onUpdateWatchlistMeta(item.symbol, { group_name: e.target.value })
                            }
                          >
                            <option value="observation">{t('wl.groupObservation')}</option>
                            <option value="core">{t('wl.groupCore')}</option>
                            <option value="sector">{t('wl.groupSector')}</option>
                          </select>
                        </div>
                      )}
                      {onUpdateWatchlistMeta && editingNoteSym !== item.symbol && (
                        <button
                          type="button"
                          className="text-[0.75rem] text-[var(--ink-faint)] hover:text-[var(--ink)] underline-offset-2 hover:underline px-2 pb-1 text-left"
                          onClick={(e) => {
                            e.stopPropagation();
                            setEditingNoteSym(item.symbol);
                            setNoteDraft(item.note || '');
                          }}
                        >
                          {item.note || t('wl.notePlaceholder')}
                        </button>
                      )}

                      {canReorder && filteredItems.length > 1 && (
                        <span className="inline-flex shrink-0 items-center gap-0.5">
                          <button
                            type="button"
                            className="icon-btn h-7 w-7"
                            data-testid={`watchlist-move-up-${item.symbol}`}
                            disabled={watchlistBusy || itemIdx === 0}
                            aria-label={t('wl.moveUpAria', { symbol: item.symbol })}
                            onClick={(e) => {
                              e.stopPropagation();
                              moveItemByDelta(item.symbol, -1);
                            }}
                          >
                            <ArrowUp size={11} />
                          </button>
                          <button
                            type="button"
                            className="icon-btn h-7 w-7"
                            data-testid={`watchlist-move-down-${item.symbol}`}
                            disabled={watchlistBusy || itemIdx === filteredItems.length - 1}
                            aria-label={t('wl.moveDownAria', { symbol: item.symbol })}
                            onClick={(e) => {
                              e.stopPropagation();
                              moveItemByDelta(item.symbol, 1);
                            }}
                          >
                            <ArrowDown size={11} />
                          </button>
                        </span>
                      )}

                      <button
                        type="button"
                        className="moss-wl-item__del"
                        data-testid={`watchlist-remove-${item.symbol}`}
                        disabled={watchlistBusy}
                        onClick={(event) => {
                          event.stopPropagation();
                          onRemoveWatchlistItem(item.symbol);
                        }}
                        title={t('wl.removeAria', { symbol: item.symbol })}
                        aria-label={t('wl.removeAria', { symbol: item.symbol })}
                      >
                        <X size={12} />
                      </button>
                    </div>
                  );
                })
              )}
            </div>
          </div>,
          document.body,
        )}

      {pinned &&
        typeof document !== 'undefined' &&
        document.body &&
        createPortal(
          <aside
            className="watchlist-pinned-rail"
            data-testid="watchlist-pinned-rail"
            data-no-drag="true"
            aria-label={t('wl.pinnedRailAria')}
          >
            <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] px-3 py-2">
              <div className="flex min-w-0 items-center gap-1.5">
                <Star size={12} style={{ color: 'var(--accent-text)', fill: 'var(--accent-text)' }} />
                <span className="truncate text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                  {t('wl.popoverTitle', { count: watchlistItems.length })}
                </span>
              </div>
              <button
                type="button"
                className="icon-btn"
                onClick={togglePinned}
                title={t('wl.unpinRail')}
                aria-label={t('wl.unpinRail')}
                data-testid="watchlist-unpin-rail-btn"
              >
                <X size={12} />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto divide-y divide-[var(--hairline)] p-1">
              {filteredItems.map((item) => {
                const isSelected = item.symbol === selectedSymbol;
                const hasQuote = Boolean(item.has_data && item.last_price != null);
                const sec = secBySym.get(item.symbol);
                const displayName =
                  formatSecurityDisplayName(item.symbol, item.name || sec?.name || '', sec?.en_name) ||
                  item.symbol;
                return (
                  <button
                    key={`rail-${item.symbol}`}
                    type="button"
                    className={`flex w-full items-center justify-between gap-2 rounded px-2 py-1.5 text-left transition-colors ${
                      isSelected ? 'bg-[var(--accent-soft)]' : 'hover:bg-[var(--surface-sunk)]'
                    }`}
                    onClick={() => onSelectSymbol(item.symbol)}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                        {displayName}
                      </div>
                      <div className="num truncate text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                        {item.symbol}
                      </div>
                    </div>
                    <div className="num text-right">
                      {hasQuote ? (
                        <div className={`text-[length:var(--text-xs)] font-semibold ${priceToneClass(item.pct_change)}`}>
                          {item.pct_change != null ? fmtPct(item.pct_change) : fmtPrice(item.last_price)}
                        </div>
                      ) : (
                        <div className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">--</div>
                      )}
                    </div>
                  </button>
                );
              })}
            </div>
          </aside>,
          document.body,
        )}
    </>
  );
};
