import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Search,
  RefreshCw,
  ArrowUpRight,
  Star,
  Plus,
} from 'lucide-react';
import type {
  AcquisitionTaskEventSnapshot,
  ColorScheme,
  IndexQuote,
  OnlineSecurityCandidate,
  Security,
} from '../types';
import { registerOnlineSecurity, resolveOnlineSecurities } from '../api';
import { useI18n } from '../i18n/I18nContext';
import type { Locale } from '../i18n/types';
import { formatSecurityDisplayName, fmtPct, fmtPrice, tone } from '../lib/format';

interface TopBarProps {
  indices: IndexQuote[];
  securities: Security[];
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  colorScheme: ColorScheme;
  onColorSchemeChange: (cs: ColorScheme) => void;
  isRefreshing: boolean;
  onRefresh: () => void;
  activeTask?: AcquisitionTaskEventSnapshot | null;
  onOpenMonitor: () => void;
  onOpenUpdate: () => void;
  watchlistSymbols?: string[];
  onSecurityRegistered?: (sec: Security) => void;
  isDesktop?: boolean;
  isWindowBlurred?: boolean;
  isWindowMaximized?: boolean;
  onCloseWindow?: () => void;
  onMinimizeWindow?: () => void;
  onToggleMaximize?: () => void;
}

const isMac =
  typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent);

const LANG_OPTIONS: Array<{ id: Locale; label: string; title: string }> = [
  { id: 'zh-CN', label: '简', title: '简体中文' },
  { id: 'zh-TW', label: '繁', title: '繁體中文' },
  { id: 'en-US', label: 'EN', title: 'English' },
];

function normalizeDirectSymbol(raw: string): string | null {
  const cleaned = raw.trim().toUpperCase();
  if (!cleaned || /\s/.test(cleaned) || cleaned.length > 32) {
    return null;
  }
  if (/^[A-Z0-9._-]{1,24}\.(SH|SZ|BJ|HK|US|TW|TWO|T|KS|KQ|INDEX)$/.test(cleaned)) {
    return cleaned;
  }
  if (/^(6\d{5}|90\d{4})$/.test(cleaned)) {
    return `${cleaned}.SH`;
  }
  if (/^(0|2|3)\d{5}$/.test(cleaned)) {
    return `${cleaned}.SZ`;
  }
  if (/^(4|8|92)\d{4,5}$/.test(cleaned)) {
    return `${cleaned}.BJ`;
  }
  if (/^\d{5}$/.test(cleaned)) {
    return `${cleaned}.HK`;
  }
  return null;
}

export const TopBar: React.FC<TopBarProps> = ({
  indices,
  securities,
  selectedSymbol,
  onSelectSymbol,
  colorScheme,
  onColorSchemeChange,
  isRefreshing,
  onRefresh,
  activeTask,
  onOpenMonitor,
  onOpenUpdate,
  watchlistSymbols = [],
  onSecurityRegistered,
  isDesktop = false,
  isWindowBlurred = false,
  isWindowMaximized = false,
  onCloseWindow,
  onMinimizeWindow,
  onToggleMaximize,
}) => {
  const { locale, setLocale, t } = useI18n();
  const [term, setTerm] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [onlineLoading, setOnlineLoading] = useState(false);
  const [onlineResults, setOnlineResults] = useState<OnlineSecurityCandidate[] | null>(null);
  const [onlineBusySymbol, setOnlineBusySymbol] = useState<string | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const watchlistSet = useMemo(() => new Set(watchlistSymbols), [watchlistSymbols]);
  const directSymbol = useMemo(() => normalizeDirectSymbol(term), [term]);

  const results = useMemo(() => {
    const keyword = term.trim().toLowerCase();
    return keyword
      ? securities.filter(
          (s) =>
            s.symbol.toLowerCase().includes(keyword) ||
            s.name.toLowerCase().includes(keyword) ||
            (s.en_name ?? '').toLowerCase().includes(keyword) ||
            (s.pinyin_initials ?? '').toLowerCase().includes(keyword),
        )
      : securities;
  }, [securities, term]);

  useEffect(() => {
    setActive(0);
    setOnlineResults(null);
  }, [term, open]);

  const handleTriggerOnlineSearch = useCallback(async () => {
    const q = term.trim();
    if (!q || onlineLoading) return;
    setOnlineLoading(true);
    try {
      const res = await resolveOnlineSecurities(q, 10);
      setOnlineResults(res.items ?? []);
    } catch {
      setOnlineResults([]);
    } finally {
      setOnlineLoading(false);
    }
  }, [term, onlineLoading]);

  const handlePickOnlineCandidate = useCallback(
    async (cand: OnlineSecurityCandidate) => {
      if (onlineBusySymbol) return;
      if (cand.in_local_catalog) {
        onSelectSymbol(cand.symbol);
        setTerm('');
        setOpen(false);
        inputRef.current?.blur();
        return;
      }
      setOnlineBusySymbol(cand.symbol);
      try {
        const reg = await registerOnlineSecurity({
          symbol: cand.symbol,
          name: cand.name,
          en_name: cand.en_name,
          region: cand.region,
          exchange: cand.exchange,
          currency: cand.currency,
          asset_type: cand.asset_type,
        });
        if (reg?.security) {
          onSecurityRegistered?.(reg.security);
          onSelectSymbol(reg.security.symbol);
        } else {
          onSelectSymbol(cand.symbol);
        }
        setTerm('');
        setOpen(false);
        inputRef.current?.blur();
      } catch {
        /* ignore transient registration errors */
      } finally {
        setOnlineBusySymbol(null);
      }
    },
    [onlineBusySymbol, onSecurityRegistered, onSelectSymbol],
  );

  useEffect(() => {
    if (!open || !listRef.current) return;
    const activeEl = listRef.current.querySelector<HTMLElement>('[data-active="true"]');
    activeEl?.scrollIntoView({ block: 'nearest' });
  }, [active, open]);

  useEffect(() => {
    const onPointerDown = (event: PointerEvent) => {
      if (!wrapRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing = target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName);
      if ((event.key === 'k' || event.key === 'K') && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        inputRef.current?.focus();
        setOpen(true);
      } else if (event.key === '/' && !typing) {
        event.preventDefault();
        inputRef.current?.focus();
        setOpen(true);
      }
    };
    window.addEventListener('pointerdown', onPointerDown, true);
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('pointerdown', onPointerDown, true);
      window.removeEventListener('keydown', onKey);
    };
  }, []);

  const choose = useCallback(
    (symbol: string) => {
      onSelectSymbol(symbol);
      setTerm('');
      setOpen(false);
      inputRef.current?.blur();
    },
    [onSelectSymbol],
  );

  const onInputKey = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setOpen(true);
      setActive((i) => Math.min(i + 1, Math.max(0, results.length - 1)));
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setActive((i) => Math.max(i - 1, 0));
    } else if (event.key === 'Enter') {
      const hit = results[active];
      if (hit) {
        choose(hit.symbol);
      } else if (directSymbol) {
        choose(directSymbol);
      } else if (term.trim().length >= 2) {
        void handleTriggerOnlineSearch();
      }
    } else if (event.key === 'Escape') {
      setOpen(false);
      inputRef.current?.blur();
    }
  };

  const upIsRed = colorScheme === 'CN';
  const idxToneClass = (pct: number | null | undefined) => {
    const tVal = tone(pct);
    if (tVal === 'flat') return 'flat';
    return (tVal === 'up') === upIsRed ? 'up' : 'down';
  };

  return (
    <header className="moss-topbar">
      <div className="moss-topbar__left">
        {isDesktop && (
          <div
            className="traffic-lights"
            data-blurred={isWindowBlurred}
            role="group"
            aria-label={t('top.winControls')}
          >
            <button
              type="button"
              className="traffic-dot traffic-dot--close"
              onClick={onCloseWindow}
              title={t('top.winCloseTitle')}
              aria-label={t('top.winCloseAria')}
            >
              <svg viewBox="0 0 10 10" width="10" height="10" className="traffic-dot__glyph" aria-hidden="true">
                <path
                  d="M2.4 2.4 L7.6 7.6 M7.6 2.4 L2.4 7.6"
                  stroke="currentColor"
                  strokeWidth="1.4"
                  strokeLinecap="round"
                />
              </svg>
            </button>
            <button
              type="button"
              className="traffic-dot traffic-dot--min"
              onClick={onMinimizeWindow}
              title={t('top.winMinTitle')}
              aria-label={t('top.winMinAria')}
            >
              <svg viewBox="0 0 10 10" width="10" height="10" className="traffic-dot__glyph" aria-hidden="true">
                <path
                  d="M2.2 5 H7.8"
                  stroke="currentColor"
                  strokeWidth="1.45"
                  strokeLinecap="round"
                />
              </svg>
            </button>
            <button
              type="button"
              className="traffic-dot traffic-dot--max"
              onClick={onToggleMaximize}
              title={isWindowMaximized ? t('top.winRestoreTitle') : t('top.winMaxTitle')}
              aria-label={isWindowMaximized ? t('top.winRestoreAria') : t('top.winMaxAria')}
            >
              <svg viewBox="0 0 10 10" width="10" height="10" className="traffic-dot__glyph" aria-hidden="true">
                <rect
                  x="2.4"
                  y="2.4"
                  width="5.2"
                  height="5.2"
                  rx="0.6"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.35"
                />
              </svg>
            </button>
          </div>
        )}

        <div className="lang-seg" role="group" aria-label={t('top.langGroup')} data-testid="lang-switcher">
          {LANG_OPTIONS.map((item) => (
            <button
              type="button"
              key={item.id}
              className="lang-seg__btn"
              data-active={locale === item.id}
              data-lang={item.id}
              onClick={() => setLocale(item.id)}
              title={item.title}
              aria-pressed={locale === item.id}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>

      {isDesktop && (
        <div
          className="moss-topbar__drag pywebview-drag-region"
          onDoubleClick={onToggleMaximize}
          title={t('top.dragHint')}
          aria-hidden="true"
        />
      )}

      <div className="moss-topbar__center">
        <div
          className="moss-index-grid"
          aria-label={t('top.indicesAria')}
          data-testid="topbar-index-grid"
        >
          {indices.slice(0, 6).map((item) => (
            <button
              type="button"
              key={item.symbol}
              className="moss-index-cell"
              data-testid="topbar-index-cell"
              data-symbol={item.symbol}
              data-active={selectedSymbol === item.symbol}
              onClick={() => onSelectSymbol(item.symbol)}
              title={`${item.label} (${item.symbol})${item.lastTradeDate ? ` · ${item.lastTradeDate}` : ''}`}
            >
              <div className="moss-index-cell__top">
                <span className="moss-index-cell__name">{item.label}</span>
                <span className="moss-index-cell__code">{item.symbol}</span>
              </div>
              <div className="moss-index-cell__bot">
                <span className="text-[var(--ink-soft)]">
                  {item.price === null ? '—' : fmtPrice(item.price)}
                </span>
                <span className={item.price === null ? 'flat' : idxToneClass(item.pct)}>
                  {item.price === null ? '—' : fmtPct(item.pct)}
                </span>
              </div>
            </button>
          ))}
        </div>
      </div>

      {isDesktop && (
        <div
          className="moss-topbar__drag pywebview-drag-region"
          onDoubleClick={onToggleMaximize}
          title={t('top.dragHint')}
          aria-hidden="true"
        />
      )}

      <div className="moss-topbar__right">
        <button
          type="button"
          className="moss-top-pill shrink-0"
          data-testid="topbar-color-toggle"
          onClick={() => onColorSchemeChange(colorScheme === 'CN' ? 'INTL' : 'CN')}
          title={t('top.colorSchemeTitle')}
        >
          <span
            className="inline-block h-2 w-2 rounded-full"
            style={{ background: colorScheme === 'CN' ? 'var(--up)' : 'var(--down)' }}
          />
          <span>{colorScheme === 'CN' ? t('top.colorUpRed') : t('top.colorUpGreen')}</span>
        </button>

        <div className="search" ref={wrapRef}>
          <div className="search__box">
            <Search size={13} strokeWidth={1.8} className="shrink-0 text-[var(--ink-faint)]" />
            <input
              ref={inputRef}
              className="search__input"
              placeholder={t('top.searchPlaceholder')}
              value={term}
              spellCheck={false}
              autoComplete="off"
              aria-label={t('top.searchAria')}
              onChange={(event) => {
                setTerm(event.target.value);
                setOpen(true);
              }}
              onFocus={() => setOpen(true)}
              onKeyDown={onInputKey}
            />
            <span className="search__kbd" title={t('top.searchShortcutTitle')}>
              {isMac ? '⌘K' : '/'}
            </span>
          </div>

          {open && (
            <div className="search__pop" role="listbox" aria-label={t('top.searchResultsAria')}>
              <div className="search__meta">
                <span className="eyebrow">
                  {term.trim() ? t('top.searchMetaSearch') : t('top.searchMetaAll')}
                </span>
                <span className="eyebrow">
                  {t('top.searchMetaCount', { matched: results.length, total: securities.length })}
                </span>
              </div>
              <div className="search__list" ref={listRef}>
                {directSymbol &&
                  !results.some((item) => item.symbol === directSymbol) && (
                    <button
                      type="button"
                      role="option"
                      aria-selected={directSymbol === selectedSymbol}
                      className="search__item"
                      data-active={results.length === 0}
                      data-selected={directSymbol === selectedSymbol}
                      onClick={() => choose(directSymbol)}
                    >
                      <span className="flex min-w-0 items-baseline gap-2">
                        <span className="search__item-symbol">{directSymbol}</span>
                        <span className="search__item-name truncate">
                          {t('top.searchDirectTitle')}
                        </span>
                      </span>
                      <span className="search__item-market">{t('top.searchDirectBadge')}</span>
                    </button>
                  )}
                {results.length === 0 && !directSymbol ? (
                  <div className="px-2 py-3 text-center text-[0.7rem] text-[var(--ink-faint)]">
                    {securities.length === 0
                      ? t('top.searchEmptyCatalog')
                      : t('top.searchNoMatch')}
                  </div>
                ) : (
                  results.map((item, index) => (
                    <button
                      type="button"
                      key={item.symbol}
                      role="option"
                      aria-selected={item.symbol === selectedSymbol}
                      className="search__item"
                      data-active={index === active}
                      data-selected={item.symbol === selectedSymbol}
                      onMouseEnter={() => setActive(index)}
                      onClick={() => choose(item.symbol)}
                    >
                      <span className="flex min-w-0 items-baseline gap-2">
                        <span className="search__item-symbol">{item.symbol}</span>
                        {(() => {
                          const label = formatSecurityDisplayName(
                            item.symbol,
                            item.name,
                            item.en_name,
                          );
                          return label ? (
                            <span className="search__item-name truncate">{label}</span>
                          ) : null;
                        })()}
                        {watchlistSet.has(item.symbol) && (
                          <Star
                            size={10}
                            className="shrink-0"
                            style={{ color: 'var(--accent)', fill: 'var(--accent)' }}
                          />
                        )}
                      </span>
                      <span className="flex shrink-0 items-center gap-1.5">
                        <span className="eyebrow">{item.market}</span>
                        {index === active && (
                          <ArrowUpRight size={11} className="text-[var(--accent)]" />
                        )}
                      </span>
                    </button>
                  ))
                )}
                {term.trim().length >= 2 &&
                  !results.some(
                    (item) => item.symbol.toUpperCase() === term.trim().toUpperCase(),
                  ) && (
                    <>
                      <button
                        type="button"
                        className="search__online-btn"
                        data-testid="topbar-online-search-btn"
                        disabled={onlineLoading}
                        onClick={() => void handleTriggerOnlineSearch()}
                      >
                        <span>
                          {onlineLoading
                            ? t('top.searchOnlineLoading')
                            : t('top.searchOnlineTrigger', { query: term.trim() })}
                        </span>
                        <ArrowUpRight size={11} />
                      </button>
                      {onlineResults !== null && onlineResults.length === 0 && (
                        <div className="px-2.5 py-2 text-[0.65rem] text-[var(--ink-faint)]">
                          {t('top.searchOnlineEmpty')}
                        </div>
                      )}
                      {onlineResults &&
                        onlineResults.map((cand) => (
                          <button
                            type="button"
                            key={`online-${cand.symbol}`}
                            className="search__item"
                            disabled={onlineBusySymbol === cand.symbol}
                            onClick={() => void handlePickOnlineCandidate(cand)}
                          >
                            <span className="flex min-w-0 items-baseline gap-2">
                              <span className="search__item-symbol">{cand.symbol}</span>
                              <span className="search__item-name truncate">{cand.name}</span>
                            </span>
                            <span className="flex shrink-0 items-center gap-1.5 text-[0.62rem]">
                              <span className="eyebrow">
                                {cand.region}/{cand.currency}
                              </span>
                              <span style={{ color: 'var(--accent)' }}>
                                {cand.in_local_catalog
                                  ? t('top.searchOnlineInCatalog')
                                  : t('top.searchOnlineAdd')}
                              </span>
                            </span>
                          </button>
                        ))}
                    </>
                  )}
              </div>
            </div>
          )}
        </div>

        {activeTask && (activeTask.status === 'PENDING' || activeTask.status === 'RUNNING') && (
          <button
            type="button"
            className="mini-progress"
            onClick={onOpenMonitor}
            title={t('top.miniProgressTitle')}
            aria-label={t('top.miniProgressAria')}
          >
            <span className="led led--live" />
            <span className="num text-[0.64rem] font-semibold">
              {activeTask.progress_percent.toFixed(0)}%
            </span>
            <span className="mini-progress__track">
              <span
                className="mini-progress__fill"
                style={{
                  width: `${Math.max(4, Math.min(100, activeTask.progress_percent))}%`,
                }}
              />
            </span>
          </button>
        )}

        <button
          type="button"
          className="btn btn--icon h-[1.95rem] w-[1.95rem] rounded-full"
          onClick={onRefresh}
          disabled={isRefreshing}
          title={t('top.refreshTitle')}
          aria-label={t('top.refreshAria')}
        >
          <RefreshCw size={13} className={isRefreshing ? 'spin' : undefined} />
        </button>

        <button
          type="button"
          className="btn btn--primary h-[1.95rem] shrink-0 px-3"
          data-testid="topbar-update-cta"
          onClick={onOpenUpdate}
        >
          <Plus size={13} strokeWidth={2.4} />
          <span>{t('top.updateCta')}</span>
        </button>
      </div>
    </header>
  );
};
