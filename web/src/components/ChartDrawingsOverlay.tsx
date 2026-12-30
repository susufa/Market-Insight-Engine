import React, { useEffect, useId, useMemo, useRef, useState } from 'react';
import {
  deleteChartDrawing,
  fetchBars,
  fetchChartDrawings,
  upsertChartDrawing,
  type ChartDrawingRecord,
} from '../api';
import type { AdjustType, BarItem, Timeframe } from '../types';

export type DrawingTool = 'none' | 'hline' | 'trendline' | 'ruler';

const INTRADAY_TIMEFRAMES = new Set<string>(['1m', '5m', '15m', '30m', '60m', '1h']);

function normalizeAnchorKey(ts: string, timeframe: string): string {
  const raw = String(ts || '').trim();
  if (INTRADAY_TIMEFRAMES.has(timeframe)) {
    return raw;
  }
  return raw.slice(0, 10);
}

export interface ChartPlotBounds {
  width: number;
  height: number;
  x0: number;
  x1: number;
  priceTop: number;
  priceBottom: number;
  min: number;
  max: number;
  totalSlots: number;
}

export interface ChartDrawingsOverlayProps {
  symbol: string;
  timeframe: Timeframe;
  adjType?: AdjustType;
  visibleBars: BarItem[];
  plotBounds?: ChartPlotBounds | null;
  tool: DrawingTool;
  onToolDone: () => void;
  refreshToken?: number;
  onDrawingsCountChange?: (count: number) => void;
  compareSymbol: string;
}

export const ChartDrawingsOverlay: React.FC<ChartDrawingsOverlayProps> = ({
  symbol,
  timeframe,
  adjType = 'none',
  visibleBars,
  plotBounds = null,
  tool,
  onToolDone,
  refreshToken = 0,
  onDrawingsCountChange,
  compareSymbol,
}) => {
  const clipId = useId();
  const [drawings, setDrawings] = useState<ChartDrawingRecord[]>([]);
  const [pendingPt, setPendingPt] = useState<{ ts: string; price: number } | null>(null);
  const [drawingError, setDrawingError] = useState<string | null>(null);
  const [compareBars, setCompareBars] = useState<BarItem[]>([]);
  const [compareError, setCompareError] = useState<string | null>(null);
  const viewKeyRef = useRef(`${symbol}|${timeframe}`);
  viewKeyRef.current = `${symbol}|${timeframe}`;

  useEffect(() => {
    let alive = true;
    const reqView = `${symbol}|${timeframe}`;
    setPendingPt(null);
    setDrawingError(null);
    void fetchChartDrawings(symbol, timeframe)
      .then((res) => {
        if (alive && viewKeyRef.current === reqView) {
          const next = res.drawings ?? [];
          setDrawings(next);
          onDrawingsCountChange?.(next.length);
        }
      })
      .catch((err) => {
        if (alive && viewKeyRef.current === reqView) {
          setDrawings([]);
          onDrawingsCountChange?.(0);
          setDrawingError(err instanceof Error ? err.message : 'Failed to load drawings');
        }
      });
    return () => { alive = false; };
  }, [symbol, timeframe, refreshToken, onDrawingsCountChange]);

  useEffect(() => {
    const clean = compareSymbol.trim().toUpperCase();
    setCompareError(null);
    if (!clean || clean === symbol.toUpperCase()) {
      setCompareBars([]);
      return;
    }
    let alive = true;
    const ac = new AbortController();
    const timer = window.setTimeout(() => {
      void fetchBars(clean, timeframe, adjType, 1000, ac.signal)
        .then((res) => {
          if (!alive) return;
          const next = res.bars ?? [];
          setCompareBars(next);
          if (next.length === 0) setCompareError(`${clean}: no data`);
        })
        .catch((err) => {
          if (!alive || ac.signal.aborted) return;
          setCompareBars([]);
          setCompareError(err instanceof Error ? `${clean}: ${err.message}` : `${clean}: load failed`);
        });
    }, 250);
    return () => {
      alive = false;
      window.clearTimeout(timer);
      ac.abort();
    };
  }, [compareSymbol, symbol, timeframe, adjType]);

  const geom = useMemo(() => {
    if (plotBounds && plotBounds.width > 0 && plotBounds.height > 0 && plotBounds.max > plotBounds.min) {
      return plotBounds;
    }
    let lo = Infinity;
    let hi = -Infinity;
    for (const b of visibleBars) {
      if (b.low < lo) lo = b.low;
      if (b.high > hi) hi = b.high;
    }
    if (!Number.isFinite(lo) || !Number.isFinite(hi) || hi <= lo) {
      lo = 0;
      hi = 1;
    }
    return {
      width: 1000,
      height: 400,
      x0: 40,
      x1: 920,
      priceTop: 20,
      priceBottom: 300,
      min: lo,
      max: hi,
      totalSlots: Math.max(1, visibleBars.length),
    };
  }, [plotBounds, visibleBars]);

  const priceSpan = Math.max(1e-9, geom.max - geom.min);
  const priceH = Math.max(1, geom.priceBottom - geom.priceTop);
  const barSpace = (geom.x1 - geom.x0) / Math.max(1, geom.totalSlots);

  const priceToY = (p: number) =>
    geom.priceBottom - ((p - geom.min) / priceSpan) * priceH;
  const yToPrice = (y: number) =>
    geom.min + ((geom.priceBottom - y) / priceH) * priceSpan;
  const tsToX = (ts: string): number | null => {
    const key = normalizeAnchorKey(ts, timeframe);
    const idx = visibleBars.findIndex((b) => normalizeAnchorKey(b.ts, timeframe) === key);
    if (idx < 0) return null;
    return geom.x0 + idx * barSpace + barSpace * 0.5;
  };
  const xToTs = (x: number) => {
    if (visibleBars.length === 0) return '';
    const idx = Math.floor((x - geom.x0) / Math.max(1e-6, barSpace));
    const safeIdx = Math.max(0, Math.min(visibleBars.length - 1, idx));
    return normalizeAnchorKey(visibleBars[safeIdx].ts, timeframe);
  };

  const compareSeries = useMemo(() => {
    if (compareBars.length < 2 || visibleBars.length < 2) return null;
    const byKey = new Map<string, number>();
    for (const b of compareBars) {
      byKey.set(normalizeAnchorKey(b.ts, timeframe), b.close);
    }
    const rawAligned: Array<{ idx: number; val: number } | null> = [];
    let base: number | null = null;
    for (let i = 0; i < visibleBars.length; i += 1) {
      const c = byKey.get(normalizeAnchorKey(visibleBars[i].ts, timeframe));
      if (c === undefined || c <= 0 || !Number.isFinite(c)) {
        rawAligned.push(null);
        continue;
      }
      if (base === null) base = c;
      rawAligned.push({ idx: i, val: ((c - base) / base) * 100 });
    }
    const valid = rawAligned.filter((a): a is { idx: number; val: number } => a !== null);
    if (valid.length < 2) return null;
    let minV = Infinity;
    let maxV = -Infinity;
    for (const a of valid) {
      if (a.val < minV) minV = a.val;
      if (a.val > maxV) maxV = a.val;
    }
    const span = Math.max(0.01, maxV - minV);
    const segments: string[] = [];
    let curSeg: string[] = [];
    for (const item of rawAligned) {
      if (item === null) {
        if (curSeg.length >= 2) segments.push(curSeg.join(' '));
        curSeg = [];
        continue;
      }
      const x = geom.x0 + item.idx * barSpace + barSpace * 0.5;
      const y = geom.priceBottom - ((item.val - minV) / span) * priceH;
      curSeg.push(`${x.toFixed(1)},${y.toFixed(1)}`);
    }
    if (curSeg.length >= 2) segments.push(curSeg.join(' '));
    const lastVal = valid[valid.length - 1].val;
    return {
      segments,
      minV,
      maxV,
      lastVal,
      zeroY: geom.priceBottom - ((0 - minV) / span) * priceH,
    };
  }, [compareBars, visibleBars, timeframe, geom, barSpace, priceH]);

  const handleClick = (e: React.MouseEvent<SVGSVGElement>) => {
    if (tool === 'none' || visibleBars.length === 0) return;
    const rect = e.currentTarget.getBoundingClientRect();
    const x = ((e.clientX - rect.left) / Math.max(1, rect.width)) * geom.width;
    const y = ((e.clientY - rect.top) / Math.max(1, rect.height)) * geom.height;
    const pt = { ts: xToTs(x), price: Number(yToPrice(y).toFixed(4)) };
    const reqView = `${symbol}|${timeframe}`;
    setDrawingError(null);

    if (tool === 'hline') {
      void upsertChartDrawing({ symbol, timeframe, drawing_type: 'hline', points: [pt], style: { color: '#f59e0b' } })
        .then((saved) => {
          if (viewKeyRef.current !== reqView) return;
          setDrawings((prev) => {
            const next = [...prev, saved];
            onDrawingsCountChange?.(next.length);
            return next;
          });
          onToolDone();
        })
        .catch((err) => {
          if (viewKeyRef.current === reqView) {
            setDrawingError(err instanceof Error ? err.message : 'Save failed');
          }
        });
      return;
    }
    if (!pendingPt) {
      setPendingPt(pt);
      return;
    }
    void upsertChartDrawing({
      symbol, timeframe, drawing_type: tool, points: [pendingPt, pt],
      style: { color: tool === 'ruler' ? '#38bdf8' : '#a855f7' },
    })
      .then((saved) => {
        if (viewKeyRef.current !== reqView) return;
        setDrawings((prev) => {
          const next = [...prev, saved];
          onDrawingsCountChange?.(next.length);
          return next;
        });
        setPendingPt(null);
        onToolDone();
      })
      .catch((err) => {
        if (viewKeyRef.current === reqView) {
          setDrawingError(err instanceof Error ? err.message : 'Save failed');
        }
      });
  };

  return (
    <svg
      viewBox={`0 0 ${geom.width} ${geom.height}`}
      data-testid="chart-drawings-overlay"
      onClick={handleClick}
      style={{
        position: 'absolute',
        inset: 0,
        width: '100%',
        height: '100%',
        pointerEvents: tool === 'none' ? 'none' : 'auto',
        cursor: tool === 'none' ? 'default' : 'crosshair',
        zIndex: 4,
      }}
    >
      <defs>
        <clipPath id={clipId}>
          <rect
            x={geom.x0}
            y={geom.priceTop}
            width={Math.max(0, geom.x1 - geom.x0)}
            height={Math.max(0, geom.priceBottom - geom.priceTop)}
          />
        </clipPath>
      </defs>
      {compareSeries && (
        <g data-testid="chart-compare-overlay" clipPath={`url(#${clipId})`}>
          {compareSeries.segments.map((pts, i) => (
            <polyline
              key={i}
              points={pts}
              fill="none"
              stroke="#22d3ee"
              strokeWidth="1.5"
              strokeDasharray="5,3"
              opacity="0.9"
            />
          ))}
          {compareSeries.zeroY >= geom.priceTop && compareSeries.zeroY <= geom.priceBottom && (
            <line
              x1={geom.x0}
              y1={compareSeries.zeroY}
              x2={geom.x1}
              y2={compareSeries.zeroY}
              stroke="#22d3ee"
              strokeWidth="0.75"
              strokeDasharray="2,4"
              opacity="0.4"
            />
          )}
          <text x={geom.x1 - 4} y={geom.priceTop + 12} fill="#22d3ee" fontSize="10" textAnchor="end" fontFamily="monospace">
            {`${compareSeries.maxV >= 0 ? '+' : ''}${compareSeries.maxV.toFixed(1)}%`}
          </text>
          <text x={geom.x1 - 4} y={geom.priceBottom - 4} fill="#22d3ee" fontSize="10" textAnchor="end" fontFamily="monospace">
            {`${compareSeries.minV >= 0 ? '+' : ''}${compareSeries.minV.toFixed(1)}%`}
          </text>
          <text x={geom.x0 + 8} y={geom.priceTop + 14} fill="#22d3ee" fontSize="11" fontWeight="600" fontFamily="monospace">
            {`${compareSymbol.toUpperCase()} ${compareSeries.lastVal >= 0 ? '+' : ''}${compareSeries.lastVal.toFixed(2)}%`}
          </text>
        </g>
      )}
      {compareError && (
        <text x={geom.x0 + 8} y={geom.priceTop + 14} fill="#f87171" fontSize="11" fontFamily="monospace" data-testid="chart-compare-error">
          {compareError}
        </text>
      )}
      {drawingError && (
        <text x={geom.x0 + 8} y={geom.priceTop + 28} fill="#f87171" fontSize="11" fontFamily="monospace" data-testid="chart-drawing-error">
          {drawingError}
        </text>
      )}
      <g clipPath={`url(#${clipId})`}>
        {drawings.map((d) => {
          const color = String(d.style?.color || '#f59e0b');
          const remove = (ev: React.MouseEvent) => {
            if (tool !== 'none') return;
            ev.stopPropagation();
            const reqView = `${symbol}|${timeframe}`;
            setDrawingError(null);
            void deleteChartDrawing(d.drawing_id)
              .then(() => {
                if (viewKeyRef.current !== reqView) return;
                setDrawings((prev) => {
                  const next = prev.filter((x) => x.drawing_id !== d.drawing_id);
                  onDrawingsCountChange?.(next.length);
                  return next;
                });
              })
              .catch((err) => {
                if (viewKeyRef.current === reqView) {
                  setDrawingError(err instanceof Error ? err.message : 'Delete failed');
                }
              });
          };
          const interactiveStyle: React.CSSProperties =
            tool === 'none'
              ? { pointerEvents: 'stroke', cursor: 'pointer' }
              : { pointerEvents: 'none' };
          if (d.drawing_type === 'hline' && d.points[0]) {
            const y = priceToY(d.points[0].price);
            return (
              <g key={d.drawing_id} style={interactiveStyle} onClick={remove}>
                <line x1={geom.x0} y1={y} x2={geom.x1} y2={y} stroke={color} strokeWidth="1.25" strokeDasharray="5,3" />
                <text x={geom.x1 - 4} y={Math.max(geom.priceTop + 11, y - 4)} fill={color} fontSize="10.5" textAnchor="end" fontFamily="monospace">
                  {d.points[0].price.toFixed(2)}
                </text>
              </g>
            );
          }
          if (d.points.length >= 2) {
            const x1 = tsToX(d.points[0].ts);
            const x2 = tsToX(d.points[1].ts);
            if (x1 === null || x2 === null) return null;
            const y1 = priceToY(d.points[0].price);
            const y2 = priceToY(d.points[1].price);
            const pct = d.points[0].price > 0 ? ((d.points[1].price - d.points[0].price) / d.points[0].price) * 100 : 0;
            return (
              <g key={d.drawing_id} style={interactiveStyle} onClick={remove}>
                <line x1={x1} y1={y1} x2={x2} y2={y2} stroke={color} strokeWidth="1.5" />
                {d.drawing_type === 'ruler' && (
                  <text x={(x1 + x2) / 2} y={Math.max(geom.priceTop + 11, (y1 + y2) / 2 - 5)} fill={color} fontSize="10.5" textAnchor="middle" fontFamily="monospace">
                    {`${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%`}
                  </text>
                )}
              </g>
            );
          }
          return null;
        })}
        {pendingPt && (() => {
          const px = tsToX(pendingPt.ts);
          return px !== null ? (
            <circle cx={px} cy={priceToY(pendingPt.price)} r="3.5" fill="#38bdf8" />
          ) : null;
        })()}
      </g>
    </svg>
  );
};
