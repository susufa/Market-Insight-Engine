import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ZoomIn,
  ZoomOut,
  RotateCcw,
  Loader2,
  Download,
  Newspaper,
  Star,
  ChevronDown,
  RefreshCw,
  X,
} from 'lucide-react';
import { fetchMajorNewsEvents } from '../api';
import { computeFxConversions, resolveTooltipCloseColor } from '../lib/tooltipUtils';
import { classifyListingRegion, getRegionMeta } from '../lib/listingRegion';
import { buildChartFanCoordinates } from '../lib/arenaUtils';
import { mapMajorEventsToVisibleBars, resolveNewsSentimentDeltaClass } from '../lib/newsUtils';
import type {
  AdjustType,
  ColorScheme,
  FxRatesResponse,
  IndicatorRow,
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
import {
  clamp,
  fmtAmount,
  fmtDate,
  fmtIntradayTimestamp,
  fmtPct,
  fmtPrice,
  fmtSigned,
  fmtVolume,
  formatSecurityDisplayName,
  isNum,
  tone,
} from '../lib/format';
import { exportBarsIndicatorsToCsv } from '../lib/exportUtils';
import { OnboardingEmptyState } from './OnboardingEmptyState';
import { SmartProgressBar } from './SmartProgressBar';

type Overlay = 'MA' | 'EMA' | 'BOLL' | 'NONE';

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
  onTimeframeChange: (tf: Timeframe) => void;
  onAdjTypeChange: (adj: AdjustType) => void;
  onColorSchemeChange: (cs: ColorScheme) => void;
  onOpenProviders: () => void;
  onQuickDemoPull: () => void;
  onCustomPull: () => void;
  onOpenUpdate?: () => void;
  exchangeTz?: string;
  intradayRetentionDays?: number;
  isFetchingIntraday?: boolean;
  onFetchIntraday?: () => void;
  onOpenNewsEvent?: (newsId: string) => void;
}

interface ChartThemeTokens {
  bg: string;
  grid: string;
  gridSoft: string;
  axis: string;
  crosshair: string;
  tooltipBg: string;
  tooltipInk: string;
  lastTagInk: string;
  up: string;
  down: string;
  ma5: string;
  ma10: string;
  ma20: string;
  ma60: string;
  boll: string;
  vwap: string;
  volAlpha: number;
  predLine: string;
  predBand80: string;
  predBand95: string;
  predLabel: string;
  fontMono: string;
}

const DEFAULT_MONO = '"JetBrains Mono","Cascadia Mono","Consolas",ui-monospace,monospace';

function cssVar(styles: CSSStyleDeclaration, name: string, fallback: string): string {
  const val = styles.getPropertyValue(name).trim();
  return val || fallback;
}

export function readChartThemeTokens(colorScheme: ColorScheme): ChartThemeTokens {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    const up = colorScheme === 'CN' ? '#FF5252' : '#2EE59D';
    const down = colorScheme === 'CN' ? '#2EE59D' : '#FF5252';
    return {
      bg: '#0A0A0A',
      grid: '#1C1C1C',
      gridSoft: '#141414',
      axis: '#949494',
      crosshair: '#B8B8B8',
      tooltipBg: '#141414',
      tooltipInk: '#FFFFFF',
      lastTagInk: '#000000',
      up,
      down,
      ma5: '#C8F135',
      ma10: '#7DD3FC',
      ma20: '#E3B341',
      ma60: '#A78BFA',
      boll: '#94B823',
      vwap: '#F59E0B',
      volAlpha: 0.52,
      predLine: '#C8F135',
      predBand80: 'rgba(200, 241, 53, 0.17)',
      predBand95: 'rgba(200, 241, 53, 0.08)',
      predLabel: '#C8F135',
      fontMono: DEFAULT_MONO,
    };
  }
  const styles = getComputedStyle(document.documentElement);
  const upBase = cssVar(styles, '--up', '#FF5252');
  const downBase = cssVar(styles, '--down', '#2EE59D');
  const volAlphaRaw = parseFloat(styles.getPropertyValue('--chart-vol-alpha'));
  return {
    bg: cssVar(styles, '--chart-bg', '#0A0A0A'),
    grid: cssVar(styles, '--chart-grid', '#1C1C1C'),
    gridSoft: cssVar(styles, '--chart-grid-soft', '#141414'),
    axis: cssVar(styles, '--chart-axis', '#949494'),
    crosshair: cssVar(styles, '--chart-crosshair', '#B8B8B8'),
    tooltipBg: cssVar(styles, '--chart-tooltip-bg', '#141414'),
    tooltipInk: cssVar(styles, '--chart-tooltip-ink', '#FFFFFF'),
    lastTagInk: cssVar(styles, '--chart-last-tag-ink', '#000000'),
    up: colorScheme === 'CN' ? upBase : downBase,
    down: colorScheme === 'CN' ? downBase : upBase,
    ma5: cssVar(styles, '--chart-ma5', '#C8F135'),
    ma10: cssVar(styles, '--chart-ma10', '#7DD3FC'),
    ma20: cssVar(styles, '--chart-ma20', '#E3B341'),
    ma60: cssVar(styles, '--chart-ma60', '#A78BFA'),
    boll: cssVar(styles, '--chart-boll', '#94B823'),
    vwap: cssVar(styles, '--chart-vwap', '#F59E0B'),
    volAlpha: Number.isFinite(volAlphaRaw) ? clamp(volAlphaRaw, 0.2, 1) : 0.52,
    predLine: cssVar(styles, '--chart-pred-line', '#C8F135'),
    predBand80: cssVar(styles, '--chart-pred-band-80', 'rgba(200, 241, 53, 0.17)'),
    predBand95: cssVar(styles, '--chart-pred-band-95', 'rgba(200, 241, 53, 0.08)'),
    predLabel: cssVar(styles, '--chart-pred-label', '#C8F135'),
    fontMono: cssVar(styles, '--font-mono', DEFAULT_MONO),
  };
}

const SUB_TABS: SubChartIndicator[] = ['VOL', 'MACD', 'RSI', 'KDJ', 'ATR'];

type MacroTimeframe = '1d' | '1w' | '1M' | '1Q' | '1Y';
type IntradayTimeframe = '1m' | '5m' | '15m' | '30m' | '60m';
const TIMEFRAME_IDS: MacroTimeframe[] = ['1d', '1w', '1M', '1Q', '1Y'];
const INTRADAY_TIMEFRAMES: IntradayTimeframe[] = ['1m', '5m', '15m', '30m', '60m'];
const ADJUST_IDS: AdjustType[] = ['none', 'qfq', 'hfq'];
const OVERLAY_IDS: Overlay[] = ['MA', 'EMA', 'BOLL', 'NONE'];

export function isIntradayTimeframe(tf: Timeframe): tf is IntradayTimeframe {
  return tf === '1m' || tf === '5m' || tf === '15m' || tf === '30m' || tf === '60m';
}

function overlaySeries(
  overlay: Overlay,
  tokens: ChartThemeTokens,
): Array<{ key: keyof IndicatorRow; label: string; color: string }> {
  if (overlay === 'MA') {
    return [
      { key: 'ma_5', label: 'MA5', color: tokens.ma5 },
      { key: 'ma_10', label: 'MA10', color: tokens.ma10 },
      { key: 'ma_20', label: 'MA20', color: tokens.ma20 },
      { key: 'ma_60', label: 'MA60', color: tokens.ma60 },
    ];
  }
  if (overlay === 'EMA') {
    return [
      { key: 'ema_12', label: 'EMA12', color: tokens.ma5 },
      { key: 'ema_26', label: 'EMA26', color: tokens.ma10 },
    ];
  }
  if (overlay === 'BOLL') {
    return [
      { key: 'boll_upper', label: 'UP', color: tokens.boll },
      { key: 'boll_mid', label: 'MID', color: tokens.ma5 },
      { key: 'boll_lower', label: 'LOW', color: tokens.boll },
    ];
  }
  return [];
}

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
  onTimeframeChange,
  onAdjTypeChange,
  onColorSchemeChange: _onColorSchemeChange,
  onOpenProviders,
  onQuickDemoPull,
  onCustomPull,
  onOpenUpdate,
  exchangeTz,
  intradayRetentionDays,
  isFetchingIntraday = false,
  onFetchIntraday,
  onOpenNewsEvent,
}) => {
  const { t } = useI18n();
  const { ref: stageRef, size } = useElementSize<HTMLDivElement>();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const intradayMenuRef = useRef<HTMLDivElement | null>(null);

  const [overlay, setOverlay] = useState<Overlay>('MA');
  const [sub, setSub] = useState<SubChartIndicator>('VOL');
  const [showVwap, setShowVwap] = useState(true);
  const [showNewsEvents, setShowNewsEvents] = useState(false);
  const [eventDays, setEventDays] = useState<MajorNewsEventDay[]>([]);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [pinnedEvent, setPinnedEvent] = useState<{
    day: MajorNewsEventDay;
    x: number;
    y: number;
  } | null>(null);
  const [intradayMenuOpen, setIntradayMenuOpen] = useState(false);
  const [visibleCount, setVisibleCount] = useState(90);
  const [offset, setOffset] = useState(0);
  const [hoverIndex, setHoverIndex] = useState<number | null>(null);
  const [cursor, setCursor] = useState<{ x: number; y: number } | null>(null);

  const dragRef = useRef<{ active: boolean; startX: number; startOffset: number }>({
    active: false,
    startX: 0,
    startOffset: 0,
  });
  const zoomedRef = useRef(false);

  const chartTheme = useMemo(() => readChartThemeTokens(colorScheme), [colorScheme, theme]);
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

  // Reset viewport when the instrument / timeframe / adjustment changes.
  useEffect(() => {
    zoomedRef.current = false;
    setOffset(0);
    setHoverIndex(null);
  }, [viewKey]);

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
    !isIntraday &&
    prediction &&
    prediction.symbol.toUpperCase() === symbol.toUpperCase() &&
    visibleBars.length > 0 &&
    safeOffset === 0
      ? prediction
      : null;
  const projSlots = activePrediction ? clamp(activePrediction.horizon, 5, 14) : 0;
  const totalSlots = visibleBars.length + projSlots;
  const rangeLabel =
    span > 0 ? fmtBarTs(visibleBars[0].ts, false) + ' → ' + fmtBarTs(visibleBars[span - 1].ts, false) : '—';

  /* ------------------------------------------------------------------ */
  /* Canvas rendering                                                     */
  /* ------------------------------------------------------------------ */

  const render = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const width = size.width;
    const height = size.height;
    if (width < 60 || height < 60) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 2.5);
    const bw = Math.round(width * dpr);
    const bh = Math.round(height * dpr);
    if (canvas.width !== bw || canvas.height !== bh) {
      canvas.width = bw;
      canvas.height = bh;
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.fillStyle = chartTheme.bg;
    ctx.fillRect(0, 0, width, height);

    const fs = parseFloat(getComputedStyle(document.documentElement).fontSize) || 14;
    const axisW = Math.max(46, fs * 3.55);
    const x0 = fs * 0.35;
    const x1 = width - axisW;
    const dateH = fs * 1.2;
    const plotTop = fs * 1.3;
    const plotBottom = height - dateH;
    if (plotBottom - plotTop < 50) return;

    const gap = fs * 0.45;
    const plotH = plotBottom - plotTop;
    const subH = clamp(plotH * 0.25, fs * 2.4, plotH * 0.4);
    const priceTop = plotTop;
    const priceBottom = plotBottom - subH - gap;
    const subTop = priceBottom + gap;
    const subBottom = plotBottom;
    const priceH = priceBottom - priceTop;
    if (priceH < 40) return;

    const labelPx = (fs * 0.64).toFixed(1) + 'px ';
    ctx.font = '500 ' + labelPx + chartTheme.fontMono;
    ctx.textBaseline = 'middle';

    // Empty state is rendered as DOM (crisper type); the canvas stays blank.
    if (visibleBars.length === 0) return;

    // ---- price range -------------------------------------------------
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
    const anchorClose = visibleBars[visibleBars.length - 1].close;
    const fanSteps =
      activePrediction && projSlots > 0
        ? buildChartFanCoordinates(activePrediction, anchorClose, projSlots)
        : [];
    const lastStep = fanSteps.length > 0 ? fanSteps[fanSteps.length - 1] : null;
    if (fanSteps.length > 0) {
      for (const st of fanSteps) {
        min = Math.min(min, st.lo95, st.lo80, st.pointClose);
        max = Math.max(max, st.up95, st.up80, st.pointClose);
      }
    }
    if (!Number.isFinite(min) || !Number.isFinite(max)) return;
    const padY = (max - min) * 0.07 || Math.max(max * 0.01, 0.01);
    min -= padY;
    max += padY;
    if (min <= 0) min = Math.min(0.01, max * 0.01);
    const priceY = (value: number) => priceBottom - ((value - min) / (max - min)) * priceH;

    // ---- sub range ---------------------------------------------------
    let subMin = 0;
    let subMax = 1;
    if (sub === 'VOL') {
      subMax = 1;
      for (const bar of visibleBars) subMax = Math.max(subMax, bar.volume);
      subMin = 0;
    } else if (sub === 'MACD') {
      let peak = 0.0001;
      for (const bar of visibleBars) {
        for (const key of ['macd_dif', 'macd_dea', 'macd_hist'] as const) {
          const v = bar[key];
          if (isNum(v)) peak = Math.max(peak, Math.abs(v));
        }
      }
      subMax = peak * 1.15;
      subMin = -subMax;
    } else if (sub === 'RSI' || sub === 'KDJ') {
      subMin = 0;
      subMax = 100;
    } else {
      let lo = Infinity;
      let hi = -Infinity;
      for (const bar of visibleBars) {
        const v = bar.atr_14;
        if (isNum(v)) {
          lo = Math.min(lo, v);
          hi = Math.max(hi, v);
        }
      }
      if (!Number.isFinite(lo) || !Number.isFinite(hi)) {
        lo = 0;
        hi = 1;
      }
      subMin = Math.max(0, lo * 0.85);
      subMax = hi * 1.1 || 1;
    }
    const subY = (value: number) =>
      subBottom - ((clamp(value, subMin, subMax) - subMin) / (subMax - subMin || 1)) * subH;

    const barSpace = (x1 - x0) / Math.max(1, totalSlots);
    const bodyW = clamp(barSpace * 0.62, 1, fs * 0.9);
    const cx = (i: number) => x0 + i * barSpace + barSpace / 2;

    // ---- horizontal grid + price axis --------------------------------
    const steps = priceH > 300 ? 6 : priceH > 180 ? 5 : 4;
    ctx.setLineDash([1, 4]);
    ctx.lineWidth = 1;
    ctx.strokeStyle = chartTheme.grid;
    ctx.fillStyle = chartTheme.axis;
    ctx.textAlign = 'left';
    for (let i = 0; i <= steps; i++) {
      const y = Math.round(priceTop + (priceH / steps) * i) + 0.5;
      ctx.beginPath();
      ctx.moveTo(x0, y);
      ctx.lineTo(x1, y);
      ctx.stroke();
      const value = max - ((max - min) / steps) * i;
      ctx.fillText(fmtPrice(value), x1 + fs * 0.4, y);
    }
    ctx.setLineDash([]);

    // ---- date ticks + vertical grid ----------------------------------
    const tickCount = clamp(Math.floor((x1 - x0) / (fs * 7.2)), 3, 12);
    const tickStep = Math.max(1, Math.floor(visibleBars.length / tickCount));
    ctx.strokeStyle = chartTheme.gridSoft;
    ctx.setLineDash([1, 5]);
    for (let i = visibleBars.length - 1; i >= 0; i -= tickStep) {
      const x = Math.round(cx(i)) + 0.5;
      if (x < x0 || x > x1) continue;
      ctx.beginPath();
      ctx.moveTo(x, priceTop);
      ctx.lineTo(x, priceBottom);
      ctx.moveTo(x, subTop);
      ctx.lineTo(x, subBottom);
      ctx.stroke();
    }
    ctx.setLineDash([]);
    ctx.fillStyle = chartTheme.axis;
    ctx.textAlign = 'center';
    for (let i = visibleBars.length - 1; i >= 0; i -= tickStep) {
      const x = cx(i);
      if (x < x0 + fs || x > x1 - fs) continue;
      ctx.fillText(fmtBarTs(visibleBars[i].ts, isIntraday), x, height - dateH / 2);
    }

    // ---- candles ------------------------------------------------------
    for (let i = 0; i < visibleBars.length; i++) {
      const bar = visibleBars[i];
      const up = bar.close >= bar.open;
      const color = up ? upColor : downColor;
      const x = Math.round(cx(i)) + 0.5;
      ctx.strokeStyle = color;
      ctx.fillStyle = color;
      ctx.lineWidth = Math.max(1, Math.min(1.6, barSpace * 0.12));
      ctx.beginPath();
      ctx.moveTo(x, priceY(bar.high));
      ctx.lineTo(x, priceY(bar.low));
      ctx.stroke();
      const yOpen = priceY(bar.open);
      const yClose = priceY(bar.close);
      const top = Math.min(yOpen, yClose);
      const h = Math.max(1, Math.abs(yClose - yOpen));
      ctx.fillRect(Math.round(cx(i) - bodyW / 2), top, Math.max(1, Math.round(bodyW)), h);
    }

    // ---- overlays -----------------------------------------------------
    const drawLine = (
      key: keyof IndicatorRow,
      color: string,
      widthPx: number,
      area: 'price' | 'sub' = 'price',
      dash: number[] = [],
    ) => {
      const map = area === 'price' ? priceY : subY;
      ctx.strokeStyle = color;
      ctx.lineWidth = widthPx;
      ctx.setLineDash(dash);
      ctx.beginPath();
      let started = false;
      for (let i = 0; i < visibleBars.length; i++) {
        const raw = visibleBars[i][key];
        if (!isNum(raw)) {
          started = false;
          continue;
        }
        const x = cx(i);
        const y = map(raw);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      }
      ctx.stroke();
      ctx.setLineDash([]);
    };

    if (series.length > 0) {
      for (const s of series) {
        drawLine(s.key, s.color, 1.25, 'price', overlay === 'BOLL' && s.label !== 'MID' ? [3, 3] : []);
      }
    }
    if (isIntraday && showVwap) {
      drawLine('vwap', chartTheme.vwap, 1.55, 'price', []);
    }

    // ---- optional major news event markers (P0 accented, P1 neutral high-contrast) --
    if (eventBarMap.size > 0) {
      eventBarMap.forEach((day, idx) => {
        const bar = visibleBars[idx];
        if (!bar) return;
        const x = cx(idx);
        const y = clamp(priceY(bar.low) + fs * 0.62, priceTop + fs * 0.45, priceBottom - fs * 0.35);
        const isP0 = day.highest_importance === 'P0';
        ctx.save();
        ctx.fillStyle = isP0 ? chartTheme.predLine : chartTheme.axis;
        ctx.strokeStyle = chartTheme.bg;
        ctx.lineWidth = 1.4;
        ctx.beginPath();
        ctx.arc(x, y, isP0 ? 4.2 : 3.2, 0, Math.PI * 2);
        ctx.fill();
        ctx.stroke();
        if (isP0) {
          ctx.strokeStyle = chartTheme.predLine;
          ctx.lineWidth = 1;
          ctx.globalAlpha = 0.45;
          ctx.beginPath();
          ctx.arc(x, y, 7.2, 0, Math.PI * 2);
          ctx.stroke();
        }
        ctx.restore();
      });
    }

    // ---- right-side prediction fan bands (80% / 95% calibrated confidence cone) --
    if (activePrediction && fanSteps.length > 0 && lastStep && projSlots > 0) {
      const anchorX = cx(visibleBars.length - 1);
      const yAnchor = priceY(anchorClose);
      const stepCount = fanSteps.length;
      const stepX = (idx: number) =>
        Math.min(
          x1 - fs * 0.35,
          cx(visibleBars.length - 1 + ((idx + 1) / stepCount) * projSlots),
        );
      const targetX = stepX(stepCount - 1);
      const yTarget = priceY(lastStep.pointClose);

      ctx.save();
      // 95% outer calibrated confidence band
      ctx.fillStyle = chartTheme.predBand95;
      ctx.beginPath();
      ctx.moveTo(anchorX, yAnchor);
      for (let i = 0; i < stepCount; i++) {
        ctx.lineTo(stepX(i), priceY(fanSteps[i].up95));
      }
      for (let i = stepCount - 1; i >= 0; i--) {
        ctx.lineTo(stepX(i), priceY(fanSteps[i].lo95));
      }
      ctx.closePath();
      ctx.fill();

      // 80% inner calibrated confidence band
      ctx.fillStyle = chartTheme.predBand80;
      ctx.beginPath();
      ctx.moveTo(anchorX, yAnchor);
      for (let i = 0; i < stepCount; i++) {
        ctx.lineTo(stepX(i), priceY(fanSteps[i].up80));
      }
      for (let i = stepCount - 1; i >= 0; i--) {
        ctx.lineTo(stepX(i), priceY(fanSteps[i].lo80));
      }
      ctx.closePath();
      ctx.fill();

      // Central predicted trajectory
      ctx.strokeStyle = chartTheme.predLine;
      ctx.lineWidth = 1.65;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(anchorX, yAnchor);
      for (let i = 0; i < stepCount; i++) {
        ctx.lineTo(stepX(i), priceY(fanSteps[i].pointClose));
      }
      ctx.stroke();
      ctx.setLineDash([]);

      // For 1D next-bar forecast, render vertical 95%/80% range whisker at targetX for razor-sharp readability
      if (stepCount === 1 && fanSteps[0]) {
        const yUp95 = priceY(fanSteps[0].up95);
        const yLo95 = priceY(fanSteps[0].lo95);
        const yUp80 = priceY(fanSteps[0].up80);
        const yLo80 = priceY(fanSteps[0].lo80);
        ctx.strokeStyle = chartTheme.predLine;
        ctx.globalAlpha = 0.42;
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        ctx.moveTo(targetX, yUp95);
        ctx.lineTo(targetX, yLo95);
        ctx.stroke();
        ctx.globalAlpha = 0.85;
        ctx.lineWidth = 2.2;
        ctx.beginPath();
        ctx.moveTo(targetX, yUp80);
        ctx.lineTo(targetX, yLo80);
        ctx.stroke();
        ctx.globalAlpha = 1;
      }

      // Target node & research reference callout
      ctx.fillStyle = chartTheme.predLine;
      ctx.beginPath();
      ctx.arc(targetX, yTarget, 2.8, 0, Math.PI * 2);
      ctx.fill();

      ctx.font = '600 ' + (fs * 0.58).toFixed(1) + 'px ' + chartTheme.fontMono;
      ctx.fillStyle = chartTheme.predLabel;
      ctx.textAlign = 'right';
      const labelY = clamp(yTarget - fs * 0.65, priceTop + fs * 0.65, priceBottom - fs * 0.65);
      const modelTag = activePrediction.model_family
        ? `${activePrediction.model_family.toUpperCase()} · `
        : '';
      ctx.fillText(
        modelTag +
          t('chart.predCallout', {
            horizon: activePrediction.horizon,
            target: fmtPrice(lastStep.pointClose),
          }),
        targetX,
        labelY,
      );
      ctx.restore();
    }

    // ---- sub chart ----------------------------------------------------
    ctx.strokeStyle = chartTheme.grid;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(x0, Math.round(subBottom) + 0.5);
    ctx.lineTo(x1, Math.round(subBottom) + 0.5);
    ctx.stroke();

    if (sub === 'VOL') {
      for (let i = 0; i < visibleBars.length; i++) {
        const bar = visibleBars[i];
        const up = bar.close >= bar.open;
        const y = subY(bar.volume);
        ctx.fillStyle = up ? upColor : downColor;
        ctx.globalAlpha = chartTheme.volAlpha;
        ctx.fillRect(Math.round(cx(i) - bodyW / 2), y, Math.max(1, Math.round(bodyW)), Math.max(1, subBottom - y));
        ctx.globalAlpha = 1;
      }
      ctx.fillStyle = chartTheme.axis;
      ctx.textAlign = 'left';
      ctx.fillText(fmtVolume(subMax), x1 + fs * 0.4, subTop + fs * 0.4);
    } else if (sub === 'MACD') {
      const zero = subY(0);
      ctx.strokeStyle = chartTheme.grid;
      ctx.setLineDash([2, 3]);
      ctx.beginPath();
      ctx.moveTo(x0, Math.round(zero) + 0.5);
      ctx.lineTo(x1, Math.round(zero) + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);
      for (let i = 0; i < visibleBars.length; i++) {
        const hist = visibleBars[i].macd_hist;
        if (!isNum(hist)) continue;
        const y = subY(hist);
        ctx.fillStyle = hist >= 0 ? upColor : downColor;
        ctx.globalAlpha = chartTheme.volAlpha;
        ctx.fillRect(Math.round(cx(i) - bodyW / 2), Math.min(y, zero), Math.max(1, Math.round(bodyW)), Math.max(1, Math.abs(zero - y)));
        ctx.globalAlpha = 1;
      }
      drawLine('macd_dif', chartTheme.ma5, 1.2, 'sub');
      drawLine('macd_dea', chartTheme.ma10, 1.2, 'sub');
    } else if (sub === 'RSI') {
      for (const level of [20, 80]) {
        const y = Math.round(subY(level)) + 0.5;
        ctx.strokeStyle = chartTheme.grid;
        ctx.setLineDash([2, 3]);
        ctx.beginPath();
        ctx.moveTo(x0, y);
        ctx.lineTo(x1, y);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = chartTheme.axis;
        ctx.textAlign = 'left';
        ctx.fillText(String(level), x1 + fs * 0.4, y);
      }
      drawLine('rsi_6', chartTheme.ma5, 1.2, 'sub');
      drawLine('rsi_12', chartTheme.ma20, 1.2, 'sub');
      drawLine('rsi_24', chartTheme.ma60, 1.2, 'sub');
    } else if (sub === 'KDJ') {
      for (const level of [20, 80]) {
        const y = Math.round(subY(level)) + 0.5;
        ctx.strokeStyle = chartTheme.grid;
        ctx.setLineDash([2, 3]);
        ctx.beginPath();
        ctx.moveTo(x0, y);
        ctx.lineTo(x1, y);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      drawLine('kdj_k', chartTheme.ma5, 1.2, 'sub');
      drawLine('kdj_d', chartTheme.ma20, 1.2, 'sub');
      drawLine('kdj_j', chartTheme.ma10, 1.2, 'sub');
    } else {
      drawLine('atr_14', chartTheme.ma60, 1.3, 'sub');
      ctx.fillStyle = chartTheme.axis;
      ctx.textAlign = 'left';
      ctx.fillText(fmtPrice(subMax), x1 + fs * 0.4, subTop + fs * 0.4);
    }

    // ---- last close marker -------------------------------------------
    const last = visibleBars[visibleBars.length - 1];
    if (!hoverBar) {
      const y = priceY(last.close);
      ctx.strokeStyle = upColor;
      ctx.globalAlpha = 0.28;
      ctx.setLineDash([3, 4]);
      ctx.beginPath();
      ctx.moveTo(x0, Math.round(y) + 0.5);
      ctx.lineTo(x1, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.globalAlpha = 1;
      const tag = fmtPrice(last.close);
      const color = last.close >= last.open ? upColor : downColor;
      ctx.font = '600 ' + (fs * 0.64).toFixed(1) + 'px ' + chartTheme.fontMono;
      const tw = ctx.measureText(tag).width + fs * 0.55;
      const th = fs * 0.98;
      ctx.fillStyle = color;
      ctx.beginPath();
      ctx.roundRect(x1 + 3, y - th / 2, Math.min(tw, axisW - 4), th, 2);
      ctx.fill();
      ctx.fillStyle = chartTheme.lastTagInk;
      ctx.textAlign = 'left';
      ctx.fillText(tag, x1 + 3 + fs * 0.28, y + 0.5);
    }

    // ---- crosshair ----------------------------------------------------
    if (hoverBar && cursor) {
      const x = Math.round(cx(hoverIndex as number)) + 0.5;
      ctx.strokeStyle = chartTheme.crosshair;
      ctx.lineWidth = 1;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(x, plotTop);
      ctx.lineTo(x, plotBottom);
      ctx.stroke();

      const inPrice = cursor.y <= priceBottom;
      const yLine = inPrice ? cursor.y : clamp(cursor.y, subTop, subBottom);
      ctx.beginPath();
      ctx.moveTo(x0, Math.round(yLine) + 0.5);
      ctx.lineTo(x1, Math.round(yLine) + 0.5);
      ctx.stroke();
      ctx.setLineDash([]);

      // axis value tag
      let tagText = '';
      if (inPrice) {
        tagText = fmtPrice(max - ((yLine - priceTop) / priceH) * (max - min));
      } else {
        tagText = fmtPrice(subMin + ((subBottom - yLine) / subH) * (subMax - subMin));
      }
      ctx.font = '500 ' + (fs * 0.64).toFixed(1) + 'px ' + chartTheme.fontMono;
      const tw = Math.min(ctx.measureText(tagText).width + fs * 0.55, axisW - 4);
      const th = fs * 0.98;
      ctx.fillStyle = chartTheme.tooltipBg;
      ctx.beginPath();
      ctx.roundRect(x1 + 3, yLine - th / 2, tw, th, 2);
      ctx.fill();
      ctx.fillStyle = chartTheme.tooltipInk;
      ctx.textAlign = 'left';
      ctx.fillText(tagText, x1 + 3 + fs * 0.28, yLine + 0.5);

      // date tag
      const dtext = fmtBarTs(hoverBar.ts, false);
      const dw = ctx.measureText(dtext).width + fs * 0.7;
      const dx = clamp(x - dw / 2, x0, x1 - dw);
      ctx.fillStyle = chartTheme.tooltipBg;
      ctx.beginPath();
      ctx.roundRect(dx, height - dateH + 1, dw, dateH - 3, 2);
      ctx.fill();
      ctx.fillStyle = chartTheme.tooltipInk;
      ctx.textAlign = 'center';
      ctx.fillText(dtext, dx + dw / 2, height - dateH / 2);
    }
  }, [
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
    hoverBar,
    hoverIndex,
    cursor,
    isLoading,
    isIntraday,
    showVwap,
    eventBarMap,
    fmtBarTs,
    t,
  ]);

  useEffect(() => {
    render();
  }, [render]);

  // Redraw when the display profile changes (window resize, browser zoom, DPR move).
  useEffect(() => {
    let frame = 0;
    const schedule = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(render);
    };
    window.addEventListener('resize', schedule);
    const mq = window.matchMedia('(resolution: ' + (window.devicePixelRatio || 1) + 'dppx)');
    const onDpr = () => {
      schedule();
    };
    try {
      mq.addEventListener('change', onDpr);
    } catch {
      mq.addListener(onDpr);
    }
    return () => {
      window.removeEventListener('resize', schedule);
      cancelAnimationFrame(frame);
      try {
        mq.removeEventListener('change', onDpr);
      } catch {
        mq.removeListener(onDpr);
      }
    };
  }, [render]);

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
    const fs = parseFloat(getComputedStyle(document.documentElement).fontSize) || 14;
    const axisW = Math.max(46, fs * 3.55);
    const x0 = fs * 0.35;
    const x1 = rect.width - axisW;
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
    setCursor({ x: hit.x, y: hit.y });
    setHoverIndex(hit.index);
    if (dragRef.current.active) {
      const fs = parseFloat(getComputedStyle(document.documentElement).fontSize) || 14;
      const rect = canvasRef.current?.getBoundingClientRect();
      if (!rect) return;
      const axisW = Math.max(46, fs * 3.55);
      const x0 = fs * 0.35;
      const x1 = rect.width - axisW;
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
      return [{ label: 'VOL', color: chartTheme.axis, value: fmtVolume(bar.volume) }];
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

  // Vertical placement of the sub legend mirrors the canvas geometry above.
  const fs = parseFloat(getComputedStyle(document.documentElement).fontSize) || 14;
  const geoDateH = fs * 1.2;
  const geoPlotH = size.height - geoDateH - fs * 1.3;
  const geoSubH = clamp(geoPlotH * 0.25, fs * 2.4, geoPlotH * 0.4);
  const subLegendTop = size.height - geoDateH - geoSubH + fs * 0.18;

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
  const showChartSlowProgress = useDelayedLoading(isLoading || isFetchingIntraday, 250, 280);
  const heroChange = quote?.change ?? null;
  const heroPct = quote?.pct_change ?? null;
  const upIsRed = colorScheme === 'CN';
  const dir = tone(heroChange);
  const deltaTone =
    dir === 'flat' ? 'flat' : dir === 'up' ? (upIsRed ? 'up' : 'down') : upIsRed ? 'down' : 'up';

  const displaySecName = formatSecurityDisplayName(symbol, security?.name, security?.en_name);
  const heroCurrency = quote?.currency ?? security?.currency ?? 'CNY';
  const fxConversions = computeFxConversions(heroPrice, heroCurrency, fxRates ?? null);
  const heroDateText =
    isIntraday && bars.length > 0
      ? fmtBarTs(bars[bars.length - 1].ts, false)
      : quote?.ts || bars[bars.length - 1]?.ts
        ? fmtDate(quote?.ts ?? bars[bars.length - 1]?.ts)
        : t('chart.noDatesYet');

  return (
    <section className="moss-card" aria-label={t('chart.aria')}>
      <div className="moss-hero-head">
        <div className="flex min-w-0 flex-col">
          <div className="moss-hero-eyebrow" data-testid="chart-hero-symbol-row">
            <span className="moss-hero-dot" />
            <span className="num text-[0.78rem] font-semibold text-[var(--ink)]">{symbol}</span>
            {displaySecName && (
              <span className="truncate text-[0.76rem] font-medium text-[var(--ink-soft)]">
                {displaySecName}
              </span>
            )}
            <button
              type="button"
              className="star-btn"
              data-testid="chart-watchlist-star"
              data-starred={isWatchlisted}
              disabled={watchlistBusy || !symbol}
              onClick={() => onToggleWatchlist(symbol)}
              title={isWatchlisted ? t('wl.removeStarTitle') : t('wl.addStarTitle')}
              aria-label={isWatchlisted ? t('wl.removeStarTitle') : t('wl.addStarTitle')}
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
            <span className="eyebrow">· {heroDateText}</span>
            {qualityStatus === 'PASS' && (
              <span className="moss-pill moss-pill--lime h-[1.15rem] px-1.5 text-[0.55rem]">
                PASS
              </span>
            )}
          </div>
          <div className="moss-hero-price-row">
            <span className="fx-hover-wrap" tabIndex={0}>
              <span className="hero-num hero-num--lg text-[var(--ink)]">
                {heroPrice === null ? '—' : fmtPrice(heroPrice)}
              </span>
              <span
                className="fx-hover-badge num text-[0.72rem] text-[var(--ink-faint)]"
                data-testid="chart-currency-badge"
              >
                {heroCurrency}
              </span>
              {heroPrice !== null && fxConversions.length > 0 && fxRates && (
                <div className="fx-popover" role="tooltip" data-testid="fx-conversion-popover">
                  <div className="mb-1 flex items-center justify-between gap-2 text-[0.62rem] font-semibold text-[var(--accent)]">
                    <span>{t('chart.fxPopoverTitle')}</span>
                    <span className="num text-[0.58rem] text-[var(--ink-faint)]">{heroCurrency}</span>
                  </div>
                  {fxConversions.map((row) => (
                    <div className="tip-row py-0.5" key={row.targetCurrency}>
                      <span className="tip-row__k">
                        ≈ {row.targetCurrency} ({row.symbol})
                      </span>
                      <span className="tip-row__v">
                        {row.symbol}
                        {fmtPrice(row.convertedValue)}
                      </span>
                    </div>
                  ))}
                  <div className="tip-sep my-1" />
                  <div className="text-[0.58rem] text-[var(--ink-faint)]">
                    {fxConversions.map((r) => r.unitRateText).join(' · ')}
                  </div>
                  <div className="mt-0.5 text-[0.57rem] text-[var(--ink-faint)]">
                    {t('chart.fxUpdatedAt', {
                      source: fxRates.source,
                      time: fxRates.as_of.slice(0, 16).replace('T', ' '),
                    })}
                  </div>
                  <div className="mt-0.5 text-[0.56rem] text-[var(--ink-faint)]">
                    {t('chart.fxDisclaimer')}
                  </div>
                </div>
              )}
            </span>
            {heroPrice !== null && heroPct !== null && (
              <span className={'delta delta--' + deltaTone}>
                <span>{fmtSigned(heroChange)}</span>
                <span>{fmtPct(heroPct)}</span>
              </span>
            )}
          </div>
        </div>

        <div className="flex flex-col items-end gap-1.5">
          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <div
              className="seg seg--compact"
              role="group"
              aria-label={t('chart.tfGroup')}
              data-testid="chart-timeframe-group"
            >
              {TIMEFRAME_IDS.map((tf) => (
                <button
                  type="button"
                  key={tf}
                  className="seg__item"
                  data-active={timeframe === tf}
                  onClick={() => {
                    setIntradayMenuOpen(false);
                    onTimeframeChange(tf);
                  }}
                >
                  {t(`chart.tf.${tf}`)}
                </button>
              ))}
              <div className="intraday-menu-wrap" ref={intradayMenuRef}>
                <button
                  type="button"
                  className="seg__item intraday-trigger"
                  data-testid="chart-intraday-btn"
                  data-active={isIntraday}
                  aria-haspopup="menu"
                  aria-expanded={intradayMenuOpen}
                  title={t('chart.intradayBtnTitle')}
                  onClick={() => setIntradayMenuOpen((prev) => !prev)}
                >
                  <span>{isIntraday ? timeframe : t('chart.intradayBtnLabel')}</span>
                  <ChevronDown size={10} />
                </button>
                {intradayMenuOpen && (
                  <div
                    className="intraday-popover"
                    role="menu"
                    aria-label={t('chart.intradayMenuAria')}
                    data-testid="chart-intraday-menu"
                  >
                    {INTRADAY_TIMEFRAMES.map((itf) => (
                      <button
                        type="button"
                        key={itf}
                        role="menuitemradio"
                        aria-checked={timeframe === itf}
                        data-testid={`chart-intraday-opt-${itf}`}
                        className="intraday-menu-item"
                        data-active={timeframe === itf}
                        onClick={() => {
                          setIntradayMenuOpen(false);
                          onTimeframeChange(itf);
                        }}
                      >
                        <span>{t(`chart.tf.${itf}`)}</span>
                        <span className="text-[0.58rem] opacity-75">{itf}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            </div>

            {isIntraday && (
              <div className="flex items-center gap-1">
                <button
                  type="button"
                  className="moss-pill h-[1.48rem] px-2 text-[0.6rem]"
                  data-testid="chart-vwap-toggle"
                  data-active={showVwap}
                  aria-pressed={showVwap}
                  title={t('chart.vwapTitle')}
                  onClick={() => setShowVwap((v) => !v)}
                >
                  {t('chart.vwapToggle')}
                </button>
                {onFetchIntraday && (
                  <button
                    type="button"
                    className="icon-btn"
                    data-testid="chart-intraday-refresh"
                    disabled={isFetchingIntraday}
                    title={t('chart.refreshIntradayTitle', { tf: timeframe })}
                    aria-label={t('chart.refreshIntradayTitle', { tf: timeframe })}
                    onClick={onFetchIntraday}
                  >
                    <RefreshCw size={12} className={isFetchingIntraday ? 'spin' : undefined} />
                  </button>
                )}
              </div>
            )}

            <div
              className="seg seg--compact"
              role="group"
              aria-label={t('chart.adjGroup')}
              data-testid="chart-adjust-group"
            >
              {ADJUST_IDS.map((adj) => (
                <button
                  type="button"
                  key={adj}
                  className="seg__item"
                  data-active={adjType === adj}
                  onClick={() => onAdjTypeChange(adj)}
                >
                  {t(`chart.adj.${adj}`)}
                </button>
              ))}
            </div>

            <div className="flex items-center gap-0.5">
              <button
                type="button"
                className="icon-btn"
                onClick={() => zoom(-12)}
                title={t('chart.zoomInTitle')}
                aria-label={t('chart.zoomInAria')}
              >
                <ZoomIn size={13} />
              </button>
              <button
                type="button"
                className="icon-btn"
                onClick={() => zoom(12)}
                title={t('chart.zoomOutTitle')}
                aria-label={t('chart.zoomOutAria')}
              >
                <ZoomOut size={13} />
              </button>
              <button
                type="button"
                className="icon-btn"
                onClick={resetView}
                title={t('chart.resetTitle')}
                aria-label={t('chart.resetAria')}
              >
                <RotateCcw size={13} />
              </button>
            </div>

            <button
              type="button"
              className="btn btn--ghost h-[1.55rem] px-2 text-[0.63rem] whitespace-nowrap shrink-0"
              disabled={bars.length === 0}
              onClick={() => exportBarsIndicatorsToCsv(symbol, timeframe, adjType, bars)}
              title={t('chart.csvTitle')}
              aria-label={t('chart.csvAria')}
            >
              <Download size={11} />
              <span>{t('chart.csvBtn')}</span>
            </button>

            <button
              type="button"
              className="moss-pill h-[1.55rem] px-2 text-[0.62rem] whitespace-nowrap shrink-0"
              data-testid="chart-events-toggle"
              data-active={showNewsEvents}
              aria-pressed={showNewsEvents}
              title={t('chart.eventsTitle')}
              onClick={() => setShowNewsEvents((prev) => !prev)}
            >
              <Newspaper size={11} style={showNewsEvents ? { color: 'var(--accent)' } : undefined} />
              <span>{t('chart.eventsToggle')}</span>
              {showNewsEvents && eventDays.length > 0 && (
                <span className="font-mono text-[0.58rem] text-[var(--accent)] num">
                  {eventDays.reduce((acc, d) => acc + d.event_count, 0)}
                </span>
              )}
            </button>
          </div>

          <div className="flex flex-wrap items-center justify-end gap-1.5">
            <div className="seg seg--compact" role="group" aria-label={t('chart.overlayGroup')}>
              {OVERLAY_IDS.map((oid) => (
                <button
                  type="button"
                  key={oid}
                  className="seg__item"
                  data-active={overlay === oid}
                  onClick={() => setOverlay(oid)}
                >
                  {oid === 'NONE' ? t('chart.overlayNone') : oid}
                </button>
              ))}
            </div>

            <div className="seg seg--compact" role="group" aria-label={t('chart.subGroup')}>
              {SUB_TABS.map((id) => (
                <button
                  type="button"
                  key={id}
                  className="seg__item"
                  data-active={sub === id}
                  onClick={() => setSub(id)}
                >
                  {id}
                </button>
              ))}
            </div>
          </div>
        </div>
      </div>

      <div className="chart-stage" ref={stageRef}>
        <div className="chart-canvas-wrap" ref={wrapRef} style={{ position: 'absolute', inset: 0 }}>
          <canvas
            ref={canvasRef}
            className="chart-canvas"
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
                    <span className="mr-2 text-[0.62rem] text-[var(--ink-faint)]">
                      {t('chart.eventsLoading')}
                    </span>
                  ) : eventDays.length > 0 ? (
                    <button
                      type="button"
                      data-testid="chart-events-count-chip"
                      className="moss-pill mr-2 h-[1.25rem] px-2 text-[0.58rem] whitespace-nowrap"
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
                      <span style={{ color: 'var(--accent)' }}>●</span>
                      <span>
                        {`${eventDays[eventDays.length - 1].trade_date} (${eventDays.reduce(
                          (acc, d) => acc + d.event_count,
                          0,
                        )})`}
                      </span>
                    </button>
                  ) : (
                    <span
                      className="mr-2 text-[0.6rem] text-[var(--ink-faint)]"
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
              onOpenProviders={onOpenProviders}
              onQuickDemoPull={onQuickDemoPull}
              onCustomPull={onCustomPull}
              onOpenUpdate={onOpenUpdate}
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
          <div className="chart-tooltip" style={tooltipStyle}>
            <div className="tip-row">
              <span className="tip-row__k">{t('chart.tipDate')}</span>
              <span className="tip-row__v" data-testid="tooltip-ts-val">
                {fmtBarTs(hoverBar.ts, false)}
              </span>
            </div>
            <div className="tip-sep" />
            <div className="tip-row">
              <span className="tip-row__k">{t('chart.tipOpen')}</span>
              <span className="tip-row__v">{fmtPrice(hoverBar.open)}</span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">{t('chart.tipHigh')}</span>
              <span className="tip-row__v">{fmtPrice(hoverBar.high)}</span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">{t('chart.tipLow')}</span>
              <span className="tip-row__v">{fmtPrice(hoverBar.low)}</span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">{t('chart.tipClose')}</span>
              <span
                className="tip-row__v"
                data-testid="tooltip-close-val"
                style={{ color: tooltipValueColor }}
              >
                {fmtPrice(hoverBar.close)}
              </span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">{t('chart.tipChange')}</span>
              <span
                className="tip-row__v"
                data-testid="tooltip-change-val"
                style={{ color: tooltipValueColor }}
              >
                {fmtPct(tooltipChange)}
              </span>
            </div>
            <div className="tip-sep" />
            <div className="tip-row">
              <span className="tip-row__k">{t('chart.tipVolume')}</span>
              <span className="tip-row__v">{fmtVolume(hoverBar.volume)}</span>
            </div>
            {isNum(hoverBar.amount) && (
              <div className="tip-row">
                <span className="tip-row__k">{t('chart.tipAmount')}</span>
                <span className="tip-row__v">{fmtAmount(hoverBar.amount)}</span>
              </div>
            )}
            {isIntraday && showVwap && isNum(hoverBar.vwap) && (
              <div className="tip-row" data-testid="tooltip-vwap-row">
                <span className="tip-row__k">{t('chart.tipVwap')}</span>
                <span className="tip-row__v" data-testid="tooltip-vwap-val">
                  {fmtPrice(hoverBar.vwap)}
                </span>
              </div>
            )}
            {legendItems.map((item) => (
              <div className="tip-row" key={item.label}>
                <span className="tip-row__k">{item.label}</span>
                <span className="tip-row__v">{item.value}</span>
              </div>
            ))}
            {hoverIndex !== null && eventBarMap.get(hoverIndex) && (
              <>
                <div className="tip-sep" />
                <div className="flex flex-col gap-0.5 pt-0.5 text-[0.62rem]">
                  <span className="font-semibold text-[var(--accent)]">
                    {eventBarMap.get(hoverIndex)!.highest_importance} ·{' '}
                    {eventBarMap.get(hoverIndex)!.events[0]?.title.slice(0, 32)}
                  </span>
                </div>
              </>
            )}
          </div>
        )}

        {pinnedEvent && (
          <div
            data-testid="chart-event-popover"
            className="absolute z-20 flex w-[21rem] max-w-[90%] flex-col gap-2 rounded-lg border border-[var(--line-strong)] bg-[var(--surface-elevated)] p-3"
            style={{
              left: clamp(pinnedEvent.x - 160, 10, Math.max(10, size.width - 346)),
              top: clamp(pinnedEvent.y - 110, 28, Math.max(28, size.height - 190)),
              backdropFilter: 'none',
              boxShadow: 'var(--shadow-pop)',
            }}
          >
            <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-1.5">
              <span className="font-mono text-[0.68rem] font-semibold text-[var(--ink)]">
                {t('chart.eventsCardTitle', {
                  date: pinnedEvent.day.trade_date,
                  count: pinnedEvent.day.event_count,
                })}
              </span>
              <button
                type="button"
                className="icon-btn h-5 w-5"
                data-testid="chart-event-popover-close"
                aria-label={t('chart.eventsCloseAria')}
                onClick={() => setPinnedEvent(null)}
              >
                <X size={11} />
              </button>
            </div>
            <div className="flex max-h-[12rem] flex-col gap-2 overflow-y-auto">
              {pinnedEvent.day.events.map((ev) => (
                <div
                  key={ev.news_id}
                  className="flex flex-col gap-1.5 rounded border border-[var(--hairline)] bg-[var(--surface-sunk)] p-2"
                >
                  <div className="flex flex-wrap items-center justify-between gap-1 text-[0.62rem]">
                    <div className="flex items-center gap-1">
                      <span
                        className={`chip ${
                          ev.importance_level === 'P0'
                            ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-semibold'
                            : 'chip--quiet'
                        }`}
                      >
                        {ev.importance_level}
                      </span>
                      <span className="font-mono text-[var(--ink-soft)] num">
                        {Math.round(ev.credibility_score)}/100
                      </span>
                    </div>
                    <span className={`delta ${resolveNewsSentimentDeltaClass(ev.sentiment)}`}>
                      {ev.sentiment === 'bullish'
                        ? t('news.sentBullish')
                        : ev.sentiment === 'bearish'
                          ? t('news.sentBearish')
                          : t('news.sentNeutral')}
                    </span>
                  </div>
                  <div className="text-[0.72rem] font-medium leading-snug text-[var(--ink)]">
                    {ev.title}
                  </div>
                  <div className="flex items-center justify-between gap-2 pt-0.5">
                    <span className="text-[0.6rem] text-[var(--ink-faint)]">{ev.source_name}</span>
                    {onOpenNewsEvent && (
                      <button
                        type="button"
                        data-testid={`chart-event-jump-${ev.news_id}`}
                        className="btn btn--primary h-6 px-2 text-[0.64rem]"
                        onClick={() => {
                          setPinnedEvent(null);
                          onOpenNewsEvent(ev.news_id);
                        }}
                      >
                        {t('chart.eventsJumpBtn')}
                      </button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}
      </div>
      <div className="moss-hero-footer">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span>{t('chart.footerOpen')} <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.open)}</b></span>
          <span>{t('chart.footerHigh')} <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.high)}</b></span>
          <span>{t('chart.footerLow')} <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.low)}</b></span>
          <span>{t('chart.footerPrevClose')} <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.prev_close)}</b></span>
          <span>{t('chart.footerVolume')} <b className="text-[var(--ink)] font-medium">{fmtVolume(quote?.volume)}</b></span>
          <span>{t('chart.footerAmount')} <b className="text-[var(--ink)] font-medium">{fmtAmount(quote?.amount)}</b></span>
        </div>
        <div className="flex items-center gap-3 text-[0.61rem]">
          <span className="inline-flex items-center gap-1.5 text-[var(--ink-soft)]">
            <span className="inline-block h-[2px] w-3 bg-[var(--ink-soft)]" />
            {t('chart.legendActual')}
          </span>
          {prediction && (
            <span
              className="inline-flex items-center gap-1.5 text-[var(--accent)]"
              data-testid="chart-prediction-fan-legend"
            >
              <span className="inline-block h-[2px] w-3 border-t-2 border-dashed border-[var(--accent)]" />
              {prediction.model_family
                ? `${prediction.model_family.toUpperCase()} · `
                : ''}
              {t('chart.legendFan', { horizon: prediction.horizon })} (80%/95%)
            </span>
          )}
          <span className="text-[var(--ink-faint)]">
            {isCached
              ? t('chart.originCached')
              : dataOrigin === 'real_provider'
                ? t('chart.originReal')
                : t('chart.originLocal')}
          </span>
        </div>
      </div>
    </section>
  );
};
