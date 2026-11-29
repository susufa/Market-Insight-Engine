import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Search,
  RefreshCw,
  ArrowUpRight,
  KeyRound,
  Sun,
  Moon,
  SlidersHorizontal,
  Star,
} from 'lucide-react';
import type {
  AcquisitionTaskEventSnapshot,
  HealthState,
  IndexQuote,
  Security,
  ThemeMode,
} from '../types';
import { fmtPct, fmtPrice, tone } from '../lib/format';

interface TopBarProps {
  indices: IndexQuote[];
  securities: Security[];
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
  health: HealthState;
  isRefreshing: boolean;
  onRefresh: () => void;
  hasApiToken: boolean;
  onOpenAuth: () => void;
  theme: ThemeMode;
  onToggleTheme: () => void;
  activeTask?: AcquisitionTaskEventSnapshot | null;
  onOpenMonitor: () => void;
  onOpenProviders: () => void;
  onOpenSystemStatus: () => void;
  watchlistSymbols?: string[];
}

const isMac =
  typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent);

const HEALTH_COPY: Record<HealthState, { text: string; led: string; title: string }> = {
  live: { text: 'API ONLINE', led: 'led led--live', title: '本地 FastAPI 网关健康检查通过' },
  checking: { text: 'CHECKING', led: 'led led--warn', title: '正在探测本地 API 网关' },
  offline: { text: 'OFFLINE', led: 'led led--off', title: '未连接本地 API（127.0.0.1:8000）' },
};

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
  onSelectSymbol,
  health,
  isRefreshing,
  onRefresh,
  hasApiToken,
  onOpenAuth,
  theme,
  onToggleTheme,
  activeTask,
  onOpenMonitor,
  onOpenProviders,
  onOpenSystemStatus,
  watchlistSymbols = [],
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

  return (
    <header className="topbar">
      <div className="shell-bleed topbar__inner">
        <div className="brand">
          <div className="brand__mark" aria-hidden="true">
            <svg
              className="brand__mark-svg"
              viewBox="0 0 24 24"
              fill="none"
              xmlns="http://www.w3.org/2000/svg"
            >
              <path
                d="M5.5 15.8 L9.4 11.2 L12.4 13.6 L18.2 7.4"
                stroke="#F0F6FC"
                strokeWidth="2.1"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
              <circle cx="18.2" cy="7.4" r="1.9" fill="var(--accent)" />
            </svg>
          </div>
          <div>
            <div className="brand__name">Market Insight Engine</div>
            <div className="brand__sub">本地优先 · 行情终端 v0.3.0</div>
          </div>
        </div>

        <div className="index-strip" aria-label="指数快照">
          {indices.map((item) => (
            <div
              className="index-cell"
              key={item.symbol}
              title={item.label + ' ' + item.symbol}
            >
              <span className="index-cell__name">{item.label}</span>
              <span className="index-cell__px">{fmtPrice(item.price)}</span>
              <span className={'index-cell__pct ' + tone(item.pct)}>
                {item.price === null ? '未收录' : fmtPct(item.pct)}
              </span>
            </div>
          ))}
        </div>

        <div className="topbar__actions">
          <div className="search" ref={wrapRef}>
            <div className="search__box">
              <Search size={13} strokeWidth={1.8} className="shrink-0 text-warm-400" />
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
              <span className="search__kbd" title="按 Ctrl/⌘ + K 快速聚焦">
                {isMac ? '⌘K' : 'Ctrl K'}
              </span>
            </div>

            {open && (
              <div className="search__pop" role="listbox" aria-label="标的搜索结果">
                <div className="search__meta">
                  <span className="eyebrow">{term.trim() ? 'SEARCH' : 'RECENT'}</span>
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
                    <div className="px-2 py-3 text-center text-[0.7rem] text-warm-400">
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
                          <span className="search__item-name truncate">{item.name}</span>
                          {watchlistSet.has(item.symbol) && (
                            <Star
                              size={10}
                              className="shrink-0"
                              style={{ color: 'var(--warn)', fill: 'var(--warn)' }}
                            />
                          )}
                        </span>
                        <span className="flex shrink-0 items-center gap-1.5">
                          <span className="eyebrow">{item.market}</span>
                          {index === active && (
                            <ArrowUpRight size={11} className="text-warm-400" />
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
              {activeTask.current_symbol && (
                <span className="hidden xl:inline num text-[0.6rem] text-warm-500">
                  {activeTask.current_symbol}
                </span>
              )}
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
            className="chip chip--quiet chip--interactive"
            onClick={onOpenSystemStatus}
            title={`${HEALTH_COPY[health].title}（点击查看系统与数据概览）`}
            aria-label="查看系统状态概览"
          >
            <span className={HEALTH_COPY[health].led} />
            <span>{HEALTH_COPY[health].text}</span>
          </button>

          <button
            type="button"
            className="btn btn--ghost"
            onClick={onToggleTheme}
            title={theme === 'dark' ? '切换为暖纸亮色主题' : '切换为深石板暗色主题'}
            aria-label={theme === 'dark' ? '切换为亮色主题' : '切换为暗色主题'}
          >
            {theme === 'dark' ? <Sun size={12} /> : <Moon size={12} />}
            <span className="hidden xl:inline">{theme === 'dark' ? '亮色' : '暗色'}</span>
          </button>

          <button
            type="button"
            className="btn btn--ghost"
            onClick={onOpenProviders}
            title="数据源 API 配置与连通测试"
            aria-label="数据源配置"
          >
            <SlidersHorizontal size={12} />
            <span className="hidden xl:inline">数据源</span>
          </button>

          <button
            type="button"
            className="btn btn--ghost"
            onClick={onOpenAuth}
            title={hasApiToken ? '已配置会话 API Token（点击修改或清除）' : '设置本地 API 认证 Token'}
            aria-label="配置 API Token"
          >
            <KeyRound size={12} />
            <span className="hidden lg:inline">{hasApiToken ? '已认证' : 'Token'}</span>
          </button>

          <button
            type="button"
            className="btn btn--ghost"
            onClick={onRefresh}
            disabled={isRefreshing}
            title="重新拉取报价、指标与预测"
            aria-label="刷新全部数据"
          >
            <RefreshCw size={12} className={isRefreshing ? 'spin' : undefined} />
            <span className="hidden lg:inline">刷新</span>
          </button>
        </div>
      </div>
    </header>
  );
};
