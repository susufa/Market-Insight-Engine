import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ZoomIn, ZoomOut, RotateCcw, Loader2, Download } from 'lucide-react';
import type {
  AdjustType,
  ColorScheme,
  IndicatorRow,
  PredictionResult,
  QuoteResponse,
  Security,
  SubChartIndicator,
  ThemeMode,
  Timeframe,
} from '../types';
import { useElementSize } from '../hooks/useDisplay';
import { clamp, fmtAmount, fmtDate, fmtPct, fmtPrice, fmtSigned, fmtVolume, isNum, tone } from '../lib/format';
import { exportBarsIndicatorsToCsv } from '../lib/exportUtils';
import { OnboardingEmptyState } from './OnboardingEmptyState';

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
  hasSecurities: boolean;
  prediction?: PredictionResult | null;
  quote?: QuoteResponse | null;
  security?: Security;
  isCached?: boolean;
  dataOrigin?: string;
  onTimeframeChange: (tf: Timeframe) => void;
  onAdjTypeChange: (adj: AdjustType) => void;
  onColorSchemeChange: (cs: ColorScheme) => void;
  onOpenProviders: () => void;
  onQuickDemoPull: () => void;
  onCustomPull: () => void;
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
  volAlpha: number;
  predLine: string;
  predBand80: string;
  predBand95: string;
  predLabel: string;
  fontMono: string;
}

const DEFAULT_MONO = '"JetBrains Mono","Cascadia Mono","SF Mono",Consolas,ui-monospace,monospace';

function cssVar(styles: CSSStyleDeclaration, name: string, fallback: string): string {
  const val = styles.getPropertyValue(name).trim();
  return val || fallback;
}

export function readChartThemeTokens(colorScheme: ColorScheme): ChartThemeTokens {
  if (typeof window === 'undefined' || typeof document === 'undefined') {
    const up = colorScheme === 'CN' ? '#F25C54' : '#34D399';
    const down = colorScheme === 'CN' ? '#34D399' : '#F25C54';
    return {
      bg: '#121511',
      grid: '#1B2019',
      gridSoft: '#161A14',
      axis: '#687064',
      crosshair: '#7C8577',
      tooltipBg: '#171B15',
      tooltipInk: '#F2F4EF',
      lastTagInk: '#0A0C09',
      up,
      down,
      ma5: '#C8F135',
      ma10: '#7DD3FC',
      ma20: '#E3B341',
      ma60: '#A78BFA',
      boll: '#94B823',
      volAlpha: 0.52,
      predLine: '#C8F135',
      predBand80: 'rgba(200, 241, 53, 0.17)',
      predBand95: 'rgba(200, 241, 53, 0.075)',
      predLabel: '#C8F135',
      fontMono: DEFAULT_MONO,
    };
  }
  const styles = getComputedStyle(document.documentElement);
  const upBase = cssVar(styles, '--up', '#F85149');
  const downBase = cssVar(styles, '--down', '#3FB950');
  const volAlphaRaw = parseFloat(styles.getPropertyValue('--chart-vol-alpha'));
  return {
    bg: cssVar(styles, '--chart-bg', '#161B22'),
    grid: cssVar(styles, '--chart-grid', '#222832'),
    gridSoft: cssVar(styles, '--chart-grid-soft', '#1C2129'),
    axis: cssVar(styles, '--chart-axis', '#8B949E'),
    crosshair: cssVar(styles, '--chart-crosshair', '#8B949E'),
    tooltipBg: cssVar(styles, '--chart-tooltip-bg', '#2D333B'),
    tooltipInk: cssVar(styles, '--chart-tooltip-ink', '#F0F6FC'),
    lastTagInk: cssVar(styles, '--chart-last-tag-ink', '#FFFFFF'),
    up: colorScheme === 'CN' ? upBase : downBase,
    down: colorScheme === 'CN' ? downBase : upBase,
    ma5: cssVar(styles, '--chart-ma5', '#58A6FF'),
    ma10: cssVar(styles, '--chart-ma10', '#F78166'),
    ma20: cssVar(styles, '--chart-ma20', '#E3B341'),
    ma60: cssVar(styles, '--chart-ma60', '#BC8CFF'),
    boll: cssVar(styles, '--chart-boll', '#E3B341'),
    volAlpha: Number.isFinite(volAlphaRaw) ? clamp(volAlphaRaw, 0.2, 1) : 0.62,
    predLine: cssVar(styles, '--chart-pred-line', '#58A6FF'),
    predBand80: cssVar(styles, '--chart-pred-band-80', 'rgba(56, 139, 253, 0.22)'),
    predBand95: cssVar(styles, '--chart-pred-band-95', 'rgba(56, 139, 253, 0.1)'),
    predLabel: cssVar(styles, '--chart-pred-label', '#79C0FF'),
    fontMono: cssVar(styles, '--font-mono', DEFAULT_MONO),
  };
}

const SUB_TABS: SubChartIndicator[] = ['VOL', 'MACD', 'RSI', 'KDJ', 'ATR'];

const _TIMEFRAMES: Array<{ id: Timeframe; label: string }> = [
  { id: '1d', label: '日' },
  { id: '1w', label: '周' },
  { id: '1M', label: '月' },
  { id: '1Q', label: '季' },
  { id: '1Y', label: '年' },
];

const _ADJUSTS: Array<{ id: AdjustType; label: string }> = [
  { id: 'none', label: '不复权' },
  { id: 'qfq', label: '前复权' },
  { id: 'hfq', label: '后复权' },
];

const OVERLAYS: Array<{ id: Overlay; label: string }> = [
  { id: 'MA', label: 'MA' },
  { id: 'EMA', label: 'EMA' },
  { id: 'BOLL', label: 'BOLL' },
  { id: 'NONE', label: '无' },
];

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

void _TIMEFRAMES; void _ADJUSTS;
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
  hasSecurities,
  prediction,
  quote,
  security,
  isCached,
  dataOrigin,
  onTimeframeChange: _onTimeframeChange,
  onAdjTypeChange: _onAdjTypeChange,
  onColorSchemeChange: _onColorSchemeChange,
  onOpenProviders,
  onQuickDemoPull,
  onCustomPull,
}) => {
  const { ref: stageRef, size } = useElementSize<HTMLDivElement>();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);

  const [overlay, setOverlay] = useState<Overlay>('MA');
  const [sub, setSub] = useState<SubChartIndicator>('VOL');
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
  void _onTimeframeChange; void _onAdjTypeChange; void _onColorSchemeChange;
  const upColor = chartTheme.up;
  const downColor = chartTheme.down;

  const total = bars.length;
  const count = clamp(visibleCount, 15, Math.max(15, total));
  const maxOffset = Math.max(0, total - count);
  const safeOffset = clamp(offset, 0, maxOffset);
  const end = Math.max(0, total - safeOffset);
  const start = Math.max(0, end - count);

  const visibleBars = useMemo(() => bars.slice(start, end), [bars, start, end]);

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
    prediction &&
    prediction.symbol.toUpperCase() === symbol.toUpperCase() &&
    visibleBars.length > 0 &&
    safeOffset === 0
      ? prediction
      : null;
  const projSlots = activePrediction ? clamp(activePrediction.horizon, 5, 14) : 0;
  const totalSlots = visibleBars.length + projSlots;
  const rangeLabel =
    span > 0 ? fmtDate(visibleBars[0].ts) + ' → ' + fmtDate(visibleBars[span - 1].ts) : '—';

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
    }
    const anchorClose = visibleBars[visibleBars.length - 1].close;
    const predProjection = activePrediction
      ? {
          targetClose: anchorClose * (1 + activePrediction.point_estimate),
          up80: anchorClose * (1 + activePrediction.upper_bound),
          lo80: anchorClose * (1 + activePrediction.lower_bound),
          up95:
            anchorClose *
            (1 + (activePrediction.upper_bound_95 ?? activePrediction.upper_bound * 1.45)),
          lo95:
            anchorClose *
            (1 + (activePrediction.lower_bound_95 ?? activePrediction.lower_bound * 1.45)),
        }
      : null;
    if (predProjection) {
      min = Math.min(min, predProjection.lo95, predProjection.lo80, predProjection.targetClose);
      max = Math.max(max, predProjection.up95, predProjection.up80, predProjection.targetClose);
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
      ctx.fillText(fmtDate(visibleBars[i].ts), x, height - dateH / 2);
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

    // ---- right-side prediction fan bands (80% / 95% confidence cone) --
    if (activePrediction && predProjection && projSlots > 0) {
      const anchorX = cx(visibleBars.length - 1);
      const targetX = Math.min(x1 - fs * 0.35, cx(visibleBars.length - 1 + projSlots));
      const yAnchor = priceY(anchorClose);
      const yTarget = priceY(predProjection.targetClose);
      const yUp80 = priceY(predProjection.up80);
      const yLo80 = priceY(predProjection.lo80);
      const yUp95 = priceY(predProjection.up95);
      const yLo95 = priceY(predProjection.lo95);

      ctx.save();
      // 95% confidence band
      ctx.fillStyle = chartTheme.predBand95;
      ctx.beginPath();
      ctx.moveTo(anchorX, yAnchor);
      ctx.lineTo(targetX, yUp95);
      ctx.lineTo(targetX, yLo95);
      ctx.closePath();
      ctx.fill();

      // 80% confidence band
      ctx.fillStyle = chartTheme.predBand80;
      ctx.beginPath();
      ctx.moveTo(anchorX, yAnchor);
      ctx.lineTo(targetX, yUp80);
      ctx.lineTo(targetX, yLo80);
      ctx.closePath();
      ctx.fill();

      // Central predicted trajectory
      ctx.strokeStyle = chartTheme.predLine;
      ctx.lineWidth = 1.6;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(anchorX, yAnchor);
      ctx.lineTo(targetX, yTarget);
      ctx.stroke();
      ctx.setLineDash([]);

      // Target node & research reference callout
      ctx.fillStyle = chartTheme.predLine;
      ctx.beginPath();
      ctx.arc(targetX, yTarget, 2.8, 0, Math.PI * 2);
      ctx.fill();

      ctx.font = '600 ' + (fs * 0.58).toFixed(1) + 'px ' + chartTheme.fontMono;
      ctx.fillStyle = chartTheme.predLabel;
      ctx.textAlign = 'right';
      const labelY = clamp(yTarget - fs * 0.65, priceTop + fs * 0.65, priceBottom - fs * 0.65);
      ctx.fillText(
        `研究参考 ${activePrediction.horizon}D · ${fmtPrice(predProjection.targetClose)}`,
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
      const dtext = fmtDate(hoverBar.ts);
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
    dragRef.current.active = false;
    try {
      canvasRef.current?.releasePointerCapture(event.pointerId);
    } catch {
      /* pointer already released */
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

  const legendItems = series.map((s) => ({
    label: s.label,
    color: s.color,
    value: legendBar && isNum(legendBar[s.key]) ? fmtPrice(legendBar[s.key] as number) : '—',
  }));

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

  const heroPrice = quote?.last_price ?? (bars.length > 0 ? bars[bars.length - 1].close : null);
  const heroChange = quote?.change ?? null;
  const heroPct = quote?.pct_change ?? null;
  const upIsRed = colorScheme === 'CN';
  const dir = tone(heroChange);
  const deltaTone =
    dir === 'flat' ? 'flat' : dir === 'up' ? (upIsRed ? 'up' : 'down') : upIsRed ? 'down' : 'up';

  return (
    <section className="moss-card" aria-label="主行情图与价格走势">
      <div className="moss-hero-head">
        <div className="flex flex-col">
          <div className="moss-hero-eyebrow">
            <span className="moss-hero-dot" />
            <span className="eyebrow">
              QUOTE · {security?.name ?? symbol} · {fmtDate(quote?.ts ?? bars[bars.length - 1]?.ts)}
            </span>
            {qualityStatus === 'PASS' && (
              <span className="moss-pill moss-pill--lime h-[1.15rem] px-1.5 text-[0.55rem]">
                PASS
              </span>
            )}
          </div>
          <div className="moss-hero-price-row">
            <span className="hero-num hero-num--lg text-[var(--ink)]">
              {heroPrice === null ? '—' : fmtPrice(heroPrice)}
            </span>
            <span className="num text-[0.72rem] text-[var(--ink-faint)]">
              {security?.currency ?? 'CNY'}
            </span>
            {heroPrice !== null && heroPct !== null && (
              <span className={'delta delta--' + deltaTone}>
                <span>{fmtSigned(heroChange)}</span>
                <span>{fmtPct(heroPct)}</span>
              </span>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center justify-end gap-1.5">
          <div className="seg seg--compact" role="group" aria-label="主图叠加">
            {OVERLAYS.map((o) => (
              <button
                type="button"
                key={o.id}
                className="seg__item"
                data-active={overlay === o.id}
                onClick={() => setOverlay(o.id)}
              >
                {o.label}
              </button>
            ))}
          </div>

          <div className="seg seg--compact" role="group" aria-label="副图指标">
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

          <div className="flex items-center gap-0.5">
            <button
              type="button"
              className="icon-btn"
              onClick={() => zoom(-12)}
              title="放大（更少 K 线）"
              aria-label="放大"
            >
              <ZoomIn size={13} />
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={() => zoom(12)}
              title="缩小（更多 K 线）"
              aria-label="缩小"
            >
              <ZoomOut size={13} />
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={resetView}
              title="复位视图"
              aria-label="复位视图"
            >
              <RotateCcw size={13} />
            </button>
          </div>

          <button
            type="button"
            className="btn btn--ghost h-[1.55rem] px-2 text-[0.63rem]"
            disabled={bars.length === 0}
            onClick={() => exportBarsIndicatorsToCsv(symbol, timeframe, adjType, bars)}
            title="导出当前周期 OHLCV 与技术指标 CSV（UTF-8 BOM）"
            aria-label="导出 CSV"
          >
            <Download size={11} />
            <span className="hidden xl:inline">CSV</span>
          </button>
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
          <OnboardingEmptyState
            mode={hasSecurities ? 'single_symbol' : 'cold_start'}
            symbol={symbol}
            qualityStatus={qualityStatus}
            onOpenProviders={onOpenProviders}
            onQuickDemoPull={onQuickDemoPull}
            onCustomPull={onCustomPull}
          />
        )}

        {isLoading && (
          <div className="chart-loading-bar">
            <Loader2 size={11} className="spin text-warm-500" />
            <span className="eyebrow">LOADING · 正在读取本地存储</span>
          </div>
        )}
        {isLoading && <div className="load-bar" />}

        {hoverBar && cursor && tooltipStyle && (
          <div className="chart-tooltip" style={tooltipStyle}>
            <div className="tip-row">
              <span className="tip-row__k">日期</span>
              <span className="tip-row__v">{fmtDate(hoverBar.ts)}</span>
            </div>
            <div className="tip-sep" />
            <div className="tip-row">
              <span className="tip-row__k">开</span>
              <span className="tip-row__v">{fmtPrice(hoverBar.open)}</span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">高</span>
              <span className="tip-row__v">{fmtPrice(hoverBar.high)}</span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">低</span>
              <span className="tip-row__v">{fmtPrice(hoverBar.low)}</span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">收</span>
              <span
                className="tip-row__v"
                style={{ color: hoverBar.close >= hoverBar.open ? upColor : downColor }}
              >
                {fmtPrice(hoverBar.close)}
              </span>
            </div>
            <div className="tip-row">
              <span className="tip-row__k">涨跌</span>
              <span
                className="tip-row__v"
                style={{ color: hoverBar.close >= hoverBar.open ? upColor : downColor }}
              >
                {fmtPct(tooltipChange)}
              </span>
            </div>
            <div className="tip-sep" />
            <div className="tip-row">
              <span className="tip-row__k">成交量</span>
              <span className="tip-row__v">{fmtVolume(hoverBar.volume)}</span>
            </div>
            {isNum(hoverBar.amount) && (
              <div className="tip-row">
                <span className="tip-row__k">成交额</span>
                <span className="tip-row__v">{fmtAmount(hoverBar.amount)}</span>
              </div>
            )}
            {legendItems.map((item) => (
              <div className="tip-row" key={item.label}>
                <span className="tip-row__k">{item.label}</span>
                <span className="tip-row__v">{item.value}</span>
              </div>
            ))}
          </div>
        )}
      </div>
      <div className="moss-hero-footer">
        <div className="flex flex-wrap items-center gap-x-4 gap-y-1">
          <span>今开 <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.open)}</b></span>
          <span>最高 <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.high)}</b></span>
          <span>最低 <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.low)}</b></span>
          <span>昨收 <b className="text-[var(--ink)] font-medium">{fmtPrice(quote?.prev_close)}</b></span>
          <span>成交量 <b className="text-[var(--ink)] font-medium">{fmtVolume(quote?.volume)}</b></span>
          <span>成交额 <b className="text-[var(--ink)] font-medium">{fmtAmount(quote?.amount)}</b></span>
        </div>
        <div className="flex items-center gap-3 text-[0.61rem]">
          <span className="inline-flex items-center gap-1.5 text-[var(--ink-soft)]">
            <span className="inline-block h-[2px] w-3 bg-[var(--ink-soft)]" />
            实际行情
          </span>
          {prediction && (
            <span className="inline-flex items-center gap-1.5 text-[var(--accent)]">
              <span className="inline-block h-[2px] w-3 border-t-2 border-dashed border-[var(--accent)]" />
              {prediction.horizon}D 预测扇形带
            </span>
          )}
          <span className="text-[var(--ink-faint)]">
            {isCached ? 'LRU 缓存' : dataOrigin === 'real_provider' ? '真实行情' : '本地引擎'}
          </span>
        </div>
      </div>
    </section>
  );
};
