import React, { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import {
  ZoomIn,
  ZoomOut,
  RotateCcw,
  Loader2,
  Download,
  Newspaper,
  FlaskConical,
  CalendarDays,
  X,
} from 'lucide-react';
const AlertRuleModal = React.lazy(() =>
  import('./AlertRuleModal').then((m) => ({ default: m.AlertRuleModal })),
);
import { clearChartDrawings, fetchMacroCalendar, fetchMajorNewsEvents } from '../api';
import { computeFxConversions, resolveTooltipCloseColor } from '../lib/tooltipUtils';
import { classifyListingRegion, getRegionMeta } from '../lib/listingRegion';
import { evaluateMarketFreshness } from '../lib/marketFreshness';
import { formatDataOriginLabel, formatQualityStatusLabel } from '../lib/labels';
import { isPredictionValidForView } from '../lib/predictionGuard';
import { resolveMarketArrow, resolveMarketToneClass } from '../lib/marketTone';
import { buildChartFanCoordinates } from '../lib/arenaUtils';
import { mapMajorEventsToVisibleBars } from '../lib/newsUtils';
import type {
  AdjustType,
  ColorScheme,
  FxRatesResponse,
  IndicatorRow,
  MacroCalendarEventItem,
  MajorNewsEventDay,
  PredictionResult,
  QuoteResponse,
  Security,
  SubChartIndicator,
  ThemeMode,
  Timeframe,
} from '../types';
import { useI18n } from '../i18n/I18nContext';
import { useElementSize } from '../hooks/useDisplay';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { emitToast } from '../hooks/useToast';
import {
  dismissChartGestureHint,
  readChartGestureHintDismissed,
  readStoredChartOverlay,
  readStoredChartSub,
  writeStoredChartOverlay,
  writeStoredChartSub,
} from '../hooks/useUiPreferences';
import {
  clamp,
  fmtAmount,
  fmtDate,
  fmtIntradayTimestamp,
  fmtPct,
  fmtPrice,
  fmtVolume,
  formatSecurityDisplayName,
  isNum,
} from '../lib/format';
import { exportBarsIndicatorsToCsv } from '../lib/exportUtils';
const BacktestLabModal = React.lazy(() =>
  import('./BacktestLabModal').then((m) => ({ default: m.BacktestLabModal })),
);
import { OnboardingEmptyState } from './OnboardingEmptyState';
import { ChartSkeleton } from './Skeleton';
import { SmartProgressBar } from './SmartProgressBar';
import { Tooltip } from './Tooltip';

import { ChartOverlayTooltip } from './ChartOverlayTooltip';
import { ChartToolbar, ChartToolsStrip } from './ChartToolbar';
import { ChartHeroHeader } from './ChartHeroHeader';
import { ChartEventPopover } from './ChartEventPopover';
import {
  renderChartBaseCanvas,
  renderChartOverlayCanvas,
  type ChartLayerContext,
} from './chartCanvasRenderer';
import { ChartDrawingsOverlay, type ChartPlotBounds, type DrawingTool } from './ChartDrawingsOverlay';
import {
  clearChartViewportCache,
  getCanvasPlotGeometry,
  isIntradayTimeframe,
  overlaySeries,
  readCanvasTypography,
  readChartThemeTokens,
  readChartViewport,
  saveChartViewport,
  type ChartViewportSnapshot,
  type Overlay,
} from './chartHelpers';

export {
  clearChartViewportCache,
  isIntradayTimeframe,
  readChartThemeTokens,
  readChartViewport,
  saveChartViewport,
  type ChartViewportSnapshot,
};

interface ChartWorkspaceProps {
  bars: IndicatorRow[];
  timeframe: Timeframe;
  adjType: AdjustType;
  colorScheme: ColorScheme;
  theme: ThemeMode;
  symbol: string;
  qualityStatus: string;
  isLoading: boolean;
  viewKey: string;
  visible?: boolean;
  hasLocalMarketData: boolean;
  isWatchlisted: boolean;
  watchlistBusy?: boolean;
  onToggleWatchlist: (symbol: string) => void;
  prediction?: PredictionResult | null;
  quote?: QuoteResponse | null;
  security?: Security;
  fxRates?: FxRatesResponse | null;
  isCached?: boolean;
  dataOrigin?: string;
  sourceInterface?: string;
  lastLoadedAt?: string | null;
  now?: Date;
  onTimeframeChange: (tf: Timeframe) => void;
  onAdjTypeChange: (adj: AdjustType) => void;
  onColorSchemeChange: (cs: ColorScheme) => void;
  onOpenProviders: () => void;
  onQuickDemoPull: () => void;
  onCustomPull: () => void;
  onOpenUpdate?: () => void;
  onRetryConnection?: () => void;
  onQuickCheck?: () => void;
  exchangeTz?: string;
  intradayRetentionDays?: number;
  isFetchingIntraday?: boolean;
  onFetchIntraday?: () => void;
  onOpenNewsEvent?: (newsId: string) => void;
}

const SHOW_CHART_ALERT_BUTTON = false;

export const ChartWorkspace: React.FC<ChartWorkspaceProps> = ({
  bars,
  timeframe,
  adjType,
  colorScheme,
  theme,
  symbol,
  qualityStatus,
  isLoading,
  viewKey,
  visible = true,
  hasLocalMarketData,
  isWatchlisted,
  watchlistBusy = false,
  onToggleWatchlist,
  prediction,
  quote,
  security,
  fxRates,
  isCached,
  dataOrigin,
  sourceInterface,
  lastLoadedAt,
  now,
  onTimeframeChange,
  onAdjTypeChange,
  onColorSchemeChange: _onColorSchemeChange,
  onOpenProviders,
  onQuickDemoPull,
  onCustomPull,
  onOpenUpdate,
  onRetryConnection,
  onQuickCheck,
  exchangeTz,
  intradayRetentionDays,
  isFetchingIntraday = false,
  onFetchIntraday,
  onOpenNewsEvent,
}) => {
  const { locale, t } = useI18n();
  const { ref: stageRef, size } = useElementSize<HTMLDivElement>();
  const [redrawNonce, setRedrawNonce] = useState(0);
  useEffect(() => {
    const bump = () => setRedrawNonce((n) => n + 1);
    window.addEventListener('resize', bump);
    document.addEventListener('visibilitychange', bump);
    const rafId = requestAnimationFrame(bump);
    return () => {
      window.removeEventListener('resize', bump);
      document.removeEventListener('visibilitychange', bump);
      cancelAnimationFrame(rafId);
    };
  }, []);
  const baseCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const baseLayoutRef = useRef<ChartLayerContext | null>(null);
  const renderStatsRef = useRef<{ baseDraws: number; overlayDraws: number }>({
    baseDraws: 0,
    overlayDraws: 0,
  });
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const intradayMenuRef = useRef<HTMLDivElement | null>(null);
  const [kbReadout, setKbReadout] = useState('');

  const [overlay, setOverlayState] = useState<Overlay>(readStoredChartOverlay);
  const [sub, setSubState] = useState<SubChartIndicator>(readStoredChartSub);
  const [drawingTool, setDrawingTool] = useState<DrawingTool>('none');
  const [drawingsRefreshToken, setDrawingsRefreshToken] = useState(0);
  const [drawingsCount, setDrawingsCount] = useState(0);
  const [compareSymbol, setCompareSymbol] = useState('');
  const [hintDismissed, setHintDismissed] = useState<boolean>(readChartGestureHintDismissed);
  const [showVwap, setShowVwap] = useState(true);
  const [showNewsEvents, setShowNewsEvents] = useState(false);
  const [showCalendarMarkers, setShowCalendarMarkers] = useState(false);
  const [calendarEvents, setCalendarEvents] = useState<MacroCalendarEventItem[]>([]);
  const [backtestOpen, setBacktestOpen] = useState(false);
  const [alertModalOpen, setAlertModalOpen] = useState(false);
  const [eventDays, setEventDays] = useState<MajorNewsEventDay[]>([]);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [pinnedEvent, setPinnedEvent] = useState<{
    day: MajorNewsEventDay;
    x: number;
    y: number;
  } | null>(null);
  const [intradayMenuOpen, setIntradayMenuOpen] = useState(false);
  const [metaOpen, setMetaOpen] = useState(false);
  const [clockTick, setClockTick] = useState<number>(() => Date.now());
  useEffect(() => {
    if (now) return;
    if (typeof window === 'undefined') return;
    const syncClock = () => setClockTick(Date.now());
    let timer: number | undefined;
    const startTimer = () => {
      if (timer !== undefined) window.clearInterval(timer);
      timer = window.setInterval(() => {
        if (typeof document === 'undefined' || !document.hidden) {
          syncClock();
        }
      }, 30_000);
    };
    const onVisibility = () => {
      if (typeof document !== 'undefined' && !document.hidden) {
        syncClock();
        startTimer();
      } else if (timer !== undefined) {
        window.clearInterval(timer);
        timer = undefined;
      }
    };
    startTimer();
    window.addEventListener('focus', syncClock);
    document.addEventListener('visibilitychange', onVisibility);
    return () => {
      if (timer !== undefined) window.clearInterval(timer);
      window.removeEventListener('focus', syncClock);
      document.removeEventListener('visibilitychange', onVisibility);
    };
  }, [now]);
  const initialSnap = readChartViewport(viewKey);
  const [visibleCount, setVisibleCount] = useState(initialSnap?.visibleCount ?? 90);
  const [offset, setOffset] = useState(initialSnap?.offset ?? 0);
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [cursor, setCursor] = useState<{ x: number; y: number } | null>(null);

  const dragRef = useRef<{ active: boolean; startX: number; startOffset: number }>({
    active: false,
    startX: 0,
    startOffset: 0,
  });
  const zoomedRef = useRef(Boolean(initialSnap?.zoomed));

  const setOverlay = useCallback((next: Overlay) => {
    writeStoredChartOverlay(next);
    setOverlayState(next);
  }, []);

  const setSub = useCallback((next: SubChartIndicator) => {
    writeStoredChartSub(next);
    setSubState(next);
  }, []);

  const [fontScaleEpoch, setFontScaleEpoch] = useState(0);
  const chartTheme = useMemo(
    () => readChartThemeTokens(colorScheme),
    [colorScheme, theme, fontScaleEpoch],
  );
  void _onColorSchemeChange;
  const upColor = chartTheme.up;
  const downColor = chartTheme.down;
  const isIntraday = isIntradayTimeframe(timeframe);
  const effExchangeTz = useMemo(
    () =>
      exchangeTz ||
      getRegionMeta(classifyListingRegion(symbol, security?.market, security?.region)).timezone,
    [exchangeTz, symbol, security?.market, security?.region],
  );
  const fmtBarTs = useCallback(
    (ts: string | null | undefined, compact = false) =>
      isIntraday ? fmtIntradayTimestamp(ts, effExchangeTz, compact) : fmtDate(ts),
    [isIntraday, effExchangeTz],
  );

  useEffect(() => {
    if (!intradayMenuOpen) return;
    const onDocDown = (e: MouseEvent) => {
      if (intradayMenuRef.current && !intradayMenuRef.current.contains(e.target as Node)) {
        setIntradayMenuOpen(false);
      }
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setIntradayMenuOpen(false);
    };
    document.addEventListener('mousedown', onDocDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDocDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [intradayMenuOpen]);

  const total = bars.length;
  const count = clamp(visibleCount, 15, Math.max(15, total));
  const maxOffset = Math.max(0, total - count);
  const safeOffset = clamp(offset, 0, maxOffset);
  const end = Math.max(0, total - safeOffset);
  const start = Math.max(0, end - count);

  const visibleBars = useMemo(() => bars.slice(start, end), [bars, start, end]);

  useEffect(() => {
    setPinnedEvent(null);
    if (!showNewsEvents || !symbol) {
      setEventDays([]);
      return;
    }
    let cancelled = false;
    setEventsLoading(true);
    void fetchMajorNewsEvents(symbol, { min_importance: 'P1' })
      .then((res) => {
        if (!cancelled) setEventDays(res.days ?? []);
      })
      .catch(() => {
        if (!cancelled) setEventDays([]);
      })
      .finally(() => {
        if (!cancelled) setEventsLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [showNewsEvents, symbol]);

  const eventBarMap = useMemo(
    () =>
      showNewsEvents
        ? mapMajorEventsToVisibleBars(visibleBars, eventDays, isIntraday, effExchangeTz)
        : new Map<number, MajorNewsEventDay>(),
    [showNewsEvents, visibleBars, eventDays, isIntraday, effExchangeTz],
  );

  useEffect(() => {
    if (!showCalendarMarkers || !symbol) {
      setCalendarEvents([]);
      return;
    }
    let cancelled = false;
    void fetchMacroCalendar({ tz: 'Asia/Shanghai', limit: 200 })
      .then((res) => {
        if (!cancelled) {
          const all = res.items ?? [];
          setCalendarEvents(
            all.filter((ev) => !ev.symbol || ev.symbol.toUpperCase() === symbol.toUpperCase()),
          );
        }
      })
      .catch(() => {
        if (!cancelled) setCalendarEvents([]);
      });
    return () => {
      cancelled = true;
    };
  }, [showCalendarMarkers, symbol]);

  const calendarBarMap = useMemo(() => {
    const map = new Map<number, MacroCalendarEventItem[]>();
    if (!showCalendarMarkers || calendarEvents.length === 0 || visibleBars.length === 0) {
      return map;
    }
    const byDate = new Map<string, MacroCalendarEventItem[]>();
    for (const ev of calendarEvents) {
      const key = (ev.local_date || ev.event_date || '').slice(0, 10);
      if (!key) continue;
      const arr = byDate.get(key) ?? [];
      arr.push(ev);
      byDate.set(key, arr);
    }
    visibleBars.forEach((b, idx) => {
      const d = String(b.ts ?? '').slice(0, 10);
      const hits = byDate.get(d);
      if (hits && hits.length > 0) {
        map.set(idx, hits);
      }
    });
    return map;
  }, [showCalendarMarkers, calendarEvents, visibleBars]);

  // Restore or initialize viewport when instrument / timeframe / adjustment changes.
  useEffect(() => {
    const cached = readChartViewport(viewKey);
    if (cached) {
      zoomedRef.current = cached.zoomed;
      setVisibleCount(cached.visibleCount);
      setOffset(cached.offset);
    } else {
      zoomedRef.current = false;
      setOffset(0);
    }
    setHoverIndex(null);
  }, [viewKey]);

  // Persist viewport zoom/offset per viewKey across page switches.
  useEffect(() => {
    saveChartViewport(viewKey, {
      visibleCount,
      offset,
      zoomed: zoomedRef.current,
    });
  }, [viewKey, visibleCount, offset]);

  // Auto-fit bar density to the plot width until the user zooms manually.
  useEffect(() => {
    if (size.width <= 0) return;
    if (zoomedRef.current) return;
    const guess = Math.round(size.width / 16);
    setVisibleCount(clamp(guess, 45, 220));
  }, [size.width, viewKey, total]);

  // Keep zoom window inside data bounds.
  useEffect(() => {
    if (total > 0) setVisibleCount((c) => clamp(c, 15, total));
  }, [total]);

  const hoverBar = hoverIndex !== null ? visibleBars[hoverIndex] : undefined;
  const legendBar = hoverBar ?? visibleBars[visibleBars.length - 1];
  const series = useMemo(() => overlaySeries(overlay, chartTheme), [overlay, chartTheme]);
  const span = visibleBars.length;
  const activePrediction =
    isPredictionValidForView(prediction, {
      symbol,
      isIntraday,
      allowDailyOnIntraday: false,
    }) &&
    visibleBars.length > 0 &&
    safeOffset === 0
      ? prediction!
      : null;
  const projSlots = activePrediction ? clamp(activePrediction.horizon, 5, 14) : 0;
  const totalSlots = visibleBars.length + projSlots;
  const drawingPlotBounds = useMemo<ChartPlotBounds | null>(() => {
    if (visibleBars.length === 0 || size.width < 60 || size.height < 60) return null;
    const { fs, scaleFactor } = readCanvasTypography();
    const { x0, x1, priceTop, priceBottom } = getCanvasPlotGeometry(
      size.width,
      size.height,
      fs,
      scaleFactor,
    );
    let min = Infinity;
    let max = -Infinity;
    for (const bar of visibleBars) {
      if (bar.low < min) min = bar.low;
      if (bar.high > max) max = bar.high;
      for (const s of series) {
        const v = bar[s.key];
        if (isNum(v)) {
          if (v < min) min = v;
          if (v > max) max = v;
        }
      }
      if (isIntraday && showVwap && isNum(bar.vwap)) {
        if (bar.vwap < min) min = bar.vwap;
        if (bar.vwap > max) max = bar.vwap;
      }
    }
    if (activePrediction && projSlots > 0) {
      const anchorClose = visibleBars[visibleBars.length - 1].close;
      for (const st of buildChartFanCoordinates(activePrediction, anchorClose, projSlots)) {
        min = Math.min(min, st.lo95, st.lo80, st.pointClose);
        max = Math.max(max, st.up95, st.up80, st.pointClose);
      }
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) return null;
    const padY = (max - min) * 0.07 || Math.max(max * 0.01, 0.01);
    min -= padY;
    max += padY;
    if (min <= 0) min = Math.min(0.01, max * 0.01);
    return { width: size.width, height: size.height, x0, x1, priceTop, priceBottom, min, max, totalSlots };
  }, [visibleBars, size.width, size.height, series, isIntraday, showVwap, activePrediction, projSlots, totalSlots, redrawNonce]);
  const rangeLabel =
    span > 0 ? fmtBarTs(visibleBars[0].ts, false) + ' → ' + fmtBarTs(visibleBars[span - 1].ts, false) : '—';

  /* ------------------------------------------------------------------ */
  /* Dual-layer canvas rendering (static base + dynamic overlay)         */
  /* ------------------------------------------------------------------ */

  const renderOverlay = useCallback(() => {
    if (!visible) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    const overlayCanvas = canvasRef.current;
    if (!overlayCanvas) return;
    renderChartOverlayCanvas({
      canvas: overlayCanvas,
      layout: baseLayoutRef.current,
      chartTheme,
      visibleBars,
      upColor,
      downColor,
      hoverBar: hoverBar ?? null,
      hoverIndex,
      cursor,
      fmtBarTs,
    });
    renderStatsRef.current.overlayDraws += 1;
    if (wrapRef.current) {
      wrapRef.current.setAttribute('data-overlay-draws', String(renderStatsRef.current.overlayDraws));
    }
  }, [visible, chartTheme, visibleBars, upColor, downColor, hoverBar, hoverIndex, cursor, fmtBarTs]);

  const renderBase = useCallback(() => {
    if (!visible) return;
    if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
    const baseCanvas = baseCanvasRef.current;
    if (!baseCanvas) return;
    const stageRect = stageRef.current?.getBoundingClientRect();
    const width =
      stageRect && stageRect.width >= 60 ? Math.round(stageRect.width) : size.width;
    const height =
      stageRect && stageRect.height >= 60 ? Math.round(stageRect.height) : size.height;
    void redrawNonce;
    const layout = renderChartBaseCanvas({
      canvas: baseCanvas,
      width,
      height,
      chartTheme,
      visibleBars,
      series,
      overlay,
      sub,
      upColor,
      downColor,
      activePrediction,
      projSlots,
      totalSlots,
      isIntraday,
      showVwap,
      eventBarMap,
      calendarBarMap,
      fmtBarTs,
      locale,
      t,
    });
    baseLayoutRef.current = layout;
    renderStatsRef.current.baseDraws += 1;
    if (wrapRef.current) {
      wrapRef.current.setAttribute('data-base-draws', String(renderStatsRef.current.baseDraws));
    }
    const overlayCanvas = canvasRef.current;
    if (overlayCanvas) {
      const ov = latestOverlayStateRef.current;
      renderChartOverlayCanvas({
        canvas: overlayCanvas,
        layout,
        chartTheme,
        visibleBars,
        upColor,
        downColor,
        hoverBar: ov.hoverBar,
        hoverIndex: ov.hoverIndex,
        cursor: ov.cursor,
        fmtBarTs,
      });
      renderStatsRef.current.overlayDraws += 1;
      if (wrapRef.current) {
        wrapRef.current.setAttribute('data-overlay-draws', String(renderStatsRef.current.overlayDraws));
      }
    }
  }, [
    visible,
    size,
    visibleBars,
    overlay,
    sub,
    series,
    chartTheme,
    upColor,
    downColor,
    activePrediction,
    projSlots,
    totalSlots,
    isIntraday,
    showVwap,
    eventBarMap,
    calendarBarMap,
    fmtBarTs,
    locale,
    t,
    redrawNonce,
  ]);

  // Keep latest overlay state readable when base rebuilds without adding hover deps to renderBase.
  const latestOverlayStateRef = useRef({ hoverBar: hoverBar ?? null, hoverIndex, cursor });
  latestOverlayStateRef.current = { hoverBar: hoverBar ?? null, hoverIndex, cursor };

  useLayoutEffect(() => {
    if (!visible) return;
    renderBase();
  }, [visible, renderBase]);

  useLayoutEffect(() => {
    if (!visible) return;
    renderOverlay();
  }, [visible, renderOverlay]);

  const renderRef = useRef(renderBase);
  renderRef.current = renderBase;
  const visibleRef = useRef(visible);
  visibleRef.current = visible;
  const hoverRafRef = useRef<number>(0);
  const pendingPointerRef = useRef<{ x: number; y: number; index: number | null } | null>(null);

  useEffect(() => {
    if (!visible && hoverRafRef.current) {
      cancelAnimationFrame(hoverRafRef.current);
      hoverRafRef.current = 0;
    }
    return () => {
      if (hoverRafRef.current) cancelAnimationFrame(hoverRafRef.current);
    };
  }, [visible]);

  // Stable global observer wiring (created once per mount, never recreated on hover/redraw; F02).
  useEffect(() => {
    let frame = 0;
    let alive = true;
    const schedule = () => {
      if (!visibleRef.current) return;
      if (typeof document !== 'undefined' && document.visibilityState === 'hidden') return;
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => renderRef.current());
    };
    const onTransitionEnd = (event: TransitionEvent) => {
      if (event.propertyName === 'height' || event.propertyName === 'transform') {
        schedule();
      }
    };
    const bumpAndRedraw = () => {
      if (!alive) return;
      setFontScaleEpoch((v) => v + 1);
      schedule();
    };
    const onVisibilityChange = () => {
      if (document.visibilityState !== 'hidden') {
        schedule();
      }
    };
    window.addEventListener('resize', schedule);
    window.addEventListener('transitionend', onTransitionEnd);
    document.addEventListener('visibilitychange', onVisibilityChange);
    const mq = window.matchMedia('(resolution: ' + (window.devicePixelRatio || 1) + 'dppx)');
    const onDpr = () => {
      schedule();
    };
    try {
      mq.addEventListener('change', onDpr);
    } catch {
      mq.addListener(onDpr);
    }
    const observer = new MutationObserver(() => {
      bumpAndRedraw();
    });
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-font-scale', 'data-theme', 'data-color-scheme'],
    });
    document.fonts?.ready?.then(() => {
      bumpAndRedraw();
    });
    document.fonts?.addEventListener?.('loadingdone', bumpAndRedraw);
    return () => {
      alive = false;
      window.removeEventListener('resize', schedule);
      window.removeEventListener('transitionend', onTransitionEnd);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      cancelAnimationFrame(frame);
      observer.disconnect();
      document.fonts?.removeEventListener?.('loadingdone', bumpAndRedraw);
      try {
        mq.removeEventListener('change', onDpr);
      } catch {
        mq.removeListener(onDpr);
      }
    };
  }, []);

  // Wheel zoom must be non-passive to prevent page scroll.
  useEffect(() => {
    const el = wrapRef.current;
    if (!el) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      zoomedRef.current = true;
      setVisibleCount((prev) => {
        const next = event.deltaY < 0 ? prev - 6 : prev + 6;
        return clamp(next, 15, Math.max(15, bars.length));
      });
    };
    el.addEventListener('wheel', onWheel, { passive: false });
    return () => el.removeEventListener('wheel', onWheel);
  }, [bars.length]);

  const locate = (clientX: number, clientY: number) => {
    const canvas = canvasRef.current;
    if (!canvas) return null;
    const rect = canvas.getBoundingClientRect();
    const x = clientX - rect.left;
    const y = clientY - rect.top;
    const { fs, scaleFactor } = readCanvasTypography();
    const { x0, x1 } = getCanvasPlotGeometry(rect.width, rect.height, fs, scaleFactor);
    if (x < x0 || x > x1 || visibleBars.length === 0) return { x, y, index: null as number | null };
    const barSpace = (x1 - x0) / Math.max(1, totalSlots);
    const rawIndex = Math.floor((x - x0) / barSpace);
    const index = rawIndex >= 0 && rawIndex < visibleBars.length ? rawIndex : null;
    return { x, y, index };
  };

  const onPointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    canvas.setPointerCapture(event.pointerId);
    dragRef.current = { active: true, startX: event.clientX, startOffset: safeOffset };
  };

  const onPointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const hit = locate(event.clientX, event.clientY);
    if (!hit) return;
    pendingPointerRef.current = hit;
    if (!hoverRafRef.current) {
      hoverRafRef.current = requestAnimationFrame(() => {
        hoverRafRef.current = 0;
        const latest = pendingPointerRef.current;
        if (!latest) return;
        setCursor({ x: latest.x, y: latest.y });
        setHoverIndex(latest.index);
      });
    }
    if (dragRef.current.active) {
      const { fs, scaleFactor } = readCanvasTypography();
      const rect = canvasRef.current?.getBoundingClientRect();
      if (!rect) return;
      const { x0, x1 } = getCanvasPlotGeometry(rect.width, rect.height, fs, scaleFactor);
      const barSpace = (x1 - x0) / Math.max(1, totalSlots);
      const shift = Math.round((event.clientX - dragRef.current.startX) / barSpace);
      setOffset(
        clamp(dragRef.current.startOffset + shift, 0, Math.max(0, bars.length - visibleBars.length)),
      );
    }
  };

  const endDrag = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const moved = Math.abs(event.clientX - dragRef.current.startX);
    dragRef.current.active = false;
    try {
      canvasRef.current?.releasePointerCapture(event.pointerId);
    } catch {
      /* pointer already released */
    }
    if (moved < 5 && showNewsEvents && eventBarMap.size > 0) {
      const hit = locate(event.clientX, event.clientY);
      if (hit && hit.index !== null) {
        const day = eventBarMap.get(hit.index);
        if (day) {
          setPinnedEvent({ day, x: hit.x, y: hit.y });
          return;
        }
      }
      setPinnedEvent(null);
    }
  };

  const resetView = () => {
    zoomedRef.current = false;
    setOffset(0);
    setVisibleCount(clamp(Math.round(size.width / 16), 45, 220));
  };

  const zoom = (delta: number) => {
    zoomedRef.current = true;
    setVisibleCount((prev) => clamp(prev + delta, 15, Math.max(15, bars.length)));
  };

  const updateKbReadout = (idx: number) => {
    const bar = visibleBars[idx];
    if (!bar) return;
    setKbReadout(
      `${fmtBarTs(bar.ts, false)} O ${fmtPrice(bar.open)} H ${fmtPrice(bar.high)} L ${fmtPrice(bar.low)} C ${fmtPrice(bar.close)} V ${fmtVolume(bar.volume, locale)}`,
    );
  };

  const onCanvasKeyDown = (event: React.KeyboardEvent<HTMLCanvasElement>) => {
    if (visibleBars.length === 0) return;
    if (event.key === 'Escape') {
      setHoverIndex(null);
      setCursor(null);
      setKbReadout('');
      return;
    }
    if (event.key === '+' || event.key === '=') {
      event.preventDefault();
      zoom(-10);
      return;
    }
    if (event.key === '-' || event.key === '_') {
      event.preventDefault();
      zoom(10);
      return;
    }
    if (event.key === 'Home') {
      event.preventDefault();
      zoomedRef.current = true;
      setOffset(maxOffset);
      setHoverIndex(0);
      updateKbReadout(0);
      return;
    }
    if (event.key === 'End') {
      event.preventDefault();
      setOffset(0);
      const lastIdx = visibleBars.length - 1;
      setHoverIndex(lastIdx);
      updateKbReadout(lastIdx);
      return;
    }
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      if (hoverIndex === null) {
        const idx = visibleBars.length - 1;
        setHoverIndex(idx);
        updateKbReadout(idx);
      } else if (hoverIndex > 0) {
        const idx = hoverIndex - 1;
        setHoverIndex(idx);
        updateKbReadout(idx);
      } else if (safeOffset < maxOffset) {
        zoomedRef.current = true;
        setOffset(Math.min(maxOffset, safeOffset + 1));
      }
      return;
    }
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      if (hoverIndex === null) {
        const idx = visibleBars.length - 1;
        setHoverIndex(idx);
        updateKbReadout(idx);
      } else if (hoverIndex < visibleBars.length - 1) {
        const idx = hoverIndex + 1;
        setHoverIndex(idx);
        updateKbReadout(idx);
      } else if (safeOffset > 0) {
        setOffset(Math.max(0, safeOffset - 1));
      }
    }
  };

  const handleCopyVisibleRange = () => {
    if (visibleBars.length === 0) return;
    const header = ['ts', 'open', 'high', 'low', 'close', 'volume'].join('\t');
    const lines = visibleBars.map((b) =>
      [fmtBarTs(b.ts, false), b.open, b.high, b.low, b.close, b.volume].join('\t'),
    );
    const hasPred = Boolean(activePrediction);
    const note = hasPred
      ? `# ${symbol} ${timeframe} ${adjType} (${visibleBars.length} bars, ${t('chart.copyVisibleExclPred')})`
      : `# ${symbol} ${timeframe} ${adjType} (${visibleBars.length} bars)`;
    const payload = [note, header, ...lines].join('\n');
    void navigator.clipboard
      ?.writeText(payload)
      .then(() => {
        emitToast({
          message: t('chart.copyVisibleOk', { count: visibleBars.length }),
          variant: 'success',
        });
      })
      .catch(() => {
        emitToast({ message: t('chart.copyVisibleFail'), variant: 'warning' });
      });
  };

  /* ------------------------------------------------------------------ */
  /* Overlay markup                                                       */
  /* ------------------------------------------------------------------ */

  const legendItems = useMemo(() => {
    const base = series.map((s) => ({
      label: s.label,
      color: s.color,
      value: legendBar && isNum(legendBar[s.key]) ? fmtPrice(legendBar[s.key] as number) : '—',
    }));
    if (isIntraday && showVwap) {
      base.push({
        label: 'VWAP',
        color: chartTheme.vwap,
        value: legendBar && isNum(legendBar.vwap) ? fmtPrice(legendBar.vwap) : '—',
      });
    }
    return base;
  }, [series, legendBar, isIntraday, showVwap, chartTheme.vwap]);

  const subLegend = (() => {
    const bar = legendBar;
    if (!bar) return [] as Array<{ label: string; color: string; value: string }>;
    if (sub === 'VOL') {
      return [{ label: 'VOL', color: chartTheme.axis, value: fmtVolume(bar.volume, locale) }];
    }
    if (sub === 'MACD') {
      return [
        { label: 'DIF', color: chartTheme.ma5, value: isNum(bar.macd_dif) ? fmtPrice(bar.macd_dif, 3) : '—' },
        { label: 'DEA', color: chartTheme.ma10, value: isNum(bar.macd_dea) ? fmtPrice(bar.macd_dea, 3) : '—' },
        { label: 'HIST', color: chartTheme.axis, value: isNum(bar.macd_hist) ? fmtPrice(bar.macd_hist, 3) : '—' },
      ];
    }
    if (sub === 'RSI') {
      return [
        { label: 'RSI6', color: chartTheme.ma5, value: isNum(bar.rsi_6) ? fmtPrice(bar.rsi_6, 1) : '—' },
        { label: 'RSI12', color: chartTheme.ma20, value: isNum(bar.rsi_12) ? fmtPrice(bar.rsi_12, 1) : '—' },
        { label: 'RSI24', color: chartTheme.ma60, value: isNum(bar.rsi_24) ? fmtPrice(bar.rsi_24, 1) : '—' },
      ];
    }
    if (sub === 'KDJ') {
      return [
        { label: 'K', color: chartTheme.ma5, value: isNum(bar.kdj_k) ? fmtPrice(bar.kdj_k, 1) : '—' },
        { label: 'D', color: chartTheme.ma20, value: isNum(bar.kdj_d) ? fmtPrice(bar.kdj_d, 1) : '—' },
        { label: 'J', color: chartTheme.ma10, value: isNum(bar.kdj_j) ? fmtPrice(bar.kdj_j, 1) : '—' },
      ];
    }
    return [{ label: 'ATR14', color: chartTheme.ma60, value: isNum(bar.atr_14) ? fmtPrice(bar.atr_14) : '—' }];
  })();

  // Vertical placement of the sub legend sits safely inside the reserved subplot header band.
  void fontScaleEpoch;
  const { fs, scaleFactor } = readCanvasTypography();
  const { subTop, subHeaderH } = getCanvasPlotGeometry(size.width, size.height, fs, scaleFactor);
  const subLegendTop = subTop + Math.max(2, (subHeaderH - fs * 0.95) / 2);

  const prevBarClose =
    hoverIndex !== null && hoverIndex > 0 ? visibleBars[hoverIndex - 1]?.close ?? null : null;
  const tooltipChange = hoverBar
    ? prevBarClose && prevBarClose !== 0
      ? ((hoverBar.close - prevBarClose) / prevBarClose) * 100
      : ((hoverBar.close - hoverBar.open) / (hoverBar.open || 1)) * 100
    : 0;

  const tooltipStyle: React.CSSProperties | undefined = (() => {
    if (!hoverBar || !cursor || size.width === 0) return undefined;
    const width = 13.2 * fs;
    const estimated = 11.4 * fs;
    const left = clamp(cursor.x + fs * 0.9, 6, Math.max(6, size.width - width - 6));
    const top =
      cursor.y + estimated + 8 > size.height
        ? clamp(cursor.y - estimated - 6, 6, Math.max(6, size.height - estimated - 6))
        : cursor.y + fs * 0.8;
    return { left, top };
  })();

  const tooltipValueColor = hoverBar
    ? resolveTooltipCloseColor({
        close: hoverBar.close,
        open: hoverBar.open,
        prevClose: prevBarClose,
        upColor,
        downColor,
      })
    : 'var(--ink)';

  const heroPrice = quote?.last_price ?? (bars.length > 0 ? bars[bars.length - 1].close : null);
  const heroPrevClose =
    quote?.prev_close ??
    (bars.length >= 2 ? bars[bars.length - 2].close : bars.length === 1 ? bars[0].open : null);
  const heroChange = isNum(quote?.change)
    ? quote.change
    : isNum(heroPrice) && isNum(heroPrevClose)
      ? heroPrice - heroPrevClose
      : null;
  const heroPct = isNum(quote?.pct_change)
    ? quote.pct_change
    : isNum(heroChange) && isNum(heroPrevClose) && heroPrevClose !== 0
      ? (heroChange / heroPrevClose) * 100
      : null;
  const heroDeltaCls = resolveMarketToneClass(heroChange);
  const heroArrow = resolveMarketArrow(heroChange);
  const showChartSlowProgress = useDelayedLoading(isLoading || isFetchingIntraday, 250, 280);

  const prevHeroPriceRef = useRef<{ symbol: string; price: number | null }>({
    symbol,
    price: heroPrice,
  });
  const [heroPriceFlash, setHeroPriceFlash] = useState<'up' | 'down' | null>(null);

  useEffect(() => {
    const prev = prevHeroPriceRef.current;
    if (prev.symbol !== symbol) {
      prevHeroPriceRef.current = { symbol, price: heroPrice };
      setHeroPriceFlash(null);
      return;
    }
    if (prev.price !== null && heroPrice !== null && heroPrice !== prev.price) {
      const movedUp = heroPrice > prev.price;
      const flashCls: 'up' | 'down' = movedUp ? 'up' : 'down';
      prevHeroPriceRef.current = { symbol, price: heroPrice };
      setHeroPriceFlash(flashCls);
      if (typeof window !== 'undefined') {
        const timer = window.setTimeout(() => setHeroPriceFlash(null), 600);
        return () => window.clearTimeout(timer);
      }
      return;
    }
    prevHeroPriceRef.current = { symbol, price: heroPrice };
  }, [symbol, heroPrice]);

  const displaySecName = formatSecurityDisplayName(symbol, security?.name, security?.en_name);
  const heroCurrency = quote?.currency ?? security?.currency ?? 'CNY';
  const fxConversions = computeFxConversions(heroPrice, heroCurrency, fxRates ?? null);
  const heroDateText =
    isIntraday && bars.length > 0
      ? fmtBarTs(bars[bars.length - 1].ts, false)
      : quote?.ts || bars[bars.length - 1]?.ts
        ? fmtDate(quote?.ts ?? bars[bars.length - 1]?.ts)
        : t('chart.noDatesYet');
  const latestBarIso = bars.length > 0 ? bars[bars.length - 1].ts : quote?.ts;
  const freshness = useMemo(
    () =>
      evaluateMarketFreshness({
        symbol,
        market: security?.market,
        region: security?.region,
        exchangeTz: effExchangeTz,
        latestBarTs: latestBarIso,
        hasBars: bars.length > 0,
        now: now ?? new Date(clockTick),
      }),
    [symbol, security?.market, security?.region, effExchangeTz, latestBarIso, bars.length, now, clockTick],
  );

  const watchlistDisabled = watchlistBusy || !symbol;
  const watchlistDisabledReason = watchlistBusy
    ? t('disabled.watchlistBusy')
    : !symbol
      ? t('disabled.noSymbol')
      : '';
  const csvDisabled = bars.length === 0;
  const csvDisabledReason = csvDisabled ? t('disabled.noBars') : '';
  const intradayRefreshDisabled = isFetchingIntraday;
  const intradayRefreshReason = intradayRefreshDisabled ? t('disabled.fetchingIntraday') : '';

  const chartAriaSummary = t('chart.canvasAriaSummary', {
    symbol,
    name: displaySecName || symbol,
    price: heroPrice === null ? '—' : fmtPrice(heroPrice),
    pct: heroPct !== null ? fmtPct(heroPct) : '--',
    tf: timeframe,
    overlay,
    sub,
  });

  const footerBar = hoverBar ?? null;
  const footerOpen = footerBar ? footerBar.open : quote?.open;
  const footerHigh = footerBar ? footerBar.high : quote?.high;
  const footerLow = footerBar ? footerBar.low : quote?.low;
  const footerPrevClose = footerBar ? (prevBarClose ?? footerBar.open) : quote?.prev_close;
  const footerVolume = footerBar ? footerBar.volume : quote?.volume;
  const footerAmount = footerBar ? footerBar.amount : quote?.amount;
  const footerHoverTs = footerBar ? fmtBarTs(footerBar.ts, false) : null;

  return (
    <section className="moss-card" aria-label={t('chart.aria')}>
      <div className="moss-hero-head">
        <ChartHeroHeader
          symbol={symbol}
          displaySecName={displaySecName}
          isWatchlisted={isWatchlisted}
          watchlistDisabled={watchlistDisabled}
          watchlistDisabledReason={watchlistDisabledReason}
          showAlertButton={SHOW_CHART_ALERT_BUTTON}
          onToggleWatchlist={onToggleWatchlist}
          onOpenAlertModal={() => setAlertModalOpen(true)}
          heroDateText={heroDateText}
          marketStatus={freshness.marketStatus}
          localTimeText={freshness.localTimeText}
          qualityStatus={qualityStatus}
          isCached={isCached}
          dataOrigin={dataOrigin}
          heroPrice={heroPrice}
          heroPriceFlash={heroPriceFlash}
          heroCurrency={heroCurrency}
          fxConversions={fxConversions}
          fxRates={fxRates}
          heroDeltaCls={heroDeltaCls}
          heroArrow={heroArrow}
          heroChange={heroChange}
          heroPct={heroPct}
        />

        <ChartToolbar
          timeframe={timeframe}
          isIntraday={isIntraday}
          intradayMenuOpen={intradayMenuOpen}
          intradayMenuRef={intradayMenuRef}
          onToggleIntradayMenu={() => setIntradayMenuOpen((prev) => !prev)}
          onCloseIntradayMenu={() => setIntradayMenuOpen(false)}
          onTimeframeChange={onTimeframeChange}
          showVwap={showVwap}
          onToggleVwap={() => setShowVwap((v) => !v)}
          isFetchingIntraday={isFetchingIntraday}
          intradayRefreshDisabled={intradayRefreshDisabled}
          intradayRefreshReason={intradayRefreshReason}
          onFetchIntraday={onFetchIntraday}
          adjType={adjType}
          onAdjTypeChange={onAdjTypeChange}
          overlay={overlay}
          onOverlayChange={setOverlay}
          sub={sub}
          onSubChange={setSub}
          extraTools={
            <div className="chart-floating-tools" data-testid="chart-floating-tools">
              <Tooltip content={t('chart.resetTitle')} side="bottom">
                <button
                  type="button"
                  className="icon-btn"
                  onClick={resetView}
                  aria-label={t('chart.resetAria')}
                >
                  <RotateCcw size={13} />
                </button>
              </Tooltip>
              <Tooltip content={csvDisabled ? csvDisabledReason : t('chart.csvTitle')} side="bottom" delayMs={60}>
                <button
                  type="button"
                  className="btn btn--ghost h-[1.45rem] px-2 text-[length:var(--text-xs)] whitespace-nowrap shrink-0"
                  aria-disabled={csvDisabled}
                  onClick={() => {
                    if (csvDisabled) return;
                    exportBarsIndicatorsToCsv(symbol, timeframe, adjType, bars);
                    emitToast({ message: t('chart.csvExportedToast', { symbol }), variant: 'success' });
                  }}
                  aria-label={t('chart.csvAria')}
                >
                  <Download size={11} />
                  <span>{t('chart.csvBtn')}</span>
                </button>
              </Tooltip>
              <Tooltip content={t('chart.copyVisibleTitle')} side="bottom">
                <button
                  type="button"
                  className="btn btn--ghost h-[1.45rem] px-2 text-[length:var(--text-xs)] whitespace-nowrap shrink-0"
                  data-testid="chart-copy-visible-btn"
                  aria-disabled={csvDisabled}
                  onClick={() => {
                    if (!csvDisabled) handleCopyVisibleRange();
                  }}
                >
                  <span>{t('chart.copyVisibleBtn')}</span>
                </button>
              </Tooltip>
              <Tooltip content={t('chart.eventsTitle')} side="bottom">
                <button
                  type="button"
                  className="moss-pill h-[1.45rem] px-2 text-[length:var(--text-xs)] whitespace-nowrap shrink-0"
                  data-testid="chart-events-toggle"
                  data-active={showNewsEvents}
                  aria-pressed={showNewsEvents}
                  onClick={() => setShowNewsEvents((prev) => !prev)}
                >
                  <Newspaper size={11} style={showNewsEvents ? { color: 'var(--accent-text)' } : undefined} />
                  <span>{t('chart.eventsToggle')}</span>
                  {showNewsEvents && eventDays.length > 0 && (
                    <span className="font-mono text-[length:var(--text-xs)] text-[var(--accent-text)] num">
                      {eventDays.reduce((acc, d) => acc + d.event_count, 0)}
                    </span>
                  )}
                </button>
              </Tooltip>
              <Tooltip content={t('chart.calendarTitle')} side="bottom">
                <button
                  type="button"
                  className="moss-pill h-[1.45rem] px-2 text-[length:var(--text-xs)] whitespace-nowrap shrink-0"
                  data-testid="chart-calendar-toggle"
                  data-active={showCalendarMarkers}
                  aria-pressed={showCalendarMarkers}
                  aria-label={t('chart.calendarAria')}
                  onClick={() => setShowCalendarMarkers((prev) => !prev)}
                >
                  <CalendarDays
                    size={11}
                    style={showCalendarMarkers ? { color: 'var(--info-ink)' } : undefined}
                  />
                  <span>{t('chart.calendarToggle')}</span>
                  {showCalendarMarkers && calendarBarMap.size > 0 && (
                    <span className="font-mono text-[length:var(--text-xs)] text-[var(--info-ink)] num">
                      {calendarBarMap.size}
                    </span>
                  )}
                </button>
              </Tooltip>
              <Tooltip content={t('chart.backtestTitle')} side="bottom">
                <button
                  type="button"
                  className="btn btn--ghost h-[1.45rem] px-2 text-[length:var(--text-xs)] whitespace-nowrap shrink-0"
                  data-testid="chart-backtest-btn"
                  onClick={() => setBacktestOpen(true)}
                >
                  <FlaskConical size={11} />
                  <span>{t('chart.backtestBtn')}</span>
                </button>
              </Tooltip>
              <Tooltip content={t('chart.zoomInTitle')} side="bottom">
                <button
                  type="button"
                  className="icon-btn"
                  onClick={() => zoom(-12)}
                  aria-label={t('chart.zoomInAria')}
                  data-testid="chart-zoom-in-btn"
                >
                  <ZoomIn size={13} />
                </button>
              </Tooltip>
              <Tooltip content={t('chart.zoomOutTitle')} side="bottom">
                <button
                  type="button"
                  className="icon-btn"
                  onClick={() => zoom(12)}
                  aria-label={t('chart.zoomOutAria')}
                  data-testid="chart-zoom-out-btn"
                >
                  <ZoomOut size={13} />
                </button>
              </Tooltip>
            </div>
          }
        />
      </div>

      <ChartToolsStrip
        drawingTool={drawingTool}
        onDrawingToolChange={setDrawingTool}
        onClearDrawings={() => {
          const targetSymbol = symbol;
          const targetTimeframe = timeframe;
          if (drawingsCount <= 0) return;
          void clearChartDrawings(targetSymbol, targetTimeframe)
            .then(() => {
              setDrawingsRefreshToken((c) => c + 1);
            })
            .catch(() => {
              setDrawingsRefreshToken((c) => c + 1);
            });
        }}
        compareSymbol={compareSymbol}
        onCompareSymbolChange={setCompareSymbol}
      />

      <div className="chart-stage" ref={stageRef}>
        <div
          className="chart-canvas-wrap"
          ref={wrapRef}
          data-base-draws={renderStatsRef.current.baseDraws}
          data-overlay-draws={renderStatsRef.current.overlayDraws}
          style={{ position: 'absolute', inset: 0 }}
        >
          <canvas
            ref={baseCanvasRef}
            className="chart-canvas chart-canvas--base"
            data-testid="chart-base-canvas"
            aria-hidden="true"
          />
          <canvas
            ref={canvasRef}
            className="chart-canvas chart-canvas--overlay"
            data-testid="chart-overlay-canvas"
            tabIndex={0}
            role="img"
            aria-label={chartAriaSummary}
            onKeyDown={onCanvasKeyDown}
            onPointerDown={onPointerDown}
            onPointerMove={onPointerMove}
            onPointerUp={endDrag}
            onPointerCancel={endDrag}
            onPointerLeave={() => {
              setHoverIndex(null);
              setCursor(null);
            }}
            onDoubleClick={resetView}
          />
          <span className="sr-only" aria-live="polite" data-testid="chart-kb-readout">
            {kbReadout}
          </span>
          {visibleBars.length > 0 && (
            <ChartDrawingsOverlay
              symbol={symbol}
              timeframe={timeframe}
              adjType={adjType}
              visibleBars={visibleBars}
              plotBounds={drawingPlotBounds}
              tool={drawingTool}
              onToolDone={() => setDrawingTool('none')}
              refreshToken={drawingsRefreshToken}
              onDrawingsCountChange={setDrawingsCount}
              compareSymbol={compareSymbol}
            />
          )}
        </div>

        {visibleBars.length > 0 && (
          <>
            <div className="chart-legend">
              <span className="legend-item">
                <span className="eyebrow" style={{ color: 'var(--ink-faint)' }}>
                  {symbol}
                </span>
              </span>
              {legendItems.map((item) => (
                <span className="legend-item" key={item.label}>
                  <span className="legend-swatch" style={{ background: item.color }} />
                  <span style={{ color: 'var(--ink-muted)' }}>{item.label}</span>
                  <span style={{ color: 'var(--ink)', fontWeight: 500 }}>{item.value}</span>
                </span>
              ))}
              <span className="legend-item chart-range" style={{ marginLeft: 'auto' }}>
                {showNewsEvents && (
                  eventsLoading ? (
                    <span className="mr-2 text-[0.75rem] text-[var(--ink-faint)]">
                      {t('chart.eventsLoading')}
                    </span>
                  ) : eventDays.length > 0 ? (
                    <button
                      type="button"
                      data-testid="chart-events-count-chip"
                      className="moss-pill mr-2 h-[1.25rem] px-2 text-[0.75rem] whitespace-nowrap"
                      onClick={() => {
                        const latestDay = eventDays[eventDays.length - 1];
                        if (latestDay) {
                          setPinnedEvent({
                            day: latestDay,
                            x: Math.max(24, size.width * 0.55),
                            y: 52,
                          });
                        }
                      }}
                    >
                      <span style={{ color: 'var(--accent-text)' }}>●</span>
                      <span>
                        {`${eventDays[eventDays.length - 1].trade_date} (${eventDays.reduce(
                          (acc, d) => acc + d.event_count,
                          0,
                        )})`}
                      </span>
                    </button>
                  ) : (
                    <span
                      className="mr-2 text-[0.75rem] text-[var(--ink-faint)]"
                      data-testid="chart-events-empty-hint"
                    >
                      {t('chart.eventsEmptyHint')}
                    </span>
                  )
                )}
                <span style={{ color: 'var(--ink-faint)' }}>{rangeLabel}</span>
              </span>
            </div>

            <div className="chart-sublegend" style={{ top: subLegendTop }}>
              {subLegend.map((item) => (
                <span className="legend-item" key={item.label}>
                  <span className="legend-swatch" style={{ background: item.color }} />
                  <span style={{ color: 'var(--ink-muted)' }}>{item.label}</span>
                  <span style={{ color: 'var(--ink)', fontWeight: 500 }}>{item.value}</span>
                </span>
              ))}
            </div>
          </>
        )}

        {visibleBars.length === 0 && isLoading && <ChartSkeleton />}

        {visibleBars.length === 0 && !isLoading && (
          isIntraday && onFetchIntraday ? (
            <div className="empty-state" data-testid="intraday-empty-state">
              <div className="empty-state__title">
                {t('chart.intradayEmptyTitle', { symbol, tf: timeframe })}
              </div>
              <div className="empty-state__hint">
                {t('chart.intradayEmptyHint', {
                  days: intradayRetentionDays ?? (timeframe === '1m' ? 5 : 30),
                })}
              </div>
              <div className="mt-2 flex items-center justify-center gap-2">
                <button
                  type="button"
                  className="btn btn--primary"
                  data-testid="intraday-fetch-btn"
                  disabled={isFetchingIntraday}
                  onClick={onFetchIntraday}
                >
                  {isFetchingIntraday ? <Loader2 size={12} className="spin" /> : <Download size={12} />}
                  {isFetchingIntraday ? t('chart.intradayPullingBtn') : t('chart.intradayPullBtn')}
                </button>
              </div>
            </div>
          ) : (
            <OnboardingEmptyState
              mode={hasLocalMarketData ? 'single_symbol' : 'cold_start'}
              symbol={symbol}
              qualityStatus={qualityStatus}
              isCached={isCached}
              onOpenProviders={onOpenProviders}
              onQuickDemoPull={onQuickDemoPull}
              onCustomPull={onCustomPull}
              onOpenUpdate={onOpenUpdate}
              onRetryConnection={onRetryConnection}
              onQuickCheck={onQuickCheck}
            />
          )
        )}

        {showChartSlowProgress && (
          <>
            <SmartProgressBar
              active
              variant="top"
              label={t('chart.loadingLabel')}
              className="chart-slow-top"
              testId="chart-slow-progress"
            />
            <div className="chart-loading-bar">
              <Loader2 size={11} className="spin text-warm-500" />
              <span className="eyebrow">{t('chart.loadingText')}</span>
            </div>
          </>
        )}

        {hoverBar && cursor && tooltipStyle && (
          <ChartOverlayTooltip
            hoverBar={hoverBar}
            tooltipStyle={tooltipStyle}
            tooltipValueColor={tooltipValueColor}
            tooltipChange={tooltipChange}
            fmtBarTs={fmtBarTs}
            heroCurrency={heroCurrency}
            isIntraday={isIntraday}
            showVwap={showVwap}
            legendItems={legendItems}
            eventBucket={hoverIndex !== null ? eventBarMap.get(hoverIndex) : undefined}
            calendarEvents={hoverIndex !== null ? calendarBarMap.get(hoverIndex) : undefined}
          />
        )}

        {pinnedEvent && (
          <ChartEventPopover
            pinnedEvent={pinnedEvent}
            containerWidth={size.width}
            containerHeight={size.height}
            onClose={() => setPinnedEvent(null)}
            onOpenNewsEvent={onOpenNewsEvent}
          />
        )}
      {visibleBars.length > 0 && !hintDismissed && (
        <div className="chart-gesture-hint" data-testid="chart-gesture-hint">
          <span>{t('chart.gestureHint')}</span>
          <button
            type="button"
            className="icon-btn"
            data-testid="chart-gesture-hint-close"
            aria-label={t('app.dismiss')}
            onClick={() => {
              dismissChartGestureHint();
              setHintDismissed(true);
            }}
          >
            <X size={11} />
          </button>
        </div>
      )}
      </div>
      <div className="moss-hero-footer selectable">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          {footerHoverTs && (
            <span className="chip chip--quiet num" data-testid="chart-footer-hover-ts">
              {footerHoverTs}
            </span>
          )}
          <span>{t('chart.footerOpen')} <b className="text-[var(--ink)] font-medium">{fmtPrice(footerOpen)}</b></span>
          <span>{t('chart.footerHigh')} <b className="text-[var(--ink)] font-medium">{fmtPrice(footerHigh)}</b></span>
          <span>{t('chart.footerLow')} <b className="text-[var(--ink)] font-medium">{fmtPrice(footerLow)}</b></span>
          <span>{t('chart.footerPrevClose')} <b className="text-[var(--ink)] font-medium">{fmtPrice(footerPrevClose)}</b></span>
          <span>{t('chart.footerVolume')} <b className="text-[var(--ink)] font-medium">{fmtVolume(footerVolume, locale)}</b></span>
          <span>{t('chart.footerAmount')} <b className="text-[var(--ink)] font-medium">{fmtAmount(footerAmount, locale, heroCurrency)}</b></span>
        </div>
        <div className="flex items-center gap-3 text-[0.75rem]">
          <span className="inline-flex items-center gap-1.5 text-[var(--ink-soft)]">
            <span className="inline-block h-[2px] w-3 bg-[var(--ink-soft)]" />
            {t('chart.legendActual')}
          </span>
          {activePrediction && (
            <span
              className="inline-flex items-center gap-1.5 text-[var(--accent-text)]"
              data-testid="chart-prediction-fan-legend"
            >
              <span className="inline-block h-[2px] w-3 border-t-2 border-dashed border-[var(--accent)]" />
              {activePrediction.model_family
                ? `${activePrediction.model_family.toUpperCase()} · `
                : ''}
              {t('chart.legendFan', { horizon: activePrediction.horizon })} ({t('chart.legendBand80')} /{' '}
              {t('chart.legendBand95')})
            </span>
          )}
          <div className="relative inline-flex items-center gap-2">
            <button
              type="button"
              className="moss-pill h-5 px-2 text-[0.75rem]"
              data-testid="chart-meta-toggle"
              aria-expanded={metaOpen}
              onClick={() => setMetaOpen((v) => !v)}
            >
              <span>{isCached ? t('chart.originCached') : formatDataOriginLabel(dataOrigin || 'unknown', locale)}</span>
              <span className="opacity-60">· {t('chart.metaToggle')}</span>
            </button>
            {metaOpen && (
              <div
                className="pred-popover"
                role="region"
                aria-label={t('chart.metaToggle')}
                data-testid="chart-meta-panel"
                style={{ bottom: 'calc(100% + 6px)', right: 0, top: 'auto', minWidth: '15rem' }}
              >
                <div className="tip-row py-0.5">
                  <span className="tip-row__k">{t('chart.metaOrigin')}</span>
                  <span className="tip-row__v" data-testid="chart-meta-origin">
                    {formatDataOriginLabel(dataOrigin || 'unknown', locale)}
                    {sourceInterface ? ` (${sourceInterface})` : ''}
                  </span>
                </div>
                <div className="tip-row py-0.5">
                  <span className="tip-row__k">{t('chart.metaCache')}</span>
                  <span className="tip-row__v" data-testid="chart-meta-cache">
                    {isCached ? t('chart.metaCacheHit') : t('chart.metaCacheMiss')}
                  </span>
                </div>
                <div className="tip-row py-0.5">
                  <span className="tip-row__k">{t('chart.metaAsOf')}</span>
                  <span className="tip-row__v num" data-testid="chart-meta-asof">
                    {heroDateText}
                  </span>
                </div>
                <div className="tip-row py-0.5">
                  <span className="tip-row__k">{t('chart.metaLastRefresh')}</span>
                  <span className="tip-row__v num" data-testid="chart-meta-last-refresh">
                    {lastLoadedAt ? fmtBarTs(lastLoadedAt, false) : t('chart.metaNeverRefreshed')}
                  </span>
                </div>
                <div className="tip-row py-0.5">
                  <span className="tip-row__k">{t('chart.metaQuality')}</span>
                  <span className="tip-row__v" data-testid="chart-meta-quality">
                    {formatQualityStatusLabel(qualityStatus, locale)}
                  </span>
                </div>
                {qualityStatus === 'UNKNOWN' && (
                  <div className="mt-1 text-[0.75rem] text-[var(--ink-faint)]">
                    {t('chart.qualityPendingNote')}
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      </div>
      {backtestOpen && (
        <React.Suspense fallback={null}>
          <BacktestLabModal
            isOpen={backtestOpen}
            initialSymbol={symbol}
            colorScheme={colorScheme}
            onClose={() => setBacktestOpen(false)}
          />
        </React.Suspense>
      )}
      {alertModalOpen && (
        <React.Suspense fallback={null}>
          <AlertRuleModal
            open={alertModalOpen}
            symbol={symbol}
            latestClose={
              quote && typeof quote.last_price === 'number'
                ? quote.last_price
                : bars.length > 0
                  ? bars[bars.length - 1].close
                  : null
            }
            onClose={() => setAlertModalOpen(false)}
          />
        </React.Suspense>
      )}
    </section>
  );
};
