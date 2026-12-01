import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Search,
  RefreshCw,
  ArrowUpRight,
  Star,
  Plus,
  ChevronRight,
} from 'lucide-react';
import type {
  AcquisitionTaskEventSnapshot,
  AdjustType,
  ColorScheme,
  IndexQuote,
  Security,
  Timeframe,
} from '../types';
import { formatSecurityDisplayName, fmtPct, fmtPrice, tone } from '../lib/format';

interface TopBarProps {
  indices: IndexQuote[];
  securities: Security[];
  selectedSymbol: string;
  selectedSecurity?: Security;
  onSelectSymbol: (symbol: string) => void;
  timeframe: Timeframe;
  onTimeframeChange: (tf: Timeframe) => void;
  adjType: AdjustType;
  onAdjTypeChange: (adj: AdjustType) => void;
  colorScheme: ColorScheme;
  onColorSchemeChange: (cs: ColorScheme) => void;
  isWatchlisted: boolean;
  watchlistBusy?: boolean;
  onToggleWatchlist: (symbol: string) => void;
  isRefreshing: boolean;
  onRefresh: () => void;
  activeTask?: AcquisitionTaskEventSnapshot | null;
  onOpenMonitor: () => void;
  onOpenUpdate: () => void;
  watchlistSymbols?: string[];
  isDesktop?: boolean;
  isWindowBlurred?: boolean;
  isWindowMaximized?: boolean;
  onCloseWindow?: () => void;
  onMinimizeWindow?: () => void;
  onToggleMaximize?: () => void;
}

const isMac =
  typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent);

const TIMEFRAMES: Array<{ id: Timeframe; label: string }> = [
  { id: '1d', label: '日' },
  { id: '1w', label: '周' },
  { id: '1M', label: '月' },
  { id: '1Q', label: '季' },
  { id: '1Y', label: '年' },
];

const ADJUST_CYCLE: Array<{ id: AdjustType; label: string }> = [
  { id: 'qfq', label: '前复权' },
  { id: 'hfq', label: '后复权' },
  { id: 'none', label: '不复权' },
];

function normalizeDirectSymbol(raw: string): string | null {
  const cleaned = raw.trim().toUpperCase();
  if (!cleaned || /\s/.test(cleaned) || cleaned.length > 32) {
    return null;
  }
  if (/^[A-Z0-9_-]{1,24}\.(SH|SZ|BJ|HK|INDEX)$/.test(cleaned)) {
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
  selectedSecurity,
  onSelectSymbol,
  timeframe,
  onTimeframeChange,
  adjType,
  onAdjTypeChange,
  colorScheme,
  onColorSchemeChange,
  isWatchlisted,
  watchlistBusy = false,
  onToggleWatchlist,
  isRefreshing,
  onRefresh,
  activeTask,
  onOpenMonitor,
  onOpenUpdate,
  watchlistSymbols = [],
  isDesktop = false,
  isWindowBlurred = false,
  isWindowMaximized = false,
  onCloseWindow,
  onMinimizeWindow,
  onToggleMaximize,
}) => {
  const [term, setTerm] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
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
            s.name.toLowerCase().includes(keyword),
        )
      : securities;
  }, [securities, term]);

  useEffect(() => {
    setActive(0);
  }, [term, open]);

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
      }
    } else if (event.key === 'Escape') {
      setOpen(false);
      inputRef.current?.blur();
    }
  };

  const currentAdj = ADJUST_CYCLE.find((a) => a.id === adjType) ?? ADJUST_CYCLE[0];
  const cycleAdj = () => {
    const idx = ADJUST_CYCLE.findIndex((a) => a.id === adjType);
    const next = ADJUST_CYCLE[(idx + 1) % ADJUST_CYCLE.length];
    onAdjTypeChange(next.id);
  };

  return (
    <header className="moss-topbar">
      <div className="moss-topbar__left">
        {isDesktop && (
          <div
            className="traffic-lights"
            data-blurred={isWindowBlurred}
            role="group"
            aria-label="桌面窗口控制"
          >
            <button
              type="button"
              className="traffic-dot traffic-dot--close"
              onClick={onCloseWindow}
              title="关闭并退出"
              aria-label="关闭窗口"
            >
              <svg viewBox="0 0 8 8" className="traffic-dot__glyph" aria-hidden="true">
                <path
                  d="M1.6 1.6 L6.4 6.4 M6.4 1.6 L1.6 6.4"
                  stroke="currentColor"
                  strokeWidth="1.35"
                  strokeLinecap="round"
                />
              </svg>
            </button>
            <button
              type="button"
              className="traffic-dot traffic-dot--min"
              onClick={onMinimizeWindow}
              title="最小化"
              aria-label="最小化窗口"
            >
              <svg viewBox="0 0 8 8" className="traffic-dot__glyph" aria-hidden="true">
                <path
                  d="M1.5 4 H6.5"
                  stroke="currentColor"
                  strokeWidth="1.4"
                  strokeLinecap="round"
                />
              </svg>
            </button>
            <button
              type="button"
              className="traffic-dot traffic-dot--max"
              onClick={onToggleMaximize}
              title={isWindowMaximized ? '还原默认比例' : '最大化到工作区'}
              aria-label={isWindowMaximized ? '还原窗口' : '最大化窗口'}
            >
              <svg viewBox="0 0 8 8" className="traffic-dot__glyph" aria-hidden="true">
                <rect
                  x="1.65"
                  y="1.65"
                  width="4.7"
                  height="4.7"
                  rx="0.6"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.25"
                />
              </svg>
            </button>
          </div>
        )}
        <span className="moss-crumb__root">Market Insight</span>
        <ChevronRight size={13} className="text-[var(--ink-faint)] shrink-0" />
        <span className="moss-crumb__active">
          <span className="num">{selectedSymbol}</span>
          {(() => {
            const label = formatSecurityDisplayName(
              selectedSymbol,
              selectedSecurity?.name,
              selectedSecurity?.en_name,
            );
            return label ? (
              <span className="ml-1.5 font-normal text-[var(--ink-soft)]">{label}</span>
            ) : null;
          })()}
        </span>

        <button
          type="button"
          className="star-btn"
          data-starred={isWatchlisted}
          disabled={watchlistBusy || !selectedSymbol}
          onClick={() => onToggleWatchlist(selectedSymbol)}
          title={isWatchlisted ? '移出自选股' : '加入自选股'}
          aria-label={isWatchlisted ? '移出自选股' : '加入自选股'}
          aria-pressed={isWatchlisted}
        >
          <Star
            size={12}
            style={
              isWatchlisted
                ? { color: 'var(--accent)', fill: 'var(--accent)' }
                : undefined
            }
          />
        </button>

        {indices.length > 0 && (
          <div className="moss-index-mini hidden 2xl:flex" aria-label="主要指数">
            {indices.slice(0, 2).map((item) => (
              <span key={item.symbol} className="moss-index-mini__item" title={item.label}>
                <span className="text-[var(--ink-faint)]">{item.label}</span>
                <span className="num text-[var(--ink-soft)]">{fmtPrice(item.price)}</span>
                <span className={'num ' + tone(item.pct)}>
                  {item.price === null ? '—' : fmtPct(item.pct)}
                </span>
              </span>
            ))}
          </div>
        )}
      </div>

      {isDesktop && (
        <div
          className="moss-topbar__drag pywebview-drag-region"
          onDoubleClick={onToggleMaximize}
          title="按住拖动窗口，双击切换最大化/还原"
          aria-hidden="true"
        />
      )}

      <div className="moss-topbar__center">
        <div className="seg seg--pill" role="group" aria-label="K线周期">
          {TIMEFRAMES.map((tf) => (
            <button
              type="button"
              key={tf.id}
              className="seg__item"
              data-active={timeframe === tf.id}
              onClick={() => onTimeframeChange(tf.id)}
            >
              {tf.label}
            </button>
          ))}
        </div>

        <button
          type="button"
          className="moss-top-pill hidden md:inline-flex"
          onClick={cycleAdj}
          title="点击切换复权口径（前复权 / 后复权 / 不复权）"
        >
          {currentAdj.label}
        </button>

        <button
          type="button"
          className="moss-top-pill hidden lg:inline-flex"
          onClick={() => onColorSchemeChange(colorScheme === 'CN' ? 'INTL' : 'CN')}
          title="切换涨跌配色（红涨绿跌 / 绿涨红跌）"
        >
          <span
            className="inline-block h-2 w-2 rounded-full"
            style={{ background: colorScheme === 'CN' ? 'var(--up)' : 'var(--down)' }}
          />
          <span>{colorScheme === 'CN' ? '红涨' : '绿涨'}</span>
        </button>
      </div>

      {isDesktop && (
        <div
          className="moss-topbar__drag pywebview-drag-region"
          onDoubleClick={onToggleMaximize}
          title="按住拖动窗口，双击切换最大化/还原"
          aria-hidden="true"
        />
      )}

      <div className="moss-topbar__right">
        <div className="search" ref={wrapRef}>
          <div className="search__box">
            <Search size={13} strokeWidth={1.8} className="shrink-0 text-[var(--ink-faint)]" />
            <input
              ref={inputRef}
              className="search__input"
              placeholder="搜索代码 / 名称"
              value={term}
              spellCheck={false}
              autoComplete="off"
              aria-label="搜索标的"
              onChange={(event) => {
                setTerm(event.target.value);
                setOpen(true);
              }}
              onFocus={() => setOpen(true)}
              onKeyDown={onInputKey}
            />
            <span className="search__kbd" title="按 Ctrl/⌘ + K 或 / 快速聚焦">
              {isMac ? '⌘K' : '/'}
            </span>
          </div>

          {open && (
            <div className="search__pop" role="listbox" aria-label="标的搜索结果">
              <div className="search__meta">
                <span className="eyebrow">{term.trim() ? 'SEARCH' : 'ALL SECURITIES'}</span>
                <span className="eyebrow">
                  {results.length} / {securities.length} 标的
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
                          按代码直接切换（回车直达）
                        </span>
                      </span>
                      <span className="search__item-market">直达</span>
                    </button>
                  )}
                {results.length === 0 && !directSymbol ? (
                  <div className="px-2 py-3 text-center text-[0.7rem] text-[var(--ink-faint)]">
                    {securities.length === 0
                      ? '本地标的名录为空 · 可直接输入代码（如 600519 或 600519.SH）回车直切，或先执行「更新行情」'
                      : '未找到匹配标的'}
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
              </div>
            </div>
          )}
        </div>

        {activeTask && (activeTask.status === 'PENDING' || activeTask.status === 'RUNNING') && (
          <button
            type="button"
            className="mini-progress"
            onClick={onOpenMonitor}
            title="点击展开任务监控抽屉"
            aria-label="展开运行中任务进度"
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
          title="刷新全部行情、指标与预测"
          aria-label="刷新全部数据"
        >
          <RefreshCw size={13} className={isRefreshing ? 'spin' : undefined} />
        </button>

        <button type="button" className="btn btn--primary h-[1.95rem] px-3.5" onClick={onOpenUpdate}>
          <Plus size={13} strokeWidth={2.4} />
          <span>更新行情</span>
        </button>
      </div>
    </header>
  );
};
