import { buildChartFanCoordinates } from '../lib/arenaUtils';
import { clamp, fmtPrice, fmtVolume, isNum } from '../lib/format';
import type { Locale, TranslationKey } from '../i18n/types';
import type {
  IndicatorRow,
  MacroCalendarEventItem,
  MajorNewsEventDay,
  PredictionResult,
} from '../types';
import {
  getCanvasPlotGeometry,
  readCanvasTypography,
  type ChartThemeTokens,
  type Overlay,
} from './chartHelpers';
import type { SubChartIndicator } from '../types';

export interface ChartRenderSeries {
  key: keyof IndicatorRow;
  color: string;
  label: string;
}

export interface ChartFanStep {
  up95: number;
  lo95: number;
  up80: number;
  lo80: number;
  pointClose: number;
}

/** Shared coordinate/scale snapshot computed once per base render and reused by overlay layer. */
export interface ChartLayerContext {
  width: number;
  height: number;
  dpr: number;
  fs: number;
  scaleFactor: number;
  axisFontPx: number;
  calloutFontPx: number;
  axisW: number;
  x0: number;
  x1: number;
  dateH: number;
  plotTop: number;
  plotBottom: number;
  subPlotTop: number;
  priceTop: number;
  priceBottom: number;
  priceH: number;
  subBottom: number;
  subPlotH: number;
  min: number;
  max: number;
  subMin: number;
  subMax: number;
  barSpace: number;
  bodyW: number;
  anchorClose: number;
  fanSteps: ChartFanStep[];
  priceY: (value: number) => number;
  subY: (value: number) => number;
  cx: (index: number) => number;
}

export interface ChartBaseRenderParams {
  canvas: HTMLCanvasElement;
  width: number;
  height: number;
  chartTheme: ChartThemeTokens;
  visibleBars: IndicatorRow[];
  series: ChartRenderSeries[];
  overlay: Overlay;
  sub: SubChartIndicator;
  upColor: string;
  downColor: string;
  activePrediction: PredictionResult | null;
  projSlots: number;
  totalSlots: number;
  isIntraday: boolean;
  showVwap: boolean;
  eventBarMap: Map<number, MajorNewsEventDay>;
  calendarBarMap: Map<number, MacroCalendarEventItem[]>;
  fmtBarTs: (ts: string, shortIntraday: boolean) => string;
  locale: Locale;
  t: (key: TranslationKey, params?: Record<string, string | number>) => string;
}

export interface ChartOverlayRenderParams {
  canvas: HTMLCanvasElement;
  layout: ChartLayerContext | null;
  chartTheme: ChartThemeTokens;
  visibleBars: IndicatorRow[];
  upColor: string;
  downColor: string;
  hoverBar: IndicatorRow | null;
  hoverIndex: number | null;
  cursor: { x: number; y: number } | null;
  fmtBarTs: (ts: string, shortIntraday: boolean) => string;
}

export interface ChartCanvasRenderParams extends ChartBaseRenderParams {
  hoverBar: IndicatorRow | null;
  hoverIndex: number | null;
  cursor: { x: number; y: number } | null;
}

function syncCanvasBackingStore(
  canvas: HTMLCanvasElement,
  width: number,
  height: number,
): { ctx: CanvasRenderingContext2D; dpr: number } | null {
  const dpr = Math.min((typeof window !== 'undefined' ? window.devicePixelRatio : 1) || 1, 2.5);
  const bw = Math.round(width * dpr);
  const bh = Math.round(height * dpr);
  if (canvas.width !== bw || canvas.height !== bh) {
    canvas.width = bw;
    canvas.height = bh;
  }
  const ctx = canvas.getContext('2d');
  if (!ctx) return null;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  return { ctx, dpr };
}

/**
 * Pure static base-layer renderer (background, grid, axes, candles, overlays,
 * markers, prediction fan bands, sub-chart). Returns shared coordinate context
 * consumed by the dynamic overlay layer so crosshair and candles never drift.
 */
export function renderChartBaseCanvas(params: ChartBaseRenderParams): ChartLayerContext | null {
  const {
    canvas,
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
  } = params;

  if (width < 60 || height < 60) return null;

  const backing = syncCanvasBackingStore(canvas, width, height);
  if (!backing) return null;
  const { ctx, dpr } = backing;
  ctx.clearRect(0, 0, width, height);
  ctx.fillStyle = chartTheme.bg;
  ctx.fillRect(0, 0, width, height);

  const { fs, scaleFactor, axisFontPx, calloutFontPx } = readCanvasTypography();
  const {
    axisW,
    x0,
    x1,
    dateH,
    plotTop,
    plotBottom,
    subPlotTop,
    priceTop,
    priceBottom,
    subBottom,
  } = getCanvasPlotGeometry(width, height, fs, scaleFactor);
  const subPlotH = Math.max(16, subBottom - subPlotTop);
  if (plotBottom - plotTop < 50) return null;
  const priceH = priceBottom - priceTop;
  if (priceH < 40) return null;

  const labelPx = axisFontPx.toFixed(1) + 'px ';
  ctx.font = '500 ' + labelPx + chartTheme.fontMono;
  ctx.textBaseline = 'middle';

  if (visibleBars.length === 0) return null;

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
  if (!Number.isFinite(min) || !Number.isFinite(max)) return null;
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
    subBottom - ((clamp(value, subMin, subMax) - subMin) / (subMax - subMin || 1)) * subPlotH;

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
    ctx.moveTo(x, subPlotTop);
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

  // ---- optional major news event markers ----------------------------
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

  // ---- optional macro/earnings calendar diamond markers -------------
  if (calendarBarMap.size > 0) {
    calendarBarMap.forEach((evs, idx) => {
      const bar = visibleBars[idx];
      if (!bar) return;
      const x = cx(idx);
      const y = clamp(priceY(bar.high) - fs * 0.65, priceTop + fs * 0.45, priceBottom - fs * 0.45);
      const isHigh = evs.some((e) => e.importance === 'high');
      const r = isHigh ? 4.4 : 3.4;
      ctx.save();
      ctx.fillStyle = isHigh ? '#38BDF8' : chartTheme.axis;
      ctx.strokeStyle = chartTheme.bg;
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.moveTo(x, y - r);
      ctx.lineTo(x + r, y);
      ctx.lineTo(x, y + r);
      ctx.lineTo(x - r, y);
      ctx.closePath();
      ctx.fill();
      ctx.stroke();
      ctx.restore();
    });
  }

  // ---- right-side prediction fan bands ------------------------------
  if (activePrediction && fanSteps.length > 0 && lastStep && projSlots > 0) {
    const anchorX = cx(visibleBars.length - 1);
    const yAnchor = priceY(anchorClose);
    const stepCount = fanSteps.length;
    const rightClearance = Math.max(22, fs * 1.45);
    const stepX = (idx: number) =>
      Math.min(
        x1 - rightClearance,
        cx(visibleBars.length - 1 + ((idx + 1) / stepCount) * projSlots),
      );
    const targetX = stepX(stepCount - 1);
    const yTarget = priceY(lastStep.pointClose);

    ctx.save();
    ctx.fillStyle = chartTheme.predBand95;
    ctx.beginPath();
    ctx.moveTo(anchorX, yAnchor);
    for (let i = 0; i < stepCount; i++) ctx.lineTo(stepX(i), priceY(fanSteps[i].up95));
    for (let i = stepCount - 1; i >= 0; i--) ctx.lineTo(stepX(i), priceY(fanSteps[i].lo95));
    ctx.closePath();
    ctx.fill();

    ctx.fillStyle = chartTheme.predBand80;
    ctx.beginPath();
    ctx.moveTo(anchorX, yAnchor);
    for (let i = 0; i < stepCount; i++) ctx.lineTo(stepX(i), priceY(fanSteps[i].up80));
    for (let i = stepCount - 1; i >= 0; i--) ctx.lineTo(stepX(i), priceY(fanSteps[i].lo80));
    ctx.closePath();
    ctx.fill();

    ctx.strokeStyle = chartTheme.predLine;
    ctx.lineWidth = 1;
    ctx.globalAlpha = 0.78;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(anchorX, yAnchor);
    for (let i = 0; i < stepCount; i++) ctx.lineTo(stepX(i), priceY(fanSteps[i].up80));
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(anchorX, yAnchor);
    for (let i = 0; i < stepCount; i++) ctx.lineTo(stepX(i), priceY(fanSteps[i].lo80));
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;

    ctx.strokeStyle = chartTheme.predLine;
    ctx.lineWidth = 1.75;
    ctx.setLineDash([4, 3]);
    ctx.beginPath();
    ctx.moveTo(anchorX, yAnchor);
    for (let i = 0; i < stepCount; i++) ctx.lineTo(stepX(i), priceY(fanSteps[i].pointClose));
    ctx.stroke();
    ctx.setLineDash([]);

    if (stepCount === 1 && fanSteps[0]) {
      const yUp95 = priceY(fanSteps[0].up95);
      const yLo95 = priceY(fanSteps[0].lo95);
      const yUp80 = priceY(fanSteps[0].up80);
      const yLo80 = priceY(fanSteps[0].lo80);
      ctx.strokeStyle = chartTheme.predLine;
      ctx.globalAlpha = 0.48;
      ctx.lineWidth = 1.25;
      ctx.beginPath();
      ctx.moveTo(targetX, yUp95);
      ctx.lineTo(targetX, yLo95);
      ctx.stroke();
      ctx.globalAlpha = 0.9;
      ctx.lineWidth = 2.4;
      ctx.beginPath();
      ctx.moveTo(targetX, yUp80);
      ctx.lineTo(targetX, yLo80);
      ctx.stroke();
      ctx.globalAlpha = 1;
    }

    ctx.fillStyle = chartTheme.predLine;
    ctx.beginPath();
    ctx.arc(targetX, yTarget, 3, 0, Math.PI * 2);
    ctx.fill();

    ctx.font = '600 ' + calloutFontPx.toFixed(1) + 'px ' + chartTheme.fontMono;
    ctx.fillStyle = chartTheme.predLabel;
    ctx.textAlign = 'right';
    const modelTag = activePrediction.model_family
      ? `${activePrediction.model_family.toUpperCase()} · `
      : '';
    const calloutText =
      modelTag +
      t('chart.predCallout', {
        horizon: activePrediction.horizon,
        target: fmtPrice(lastStep.pointClose),
      });
    const measuredW = ctx.measureText(calloutText).width;
    const labelX = Math.max(x0 + measuredW + 8, Math.min(targetX, x1 - rightClearance));
    const lastBarHighY = priceY(visibleBars[visibleBars.length - 1].high);
    const aboveY = yTarget - fs * 0.78;
    const belowY = yTarget + fs * 1.05;
    const hitsTop = aboveY < priceTop + fs * 0.95;
    const hitsLastCandle = Math.abs(aboveY - lastBarHighY) < fs * 1.15;
    const rawLabelY = hitsTop || hitsLastCandle ? belowY : aboveY;
    const labelY = clamp(rawLabelY, priceTop + fs * 0.85, priceBottom - fs * 0.65);
    ctx.fillText(calloutText, labelX, labelY);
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
    ctx.textBaseline = 'top';
    ctx.fillText(fmtVolume(subMax, locale), x1 + fs * 0.4, subPlotTop);
    ctx.textBaseline = 'middle';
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
    ctx.fillStyle = chartTheme.axis;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    ctx.fillText(fmtPrice(subMax), x1 + fs * 0.4, subPlotTop);
    ctx.textBaseline = 'middle';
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
    ctx.textBaseline = 'top';
    ctx.fillText(fmtPrice(subMax), x1 + fs * 0.4, subPlotTop);
    ctx.textBaseline = 'middle';
  }

  return {
    width,
    height,
    dpr,
    fs,
    scaleFactor,
    axisFontPx,
    calloutFontPx,
    axisW,
    x0,
    x1,
    dateH,
    plotTop,
    plotBottom,
    subPlotTop,
    priceTop,
    priceBottom,
    priceH,
    subBottom,
    subPlotH,
    min,
    max,
    subMin,
    subMax,
    barSpace,
    bodyW,
    anchorClose,
    fanSteps,
    priceY,
    subY,
    cx,
  };
}

function paintChartOverlay(
  ctx: CanvasRenderingContext2D,
  layout: ChartLayerContext,
  chartTheme: ChartThemeTokens,
  visibleBars: IndicatorRow[],
  upColor: string,
  downColor: string,
  hoverBar: IndicatorRow | null,
  hoverIndex: number | null,
  cursor: { x: number; y: number } | null,
  fmtBarTs: (ts: string, shortIntraday: boolean) => string,
): void {
  const {
    height,
    fs,
    axisFontPx,
    axisW,
    x0,
    x1,
    dateH,
    plotTop,
    plotBottom,
    subPlotTop,
    priceTop,
    priceBottom,
    priceH,
    subBottom,
    subPlotH,
    min,
    max,
    subMin,
    subMax,
    priceY,
    cx,
  } = layout;

  ctx.textBaseline = 'middle';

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
    ctx.font = '600 ' + axisFontPx.toFixed(1) + 'px ' + chartTheme.fontMono;
    const padX = Math.max(5, axisFontPx * 0.42);
    const tw = ctx.measureText(tag).width + padX * 2;
    const th = Math.max(axisFontPx * 1.45, fs * 1.18);
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.roundRect(x1 + 3, y - th / 2, Math.min(tw, axisW - 4), th, 3);
    ctx.fill();
    ctx.fillStyle = chartTheme.lastTagInk;
    ctx.textAlign = 'left';
    ctx.fillText(tag, x1 + 3 + padX, y + 0.5);
    return;
  }

  // ---- crosshair ----------------------------------------------------
  if (cursor && hoverIndex !== null) {
    const x = Math.round(cx(hoverIndex)) + 0.5;
    ctx.strokeStyle = chartTheme.crosshair;
    ctx.lineWidth = 1;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(x, plotTop);
    ctx.lineTo(x, plotBottom);
    ctx.stroke();

    const inPrice = cursor.y <= priceBottom;
    const yLine = inPrice ? cursor.y : clamp(cursor.y, subPlotTop, subBottom);
    ctx.beginPath();
    ctx.moveTo(x0, Math.round(yLine) + 0.5);
    ctx.lineTo(x1, Math.round(yLine) + 0.5);
    ctx.stroke();
    ctx.setLineDash([]);

    const tagText = inPrice
      ? fmtPrice(max - ((yLine - priceTop) / priceH) * (max - min))
      : fmtPrice(subMin + ((subBottom - yLine) / subPlotH) * (subMax - subMin));
    ctx.font = '500 ' + axisFontPx.toFixed(1) + 'px ' + chartTheme.fontMono;
    const padX = Math.max(5, axisFontPx * 0.42);
    const tw = Math.min(ctx.measureText(tagText).width + padX * 2, axisW - 4);
    const th = Math.max(axisFontPx * 1.45, fs * 1.18);
    ctx.fillStyle = chartTheme.tooltipBg;
    ctx.beginPath();
    ctx.roundRect(x1 + 3, yLine - th / 2, tw, th, 3);
    ctx.fill();
    ctx.fillStyle = chartTheme.tooltipInk;
    ctx.textAlign = 'left';
    ctx.fillText(tagText, x1 + 3 + padX, yLine + 0.5);

    const dtext = fmtBarTs(hoverBar.ts, false);
    const dPadX = Math.max(6, axisFontPx * 0.5);
    const dw = ctx.measureText(dtext).width + dPadX * 2;
    const dx = clamp(x - dw / 2, x0, x1 - dw);
    ctx.fillStyle = chartTheme.tooltipBg;
    ctx.beginPath();
    ctx.roundRect(dx, height - dateH + 1, dw, dateH - 2, 3);
    ctx.fill();
    ctx.fillStyle = chartTheme.tooltipInk;
    ctx.textAlign = 'center';
    ctx.fillText(dtext, dx + dw / 2, height - dateH / 2);
  }
}

/**
 * Pure dynamic overlay renderer (last-close pill when idle, crosshair & axis tags when hovering).
 * Redrawing this layer alone avoids rebuilding candles, grids, and indicators on pointer motion.
 */
export function renderChartOverlayCanvas(params: ChartOverlayRenderParams): void {
  const {
    canvas,
    layout,
    chartTheme,
    visibleBars,
    upColor,
    downColor,
    hoverBar,
    hoverIndex,
    cursor,
    fmtBarTs,
  } = params;
  if (!layout || visibleBars.length === 0) {
    const w = layout?.width ?? canvas.width;
    const h = layout?.height ?? canvas.height;
    const ctx = canvas.getContext('2d');
    if (ctx) ctx.clearRect(0, 0, w, h);
    return;
  }
  const backing = syncCanvasBackingStore(canvas, layout.width, layout.height);
  if (!backing) return;
  backing.ctx.clearRect(0, 0, layout.width, layout.height);
  paintChartOverlay(
    backing.ctx,
    layout,
    chartTheme,
    visibleBars,
    upColor,
    downColor,
    hoverBar,
    hoverIndex,
    cursor,
    fmtBarTs,
  );
}

/** Backward-compatible single-canvas entry invoking both static base and dynamic overlay layers. */
export function renderChartCanvas(params: ChartCanvasRenderParams): void {
  const layout = renderChartBaseCanvas(params);
  if (!layout) return;
  const ctx = params.canvas.getContext('2d');
  if (!ctx) return;
  paintChartOverlay(
    ctx,
    layout,
    params.chartTheme,
    params.visibleBars,
    params.upColor,
    params.downColor,
    params.hoverBar,
    params.hoverIndex,
    params.cursor,
    params.fmtBarTs,
  );
}
