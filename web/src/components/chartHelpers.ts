import type { AdjustType, ColorScheme, IndicatorRow, SubChartIndicator, Timeframe } from '../types';
import { clamp } from '../lib/format';

export type Overlay = 'MA' | 'EMA' | 'BOLL' | 'NONE';
export type MacroTimeframe = '1d' | '1w' | '1M' | '1Q' | '1Y';
export type IntradayTimeframe = '1m' | '5m' | '15m' | '30m' | '60m';

export interface ChartViewportSnapshot {
  visibleCount: number;
  offset: number;
  zoomed: boolean;
}

const CHART_VIEWPORT_CACHE = new Map<string, ChartViewportSnapshot>();
const MAX_VIEWPORT_CACHE = 64;

export function saveChartViewport(key: string, snap: ChartViewportSnapshot): void {
  if (!key) return;
  if (CHART_VIEWPORT_CACHE.has(key)) CHART_VIEWPORT_CACHE.delete(key);
  CHART_VIEWPORT_CACHE.set(key, snap);
  if (CHART_VIEWPORT_CACHE.size > MAX_VIEWPORT_CACHE) {
    const oldestKey = CHART_VIEWPORT_CACHE.keys().next().value;
    if (oldestKey) CHART_VIEWPORT_CACHE.delete(oldestKey);
  }
}

export function readChartViewport(key: string): ChartViewportSnapshot | undefined {
  return CHART_VIEWPORT_CACHE.get(key);
}

export function clearChartViewportCache(): void {
  CHART_VIEWPORT_CACHE.clear();
}

export function readCanvasTypography() {
  if (
    typeof window === 'undefined' ||
    typeof document === 'undefined' ||
    typeof getComputedStyle !== 'function'
  ) {
    return { fs: 15, scaleFactor: 1, axisFontPx: 12, calloutFontPx: 11.5 };
  }
  const styles = getComputedStyle(document.documentElement);
  const fs = parseFloat(styles.fontSize) || 15;
  const scaleFactor = parseFloat(styles.getPropertyValue('--font-scale-factor')) || 1;
  const axisFontPx = Math.max(12 * scaleFactor, fs * 0.76);
  const calloutFontPx = Math.max(11.5 * scaleFactor, fs * 0.72);
  return { fs, scaleFactor, axisFontPx, calloutFontPx };
}

export function getCanvasPlotGeometry(
  width: number,
  height: number,
  fs: number,
  scaleFactor: number,
) {
  const axisW = Math.max(66 * scaleFactor, fs * 4.8);
  const x0 = fs * 0.4;
  const x1 = width - axisW;
  const dateH = Math.max(20 * scaleFactor, fs * 1.4);
  const plotTop = Math.max(24 * scaleFactor, fs * 1.65);
  const plotBottom = height - dateH;
  const gap = Math.max(16 * scaleFactor, fs * 1.15);
  const plotH = plotBottom - plotTop;
  const subH = clamp(plotH * 0.27, fs * 3.4, plotH * 0.42);
  const subHeaderH = Math.max(18 * scaleFactor, fs * 1.25);
  const priceTop = plotTop;
  const priceBottom = plotBottom - subH - gap;
  const subTop = priceBottom + gap;
  const subPlotTop = Math.min(plotBottom - 16, subTop + subHeaderH);
  const subBottom = plotBottom;
  return {
    axisW,
    x0,
    x1,
    dateH,
    plotTop,
    plotBottom,
    gap,
    plotH,
    subH,
    subHeaderH,
    subPlotTop,
    priceTop,
    priceBottom,
    subTop,
    subBottom,
  };
}

export interface ChartThemeTokens {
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
    const up = colorScheme === 'CVD' ? '#4DA6FF' : colorScheme === 'CN' ? '#FF5252' : '#2EE59D';
    const down = colorScheme === 'CVD' ? '#FF9F43' : colorScheme === 'CN' ? '#2EE59D' : '#FF5252';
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
    up: upBase,
    down: downBase,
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

export const SUB_TABS: SubChartIndicator[] = ['VOL', 'MACD', 'RSI', 'KDJ', 'ATR'];
export const TIMEFRAME_IDS: MacroTimeframe[] = ['1d', '1w', '1M', '1Q', '1Y'];
export const INTRADAY_TIMEFRAMES: IntradayTimeframe[] = ['1m', '5m', '15m', '30m', '60m'];
export const ADJUST_IDS: AdjustType[] = ['none', 'qfq', 'hfq'];
export const OVERLAY_IDS: Overlay[] = ['MA', 'EMA', 'BOLL', 'NONE'];

export function isIntradayTimeframe(tf: Timeframe): tf is IntradayTimeframe {
  return tf === '1m' || tf === '5m' || tf === '15m' || tf === '30m' || tf === '60m';
}

export function overlaySeries(
  overlay: Overlay,
  tokens: ChartThemeTokens,
): Array<{ key: keyof IndicatorRow; label: string; color: string }> {
  if (overlay === 'MA') {
    return [
      { key: 'ma_5', label: 'MA5', color: tokens.ma5 },
    ];
  }
  if (overlay === 'EMA') {
    return [
      { key: 'ema_12', label: 'EMA12', color: tokens.ma5 },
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
