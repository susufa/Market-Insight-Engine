import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Search,
  RotateCw,
  ArrowUpRight,
  Star,
  CloudDownload,
  Globe,
} from 'lucide-react';
import { Tooltip } from './Tooltip';
import type {
  AcquisitionTaskEventSnapshot,
  ColorScheme,
  IndexQuote,
  OnlineSecurityCandidate,
  Security,
  TopbarIndexCandidate,
  WatchlistItem,
} from '../types';
import { fetchSecurities, registerOnlineSecurity, resolveOnlineSecurities } from '../api';
import { parseApiError } from '../lib/errorMessages';
import { useI18n } from '../i18n/I18nContext';
import type { Locale } from '../i18n/types';
import { formatSecurityDisplayName } from '../lib/format';
import { formatMarketLabel } from '../lib/labels';
import {
  COMMAND_PALETTE_LISTBOX_ID,
  buildCommandPaletteOptions,
  findNextEnabledOptionIndex,
  getCommandPaletteOptionDomId,
  isImeComposingEvent,
  resolveValidActiveOptionIndex,
  type CommandPaletteActionDef,
  type CommandPaletteOption,
} from '../lib/commandPalette';
import { TopbarIndexStrip } from './TopbarIndexStrip';
import { TopbarShortcutsPopover, TopbarTaskMenu } from './TopbarControls';
import { WatchlistPopover } from './WatchlistPopover';
import { AlertCenterPopover } from './AlertCenterPopover';

const RECENT_SYMBOLS_KEY = 'mie.recentSymbols';
const MAX_RECENT_SYMBOLS = 5;
const MAX_WATCHLIST_PREVIEW = 5;
const MAX_TYPED_RESULTS = 50;

function readRecentSymbols(): string[] {
  try {
    const raw = window.localStorage.getItem(RECENT_SYMBOLS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed
      .filter((s): s is string => typeof s === 'string' && s.trim().length > 0)
      .slice(0, MAX_RECENT_SYMBOLS);
  } catch {
    return [];
  }
}

function persistRecentSymbol(symbol: string): string[] {
  const clean = symbol.trim().toUpperCase();
  if (!clean) return readRecentSymbols();
  const next = [clean, ...readRecentSymbols().filter((s) => s !== clean)].slice(
    0,
    MAX_RECENT_SYMBOLS,
  );
  try {
    window.localStorage.setItem(RECENT_SYMBOLS_KEY, JSON.stringify(next));
  } catch {
    /* ignore storage quota / privacy mode */
  }
  return next;
}

function renderHighlightedText(text: string, query: string): React.ReactNode {
  const q = query.trim();
  if (!q) return text;
  const idx = text.toLowerCase().indexOf(q.toLowerCase());
  if (idx < 0) return text;
  return (
    <>
      {text.slice(0, idx)}
      <mark className="search__hl">{text.slice(idx, idx + q.length)}</mark>
      {text.slice(idx + q.length)}
    </>
  );
}

interface TopBarProps {
  indices: IndexQuote[];
  indexCandidates?: TopbarIndexCandidate[];
  isMutatingIndices?: boolean;
  onAddIndex?: (symbol: string) => void | Promise<void>;
  onRemoveIndex?: (symbol: string) => void | Promise<void>;
  onResetDefaultIndices?: () => void | Promise<void>;
  securities: Security[];
  catalogTotal?: number;
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => boolean | void;
  colorScheme: ColorScheme;
  onColorSchemeChange: (cs: ColorScheme) => void;
  isRefreshing: boolean;
  onRefresh: () => void;
  activeTask?: AcquisitionTaskEventSnapshot | null;
  activeTasks?: AcquisitionTaskEventSnapshot[];
  unifiedExtraActive?: number;
  totalActiveCount?: number;
  activeCountAuthoritative?: boolean;
  onSelectTaskId?: (taskId: string) => void;
  onSelectPage?: (page: import('./MossbeamLayout').RailPageId) => boolean | void;
  onToggleTheme?: () => void;
  onRunArena?: () => void;
  onQuickCheck?: () => void;
  onOpenMonitor: () => void;
  onOpenUpdate: () => void;
  watchlistSymbols?: string[];
  watchlistItems?: WatchlistItem[];
  watchlistBusy?: boolean;
  onOpenWatchlistPopover?: () => void;
  onSelectWatchlistSymbol?: (symbol: string) => boolean | void;
  onRemoveWatchlistItem?: (symbol: string) => void;
  onUpdateWatchlistBatch?: () => void;
  onReorderWatchlist?: (items: Array<{ symbol: string; sort_order: number; group_name?: string }>) => void;
  onUpdateWatchlistMeta?: (symbol: string, patch: { note?: string; group_name?: string }) => void;
  onSecurityRegistered?: (sec: Security) => void;
  isDesktop?: boolean;
  isWindowBlurred?: boolean;
  isWindowMaximized?: boolean;
  onCloseWindow?: () => void;
  onMinimizeWindow?: () => void;
  onToggleMaximize?: () => void;
  onStartWindowDrag?: (cursorRatioX: number, cursorOffsetY: number) => void;
}

export const TOPBAR_NO_DRAG_SELECTOR =
  '[data-no-drag="true"], button, input, select, textarea, a, [role="button"], [role="option"], [role="dialog"]';

export function isTopbarNoDragTarget(target: EventTarget | null): boolean {
  if (!target || typeof (target as { closest?: unknown }).closest !== 'function') {
    return false;
  }
  return Boolean((target as Element).closest(TOPBAR_NO_DRAG_SELECTOR));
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
  indexCandidates = [],
  isMutatingIndices = false,
  onAddIndex = () => {},
  onRemoveIndex = () => {},
  onResetDefaultIndices = () => {},
  securities,
  catalogTotal,
  selectedSymbol,
  onSelectSymbol,
  colorScheme,
  onColorSchemeChange,
  isRefreshing,
  onRefresh,
  activeTask,
  activeTasks = [],
  unifiedExtraActive = 0,
  totalActiveCount,
  activeCountAuthoritative,
  onSelectTaskId,
  onSelectPage,
  onToggleTheme,
  onRunArena,
  onQuickCheck,
  onOpenMonitor,
  onOpenUpdate,
  watchlistSymbols = [],
  watchlistItems = [],
  watchlistBusy = false,
  onOpenWatchlistPopover,
  onSelectWatchlistSymbol,
  onRemoveWatchlistItem = () => {},
  onUpdateWatchlistBatch = () => {},
  onReorderWatchlist,
  onUpdateWatchlistMeta,
  onSecurityRegistered,
  isDesktop = false,
  isWindowBlurred = false,
  isWindowMaximized = false,
  onCloseWindow,
  onMinimizeWindow,
  onToggleMaximize,
  onStartWindowDrag,
}) => {
  const { locale, setLocale, t } = useI18n();
  const [term, setTerm] = useState('');
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const [onlineLoading, setOnlineLoading] = useState(false);
  const [onlineResults, setOnlineResults] = useState<OnlineSecurityCandidate[] | null>(null);
  const [onlineBusySymbol, setOnlineBusySymbol] = useState<string | null>(null);
  const [langMenuOpen, setLangMenuOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);
  const [remoteQuery, setRemoteQuery] = useState('');
  const [remoteResults, setRemoteResults] = useState<Security[]>([]);
  const [remoteTotal, setRemoteTotal] = useState<number | null>(null);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [onlineError, setOnlineError] = useState<string | null>(null);
  const [taskMenuOpen, setTaskMenuOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const langMenuRef = useRef<HTMLDivElement | null>(null);
  const listRef = useRef<HTMLDivElement | null>(null);
  const actionLockRef = useRef(false);
  const watchlistSet = useMemo(() => new Set(watchlistSymbols), [watchlistSymbols]);
  const directSymbol = useMemo(() => normalizeDirectSymbol(term), [term]);
  const [recentSymbols, setRecentSymbols] = useState<string[]>(() =>
    typeof window !== 'undefined' ? readRecentSymbols() : [],
  );

  const securityMap = useMemo(() => {
    const map = new Map<string, Security>();
    for (const s of securities) {
      map.set(s.symbol.toUpperCase(), s);
    }
    return map;
  }, [securities]);

  const { results, totalMatched, recentEntries, watchlistEntries } = useMemo(() => {
    const keyword = term.trim().toLowerCase();
    if (!keyword) {
      const resolveItem = (sym: string): Security =>
        securityMap.get(sym.toUpperCase()) ?? {
          symbol: sym.toUpperCase(),
          name: sym.toUpperCase(),
          market: 'CN_A',
          currency: 'CNY',
          asset_type: 'stock',
          listing_status: 'active',
        };
      const recentList = recentSymbols.slice(0, MAX_RECENT_SYMBOLS).map(resolveItem);
      const wlList = watchlistSymbols.slice(0, MAX_WATCHLIST_PREVIEW).map(resolveItem);
      const combined =
        recentList.length > 0 || wlList.length > 0
          ? [...recentList, ...wlList]
          : securities.slice(0, 8);
      return {
        results: combined,
        totalMatched: catalogTotal && catalogTotal > 0 ? catalogTotal : securities.length,
        recentEntries: recentList,
        watchlistEntries: wlList,
      };
    }

    if (remoteQuery === keyword) {
      const cappedRemote = remoteResults.slice(0, MAX_TYPED_RESULTS);
      return {
        results: cappedRemote,
        totalMatched: remoteTotal ?? cappedRemote.length,
        recentEntries: [] as Security[],
        watchlistEntries: [] as Security[],
      };
    }

    const scored: Array<{ item: Security; score: number }> = [];
    for (const s of securities) {
      const symL = s.symbol.toLowerCase();
      const nameL = s.name.toLowerCase();
      const enL = (s.en_name ?? '').toLowerCase();
      const pyL = (s.pinyin_initials ?? '').toLowerCase();
      if (symL === keyword) {
        scored.push({ item: s, score: 0 });
      } else if (symL.startsWith(keyword)) {
        scored.push({ item: s, score: 1 });
      } else if (symL.includes(keyword)) {
        scored.push({ item: s, score: 2 });
      } else if (nameL.startsWith(keyword) || pyL.startsWith(keyword)) {
        scored.push({ item: s, score: 3 });
      } else if (nameL.includes(keyword) || enL.includes(keyword) || pyL.includes(keyword)) {
        scored.push({ item: s, score: 4 });
      }
    }
    scored.sort((a, b) => a.score - b.score || a.item.symbol.localeCompare(b.item.symbol));
    const capped = scored.slice(0, MAX_TYPED_RESULTS).map((x) => x.item);
    return {
      results: capped,
      totalMatched: scored.length,
      recentEntries: [] as Security[],
      watchlistEntries: [] as Security[],
    };
  }, [
    securities,
    securityMap,
    term,
    recentSymbols,
    watchlistSymbols,
    remoteQuery,
    remoteResults,
    remoteTotal,
    catalogTotal,
  ]);

  useEffect(() => {
    const keyword = term.trim().toLowerCase();
    if (!open || !keyword) {
      if (!keyword) {
        setRemoteQuery('');
        setRemoteResults([]);
        setRemoteTotal(null);
      }
      return;
    }

    const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    const timer = window.setTimeout(() => {
      void fetchSecurities(
        undefined,
        term.trim(),
        MAX_TYPED_RESULTS,
        undefined,
        controller?.signal,
      )
        .then((res) => {
          if (controller?.signal.aborted) return;
          setSearchError(null);
          setRemoteQuery(keyword);
          setRemoteResults((res.items ?? []).slice(0, MAX_TYPED_RESULTS));
          setRemoteTotal(typeof res.total === 'number' ? res.total : (res.items ?? []).length);
        })
        .catch((err) => {
          if (controller?.signal.aborted || (err as { name?: string } | null)?.name === 'AbortError') return;
          const friendly = parseApiError(err, locale);
          setSearchError(t('top.searchError', { message: friendly.message }));
        });
    }, 150);

    return () => {
      window.clearTimeout(timer);
      controller?.abort();
    };
  }, [term, open]);

  useEffect(() => {
    setActive(0);
    setOnlineResults(null);
    setOnlineError(null);
    if (!term.trim()) setSearchError(null);
  }, [term, open]);

  const handleTriggerOnlineSearch = useCallback(async () => {
    const q = term.trim();
    if (!q || onlineLoading) return;
    setOnlineLoading(true);
    setOnlineError(null);
    try {
      const res = await resolveOnlineSecurities(q, 10);
      setOnlineResults(res.items ?? []);
    } catch (err) {
      const friendly = parseApiError(err, locale);
      setOnlineError(t('top.searchError', { message: friendly.message }));
      setOnlineResults(null);
    } finally {
      setOnlineLoading(false);
    }
  }, [term, onlineLoading, locale, t]);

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
      if (!langMenuRef.current?.contains(event.target as Node)) setLangMenuOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      const target = event.target as HTMLElement | null;
      const typing = target && /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName);
      if (event.key === 'Escape') {
        setLangMenuOpen(false);
        setShortcutsOpen(false);
      }
      if ((event.key === 'k' || event.key === 'K') && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        inputRef.current?.focus();
        setOpen(true);
      } else if (event.key === '/' && !typing) {
        event.preventDefault();
        inputRef.current?.focus();
        setOpen(true);
      } else if (event.key === '?' && !typing) {
        event.preventDefault();
        setShortcutsOpen((prev) => !prev);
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
      const outcome = onSelectSymbol(symbol);
      if (outcome === false) return;
      setRecentSymbols(persistRecentSymbol(symbol));
      setTerm('');
      setOpen(false);
      inputRef.current?.blur();
    },
    [onSelectSymbol],
  );

  const commandDefs = useMemo<CommandPaletteActionDef[]>(() => {
    const cmds: CommandPaletteActionDef[] = [];
    if (onSelectPage) {
      cmds.push(
        { id: 'go-market', label: t('top.cmdMarket'), keys: 'market', run: () => onSelectPage('market') },
        { id: 'go-portfolio', label: t('top.cmdPortfolio'), keys: 'portfolio', run: () => onSelectPage('portfolio') },
        { id: 'go-news', label: t('top.cmdNews'), keys: 'news', run: () => onSelectPage('news') },
        { id: 'go-settings', label: t('top.cmdSettings'), keys: 'settings', run: () => onSelectPage('settings') },
        { id: 'go-logs', label: t('top.cmdLogs'), keys: 'logs', run: () => onSelectPage('logs') },
      );
    }
    if (onUpdateWatchlistBatch) {
      cmds.push({ id: 'act-wl-update', label: t('top.cmdUpdateWatchlist'), keys: 'update watchlist sync', run: onUpdateWatchlistBatch });
    }
    if (onRunArena) {
      cmds.push({ id: 'act-arena', label: t('top.cmdRunArena'), keys: 'arena train ml', run: onRunArena });
    }
    if (onQuickCheck) {
      cmds.push({ id: 'act-quickcheck', label: t('top.cmdQuickCheck'), keys: 'diagnostics check health', run: onQuickCheck });
    }
    if (onToggleTheme) {
      cmds.push({ id: 'act-theme', label: t('top.cmdToggleTheme'), keys: 'theme dark light', run: onToggleTheme });
    }
    cmds.push({
      id: 'act-cvd',
      label: t('top.cmdToggleCvd'),
      keys: 'cvd color scheme accessibility',
      run: () => onColorSchemeChange(colorScheme === 'CVD' ? 'CN' : 'CVD'),
    });
    return cmds;
  }, [
    onSelectPage,
    onUpdateWatchlistBatch,
    onRunArena,
    onQuickCheck,
    onToggleTheme,
    onColorSchemeChange,
    colorScheme,
    t,
  ]);

  const onlineTriggerLabel = onlineLoading
    ? t('top.searchOnlineLoading')
    : t('top.searchOnlineTrigger', { query: term.trim() });

  const paletteOptions = useMemo(
    () =>
      buildCommandPaletteOptions({
        term,
        directSymbol,
        commands: commandDefs,
        results,
        recentEntries,
        watchlistEntries,
        onlineLoading,
        onlineResults,
        onlineBusySymbol,
        onlineTriggerLabel,
      }),
    [
      term,
      directSymbol,
      commandDefs,
      results,
      recentEntries,
      watchlistEntries,
      onlineLoading,
      onlineResults,
      onlineBusySymbol,
      onlineTriggerLabel,
    ],
  );

  const optionIndexByKey = useMemo(() => {
    const map = new Map<string, number>();
    paletteOptions.forEach((opt, idx) => map.set(opt.key, idx));
    return map;
  }, [paletteOptions]);

  const safeActiveIndex = resolveValidActiveOptionIndex(paletteOptions, active);
  const activeOption = safeActiveIndex >= 0 ? paletteOptions[safeActiveIndex] : null;

  useEffect(() => {
    if (safeActiveIndex !== active) {
      setActive(safeActiveIndex >= 0 ? safeActiveIndex : 0);
    }
  }, [safeActiveIndex, active]);

  const executeOption = useCallback(
    (opt: CommandPaletteOption) => {
      if (opt.disabled || actionLockRef.current) return;
      if (opt.kind === 'command' && opt.command) {
        actionLockRef.current = true;
        try {
          const outcome = opt.command.run();
          if (outcome === false) return;
          setOpen(false);
          setTerm('');
          inputRef.current?.blur();
        } finally {
          actionLockRef.current = false;
        }
        return;
      }
      if (opt.kind === 'online') {
        void handleTriggerOnlineSearch();
        return;
      }
      if (opt.kind === 'online-candidate' && opt.candidate) {
        void handlePickOnlineCandidate(opt.candidate);
        return;
      }
      if (opt.symbol) {
        choose(opt.symbol);
      }
    },
    [choose, handlePickOnlineCandidate, handleTriggerOnlineSearch],
  );

  const onInputKey = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (isImeComposingEvent(event)) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setOpen(true);
      setActive((i) => {
        const cur = resolveValidActiveOptionIndex(paletteOptions, i);
        const next = findNextEnabledOptionIndex(paletteOptions, cur, 1);
        return next >= 0 ? next : 0;
      });
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setOpen(true);
      setActive((i) => {
        const cur = resolveValidActiveOptionIndex(paletteOptions, i);
        const next = findNextEnabledOptionIndex(paletteOptions, cur, -1);
        return next >= 0 ? next : 0;
      });
    } else if (event.key === 'Enter') {
      if (!open) return;
      const target =
        activeOption ??
        (safeActiveIndex >= 0 ? paletteOptions[safeActiveIndex] : null);
      if (target) {
        event.preventDefault();
        executeOption(target);
      }
    } else if (event.key === 'Escape') {
      if (open) {
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        inputRef.current?.blur();
      }
    }
  };

  const desktopActive =
    isDesktop ||
    (typeof window !== 'undefined' && Boolean(window.pywebview?.api?.start_window_drag));

  const dragCleanupRef = useRef<(() => void) | null>(null);

  useEffect(() => {
    return () => {
      dragCleanupRef.current?.();
      dragCleanupRef.current = null;
    };
  }, []);

  const handleHeaderMouseDown = useCallback(
    (event: React.MouseEvent<HTMLElement>) => {
      if (!desktopActive || event.button !== 0) return;
      if (isTopbarNoDragTarget(event.target)) return;
      if (event.detail !== 1) return;
      const startX = event.clientX;
      const startY = event.clientY;
      const vw = typeof window !== 'undefined' ? Math.max(window.innerWidth, 1) : 1;
      const cursorRatioX = Math.max(0, Math.min(1, startX / vw));
      const cursorOffsetY = Math.max(0, Math.round(startY));

      if (typeof window === 'undefined' || typeof window.addEventListener !== 'function') {
        onStartWindowDrag?.(cursorRatioX, cursorOffsetY);
        return;
      }

      dragCleanupRef.current?.();
      let triggered = false;
      const cleanup = () => {
        window.removeEventListener('mousemove', onMouseMove, true);
        window.removeEventListener('mouseup', cleanup, true);
        window.removeEventListener('blur', cleanup);
        dragCleanupRef.current = null;
      };
      const onMouseMove = (moveEv: MouseEvent) => {
        if (triggered) return;
        if ((moveEv.buttons & 1) === 0) {
          cleanup();
          return;
        }
        const dx = moveEv.clientX - startX;
        const dy = moveEv.clientY - startY;
        if (dx * dx + dy * dy >= 9) {
          triggered = true;
          cleanup();
          onStartWindowDrag?.(cursorRatioX, cursorOffsetY);
        }
      };
      dragCleanupRef.current = cleanup;
      window.addEventListener('mousemove', onMouseMove, true);
      window.addEventListener('mouseup', cleanup, true);
      window.addEventListener('blur', cleanup);
    },
    [desktopActive, onStartWindowDrag],
  );

  const handleHeaderDoubleClick = useCallback(
    (event: React.MouseEvent<HTMLElement>) => {
      if (!desktopActive) return;
      if (isTopbarNoDragTarget(event.target)) return;
      dragCleanupRef.current?.();
      onToggleMaximize?.();
    },
    [desktopActive, onToggleMaximize],
  );

  return (
    <header
      className="moss-topbar"
      data-testid="moss-topbar"
      data-desktop={desktopActive ? 'true' : undefined}
      onMouseDown={handleHeaderMouseDown}
      onDoubleClick={handleHeaderDoubleClick}
    >
      <div className="moss-topbar__left">
        {isDesktop && (
          <div
            className="traffic-lights"
            data-blurred={isWindowBlurred}
            data-no-drag="true"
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
      </div>

      <div className="moss-topbar__center">
        <TopbarIndexStrip
          indices={indices}
          candidates={indexCandidates}
          selectedSymbol={selectedSymbol}
          colorScheme={colorScheme}
          isMutating={isMutatingIndices}
          onSelectSymbol={onSelectSymbol}
          onAddIndex={onAddIndex}
          onRemoveIndex={onRemoveIndex}
          onResetDefaultIndices={onResetDefaultIndices}
        />
      </div>

      <div className="moss-topbar__right" data-no-drag="true">
        <Tooltip content={t('top.colorSchemeTitle')} side="bottom">
          <button
            type="button"
            className="moss-top-pill shrink-0"
            data-testid="topbar-color-toggle"
            data-no-drag="true"
            onClick={() =>
              onColorSchemeChange(
                colorScheme === 'CN' ? 'INTL' : colorScheme === 'INTL' ? 'CVD' : 'CN',
              )
            }
            aria-label={t('top.colorSchemeTitle')}
          >
            <span className="inline-flex items-center gap-0.5" aria-hidden="true">
              <span
                className="inline-block h-2 w-2 rounded-full"
                style={{ background: 'var(--up)' }}
              />
              <span
                className="inline-block h-2 w-2 rounded-full"
                style={{ background: 'var(--down)' }}
              />
            </span>
            <span>
              {colorScheme === 'CN'
                ? t('top.colorUpRed')
                : colorScheme === 'CVD'
                  ? t('top.colorUpBlue')
                  : t('top.colorUpGreen')}
            </span>
          </button>
        </Tooltip>

        <div className="relative shrink-0" ref={langMenuRef} data-no-drag="true">
          <Tooltip content={t('top.langMenuAria')} side="bottom" disabled={langMenuOpen}>
            <button
              type="button"
              className="moss-top-pill lang-seg shrink-0"
              data-testid="lang-switcher"
              data-no-drag="true"
              aria-haspopup="menu"
              aria-expanded={langMenuOpen}
              aria-label={t('top.langGroup')}
              onClick={() => setLangMenuOpen((v) => !v)}
            >
              <Globe size={12} className="shrink-0" />
              <span>{LANG_OPTIONS.find((item) => item.id === locale)?.label ?? '简'}</span>
            </button>
          </Tooltip>
          {langMenuOpen && (
            <div
              className="intraday-popover"
              role="menu"
              data-testid="lang-switcher-menu"
              data-no-drag="true"
              aria-label={t('top.langGroup')}
              style={{ minWidth: '7.5rem', zIndex: 85 }}
            >
              {LANG_OPTIONS.map((item) => (
                <button
                  type="button"
                  key={item.id}
                  role="menuitemradio"
                  aria-checked={locale === item.id}
                  data-lang={item.id}
                  data-active={locale === item.id}
                  className="intraday-menu-item"
                  onClick={() => {
                    setLocale(item.id);
                    setLangMenuOpen(false);
                  }}
                >
                  <span>{item.title}</span>
                  <span className="text-[length:var(--text-xs)] opacity-80">{item.label}</span>
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="search" ref={wrapRef} data-no-drag="true">
          <div className="search__box">
            <Search size={13} strokeWidth={1.8} className="shrink-0 text-[var(--ink-faint)]" />
            <input
              ref={inputRef}
              className="search__input"
              role="combobox"
              aria-autocomplete="list"
              aria-expanded={open}
              aria-controls={open ? COMMAND_PALETTE_LISTBOX_ID : undefined}
              aria-activedescendant={
                open && activeOption ? getCommandPaletteOptionDomId(activeOption.key) : undefined
              }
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
              {isMac ? '⌘K' : 'Ctrl+K'}
            </span>
          </div>

          {open && (
            <div className="search__pop" data-no-drag="true">
              <div className="search__meta">
                <span className="eyebrow">
                  {term.trim() ? t('top.searchMetaSearch') : t('top.searchMetaRecent')}
                </span>
                <span className="eyebrow">
                  {t('top.searchMetaCount', {
                    matched: term.trim() ? totalMatched : results.length,
                    total: catalogTotal && catalogTotal > 0 ? catalogTotal : securities.length,
                  })}
                </span>
              </div>
              <div
                id={COMMAND_PALETTE_LISTBOX_ID}
                className="search__list"
                ref={listRef}
                role="listbox"
                aria-label={t('top.searchResultsAria')}
              >
                {(() => {
                  const directOpt = directSymbol
                    ? paletteOptions.find((o) => o.kind === 'direct' && o.symbol === directSymbol)
                    : undefined;
                  if (!directOpt) return null;
                  const idx = optionIndexByKey.get(directOpt.key) ?? -1;
                  const isActive = idx === safeActiveIndex;
                  return (
                    <button
                      type="button"
                      id={getCommandPaletteOptionDomId(directOpt.key)}
                      role="option"
                      aria-selected={directOpt.symbol === selectedSymbol}
                      aria-label={`${t('top.optTypeDirect')}: ${directOpt.label}`}
                      className="search__item"
                      data-active={isActive}
                      data-selected={directOpt.symbol === selectedSymbol}
                      data-option-type="direct"
                      onMouseEnter={() => idx >= 0 && setActive(idx)}
                      onClick={() => executeOption(directOpt)}
                    >
                      <span className="flex min-w-0 items-baseline gap-2">
                        <span className="search__item-symbol">{directOpt.symbol}</span>
                        <span className="search__item-name truncate">
                          {t('top.searchDirectTitle')}
                        </span>
                      </span>
                      <span className="search__item-market">{t('top.searchDirectBadge')}</span>
                    </button>
                  );
                })()}
                {(() => {
                  const visibleCmdOpts = paletteOptions.filter((o) => o.kind === 'command');
                  if (visibleCmdOpts.length === 0) return null;
                  return (
                    <div className="border-b border-[var(--line)] pb-1 mb-1" data-testid="topbar-command-palette">
                      <div className="search__group-title" role="presentation">{t('top.cmdGroupTitle')}</div>
                      <div className="flex flex-wrap gap-1 px-2 pb-1">
                        {visibleCmdOpts.map((opt) => {
                          const idx = optionIndexByKey.get(opt.key) ?? -1;
                          const isActive = idx === safeActiveIndex;
                          return (
                            <button
                              key={opt.key}
                              id={getCommandPaletteOptionDomId(opt.key)}
                              type="button"
                              role="option"
                              aria-selected={isActive}
                              aria-label={`${t('top.optTypeCommand')}: ${opt.label}`}
                              disabled={opt.disabled}
                              className={`chip search__cmd-item cursor-pointer hover:border-[var(--accent)]${isActive ? ' border-[var(--accent)] bg-[var(--surface-sunk)]' : ''}`}
                              data-active={isActive}
                              data-option-type="command"
                              data-testid={`cmd-${opt.id}`}
                              onMouseEnter={() => idx >= 0 && setActive(idx)}
                              onClick={() => executeOption(opt)}
                            >
                              {opt.label}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  );
                })()}
                {paletteOptions.filter((o) => o.kind !== 'online').length === 0 ? (
                  <div className="px-2 py-3 text-center text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                    {securities.length === 0
                      ? t('top.searchEmptyCatalog')
                      : t('top.searchNoMatch')}
                  </div>
                ) : !term.trim() && (recentEntries.length > 0 || watchlistEntries.length > 0) ? (
                  <>
                    {recentEntries.length > 0 && (
                      <div className="search__group-title" role="presentation" data-testid="search-group-recent">
                        {t('top.searchGroupRecent')}
                      </div>
                    )}
                    {paletteOptions
                      .filter((o) => o.kind === 'recent' && o.security)
                      .map((opt) => {
                        const item = opt.security!;
                        const idx = optionIndexByKey.get(opt.key) ?? -1;
                        const isActive = idx === safeActiveIndex;
                        const label = formatSecurityDisplayName(item.symbol, item.name, item.en_name);
                        return (
                          <button
                            type="button"
                            key={opt.key}
                            id={getCommandPaletteOptionDomId(opt.key)}
                            role="option"
                            aria-selected={item.symbol === selectedSymbol}
                            aria-label={`${t('top.optTypeRecent')}: ${item.symbol}${label ? ` ${label}` : ''}`}
                            className="search__item"
                            data-active={isActive}
                            data-selected={item.symbol === selectedSymbol}
                            data-option-type="recent"
                            onMouseEnter={() => idx >= 0 && setActive(idx)}
                            onClick={() => executeOption(opt)}
                          >
                            <span className="flex min-w-0 items-baseline gap-2">
                              <span className="search__item-symbol">{item.symbol}</span>
                              {label ? <span className="search__item-name truncate">{label}</span> : null}
                              {watchlistSet.has(item.symbol) && (
                                <Star size={10} className="shrink-0" style={{ color: 'var(--accent)', fill: 'var(--accent)' }} />
                              )}
                            </span>
                            <span className="flex shrink-0 items-center gap-1.5">
                              <span className="eyebrow" title={item.market}>{formatMarketLabel(item.market, locale)}</span>
                              {isActive && <ArrowUpRight size={11} className="text-[var(--accent-text)]" />}
                            </span>
                          </button>
                        );
                      })}
                    {watchlistEntries.length > 0 && (
                      <div className="search__group-title" role="presentation" data-testid="search-group-watchlist">
                        {t('top.searchGroupWatchlist')}
                      </div>
                    )}
                    {paletteOptions
                      .filter((o) => o.kind === 'watchlist' && o.security)
                      .map((opt) => {
                        const item = opt.security!;
                        const idx = optionIndexByKey.get(opt.key) ?? -1;
                        const isActive = idx === safeActiveIndex;
                        const label = formatSecurityDisplayName(item.symbol, item.name, item.en_name);
                        return (
                          <button
                            type="button"
                            key={opt.key}
                            id={getCommandPaletteOptionDomId(opt.key)}
                            role="option"
                            aria-selected={item.symbol === selectedSymbol}
                            aria-label={`${t('top.optTypeWatchlist')}: ${item.symbol}${label ? ` ${label}` : ''}`}
                            className="search__item"
                            data-active={isActive}
                            data-selected={item.symbol === selectedSymbol}
                            data-option-type="watchlist"
                            onMouseEnter={() => idx >= 0 && setActive(idx)}
                            onClick={() => executeOption(opt)}
                          >
                            <span className="flex min-w-0 items-baseline gap-2">
                              <span className="search__item-symbol">{item.symbol}</span>
                              {label ? <span className="search__item-name truncate">{label}</span> : null}
                              <Star size={10} className="shrink-0" style={{ color: 'var(--accent)', fill: 'var(--accent)' }} />
                            </span>
                            <span className="flex shrink-0 items-center gap-1.5">
                              <span className="eyebrow" title={item.market}>{formatMarketLabel(item.market, locale)}</span>
                              {isActive && <ArrowUpRight size={11} className="text-[var(--accent-text)]" />}
                            </span>
                          </button>
                        );
                      })}
                  </>
                ) : (
                  <>
                    {paletteOptions
                      .filter((o) => o.kind === 'security' && o.security)
                      .map((opt) => {
                        const item = opt.security!;
                        const idx = optionIndexByKey.get(opt.key) ?? -1;
                        const isActive = idx === safeActiveIndex;
                        const label = formatSecurityDisplayName(
                          item.symbol,
                          item.name,
                          item.en_name,
                        );
                        return (
                          <button
                            type="button"
                            key={opt.key}
                            id={getCommandPaletteOptionDomId(opt.key)}
                            role="option"
                            aria-selected={item.symbol === selectedSymbol}
                            aria-label={`${t('top.optTypeSecurity')}: ${item.symbol}${label ? ` ${label}` : ''}`}
                            className="search__item"
                            data-active={isActive}
                            data-selected={item.symbol === selectedSymbol}
                            data-option-type="security"
                            onMouseEnter={() => idx >= 0 && setActive(idx)}
                            onClick={() => executeOption(opt)}
                          >
                            <span className="flex min-w-0 items-baseline gap-2">
                              <span className="search__item-symbol">
                                {renderHighlightedText(item.symbol, term)}
                              </span>
                              {label ? (
                                <span className="search__item-name truncate">
                                  {renderHighlightedText(label, term)}
                                </span>
                              ) : null}
                              {watchlistSet.has(item.symbol) && (
                                <Star
                                  size={10}
                                  className="shrink-0"
                                  style={{ color: 'var(--accent)', fill: 'var(--accent)' }}
                                />
                              )}
                            </span>
                            <span className="flex shrink-0 items-center gap-1.5">
                              <span className="eyebrow" title={item.market}>
                                {formatMarketLabel(item.market, locale)}
                              </span>
                              {isActive && (
                                <ArrowUpRight size={11} className="text-[var(--accent-text)]" />
                              )}
                            </span>
                          </button>
                        );
                      })}
                    {term.trim() && totalMatched > MAX_TYPED_RESULTS && (
                      <div className="search__overflow-hint" data-testid="search-refine-hint">
                        {t('top.searchRefineHint', {
                          shown: results.length,
                          total: totalMatched,
                        })}
                      </div>
                    )}
                  </>
                )}
                {searchError && (
                  <div className="px-2.5 py-2 text-[length:var(--text-xs)] text-[var(--danger-text)]" role="alert">
                    {searchError}
                  </div>
                )}
                {onlineError && (
                  <div className="px-2.5 py-2 text-[length:var(--text-xs)] text-[var(--danger-text)]" role="alert">
                    {onlineError}
                  </div>
                )}
                {(() => {
                  const onlineOpt = paletteOptions.find((o) => o.kind === 'online');
                  if (!onlineOpt) return null;
                  const onlineIdx = optionIndexByKey.get(onlineOpt.key) ?? -1;
                  const onlineActive = onlineIdx === safeActiveIndex;
                  const candOpts = paletteOptions.filter(
                    (o) => o.kind === 'online-candidate' && o.candidate,
                  );
                  return (
                    <>
                      <button
                        type="button"
                        id={getCommandPaletteOptionDomId(onlineOpt.key)}
                        role="option"
                        aria-selected={onlineActive}
                        aria-label={`${t('top.optTypeOnline')}: ${onlineOpt.label}`}
                        className={`search__online-btn${onlineActive ? ' bg-[var(--surface-hover)]' : ''}`}
                        data-active={onlineActive}
                        data-option-type="online"
                        data-testid="topbar-online-search-btn"
                        disabled={onlineOpt.disabled}
                        onMouseEnter={() => onlineIdx >= 0 && setActive(onlineIdx)}
                        onClick={() => executeOption(onlineOpt)}
                      >
                        <span>{onlineOpt.label}</span>
                        <ArrowUpRight size={11} />
                      </button>
                      {onlineResults !== null && onlineResults.length === 0 && (
                        <div className="px-2.5 py-2 text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                          {t('top.searchOnlineEmpty')}
                        </div>
                      )}
                      {candOpts.map((opt) => {
                        const cand = opt.candidate!;
                        const cIdx = optionIndexByKey.get(opt.key) ?? -1;
                        const cActive = cIdx === safeActiveIndex;
                        return (
                          <button
                            type="button"
                            key={opt.key}
                            id={getCommandPaletteOptionDomId(opt.key)}
                            role="option"
                            aria-selected={cand.symbol === selectedSymbol}
                            aria-label={`${t('top.optTypeOnline')}: ${cand.symbol} ${cand.name}`}
                            className="search__item"
                            data-active={cActive}
                            data-selected={cand.symbol === selectedSymbol}
                            data-option-type="online-candidate"
                            disabled={opt.disabled}
                            onMouseEnter={() => cIdx >= 0 && setActive(cIdx)}
                            onClick={() => executeOption(opt)}
                          >
                            <span className="flex min-w-0 items-baseline gap-2">
                              <span className="search__item-symbol">{cand.symbol}</span>
                              <span className="search__item-name truncate">{cand.name}</span>
                            </span>
                            <span className="flex shrink-0 items-center gap-1.5 text-[0.75rem]">
                              <span className="eyebrow">
                                {cand.region}/{cand.currency}
                              </span>
                              <span style={{ color: 'var(--accent-text)' }}>
                                {cand.in_local_catalog
                                  ? t('top.searchOnlineInCatalog')
                                  : t('top.searchOnlineAdd')}
                              </span>
                            </span>
                          </button>
                        );
                      })}
                    </>
                  );
                })()}
              </div>
            </div>
          )}
        </div>

        <WatchlistPopover
          watchlistItems={watchlistItems}
          securities={securities}
          selectedSymbol={selectedSymbol}
          colorScheme={colorScheme}
          watchlistBusy={watchlistBusy}
          onOpenPopover={onOpenWatchlistPopover}
          onSelectSymbol={onSelectWatchlistSymbol ?? onSelectSymbol}
          onRemoveWatchlistItem={onRemoveWatchlistItem}
          onUpdateWatchlistBatch={onUpdateWatchlistBatch}
          onReorderWatchlist={onReorderWatchlist}
          onUpdateWatchlistMeta={onUpdateWatchlistMeta}
        />

        <AlertCenterPopover
          selectedSymbol={selectedSymbol}
          onSelectSymbol={onSelectSymbol}
        />

        <TopbarTaskMenu
          activeTask={activeTask}
          activeTasks={activeTasks}
          unifiedExtraActive={unifiedExtraActive}
          totalActiveCount={totalActiveCount}
          activeCountAuthoritative={activeCountAuthoritative}
          taskMenuOpen={taskMenuOpen}
          onToggleTaskMenu={() => setTaskMenuOpen((v) => !v)}
          onCloseTaskMenu={() => setTaskMenuOpen(false)}
          onOpenMonitor={onOpenMonitor}
          onSelectTaskId={onSelectTaskId}
        />

        <TopbarShortcutsPopover
          open={shortcutsOpen}
          isMac={isMac}
          onToggle={() => setShortcutsOpen((prev) => !prev)}
        />

        <Tooltip content={t('top.refreshTitle')} side="bottom">
          <button
            type="button"
            className="btn btn--icon h-[1.95rem] w-[1.95rem] rounded-full"
            data-testid="topbar-refresh-btn"
            data-no-drag="true"
            onClick={onRefresh}
            disabled={isRefreshing}
            aria-label={t('top.refreshAria')}
          >
            <RotateCw size={13} className={isRefreshing ? 'spin' : undefined} />
          </button>
        </Tooltip>

        <Tooltip content={t('top.updateCtaTitle')} side="bottom">
          <button
            type="button"
            className="btn btn--primary h-[1.95rem] shrink-0 px-3"
            data-testid="topbar-update-cta"
            data-no-drag="true"
            onClick={onOpenUpdate}
          >
            <CloudDownload size={13} strokeWidth={2.2} />
            <span>{t('top.updateCta')}</span>
          </button>
        </Tooltip>
      </div>
    </header>
  );
};
