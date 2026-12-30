import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { LineChart, X } from 'lucide-react';
import { useModalBehavior } from '../hooks/useDisplay';
import { useI18n } from '../i18n/I18nContext';
import {
  formatMcapBucketLabel,
  formatNewsEventTypeLabel,
  formatSentimentLabel,
} from '../lib/labels';
import type { EventStudySampleItem, EventStudyWindowKey } from '../types';

interface EventStudyDrilldownDrawerProps {
  isOpen: boolean;
  groupLabel: string;
  windowKey: EventStudyWindowKey;
  samples: EventStudySampleItem[];
  totalCount?: number | null;
  loading: boolean;
  error: string | null;
  onClose: () => void;
  onJumpToChart: (symbol: string) => void;
}

const WINDOW_LABELS: Record<EventStudyWindowKey, string> = {
  t_minus_1: 'T-1',
  t_0: 'T0',
  t_plus_1: 'T+1',
  t_plus_3: 'T+3',
  t_plus_5: 'T+5',
};

function formatCar(val: number | null | undefined): {
  text: string;
  deltaClass: string;
} {
  if (typeof val !== 'number' || !Number.isFinite(val)) {
    return { text: '—', deltaClass: 'delta--flat' };
  }
  const arrow = val > 0 ? '▲' : val < 0 ? '▼' : '—';
  const sign = val > 0 ? '+' : '';
  const deltaClass = val > 0 ? 'delta--up' : val < 0 ? 'delta--down' : 'delta--flat';
  return { text: `${arrow} ${sign}${val.toFixed(2)}%`, deltaClass };
}

export const EventStudyDrilldownDrawer: React.FC<EventStudyDrilldownDrawerProps> = ({
  isOpen,
  groupLabel,
  windowKey,
  samples,
  totalCount = null,
  loading,
  error,
  onClose,
  onJumpToChart,
}) => {
  const { locale, t } = useI18n();
  const drawerRef = useRef<HTMLDivElement | null>(null);
  const [selectedIdx, setSelectedIdx] = useState(0);
  const klineStageRef = useRef<HTMLDivElement | null>(null);
  const [klineSize, setKlineSize] = useState({ width: 0, height: 0 });
  const klineCanvasRef = useRef<HTMLCanvasElement | null>(null);

  useModalBehavior(isOpen, onClose, { containerRef: drawerRef });

  useEffect(() => {
    setSelectedIdx(0);
  }, [samples, isOpen]);

  const selectedSample = useMemo(
    () => samples[selectedIdx] ?? samples[0] ?? null,
    [samples, selectedIdx],
  );

  useEffect(() => {
    const el = klineStageRef.current;
    if (!isOpen || !selectedSample || !el) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      const nw = Math.max(0, Math.round(rect.width));
      const nh = Math.max(0, Math.round(rect.height));
      setKlineSize((prev) => (prev.width === nw && prev.height === nh ? prev : { width: nw, height: nh }));
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const obs = new ResizeObserver(measure);
    obs.observe(el);
    return () => obs.disconnect();
  }, [isOpen, selectedSample]);

  // High-DPR mini K-line Canvas showing T-3 .. T+5 price reaction around T0
  useEffect(() => {
    if (!isOpen || !selectedSample) return;
    const canvas = klineCanvasRef.current;
    if (!canvas || klineSize.width <= 40 || klineSize.height <= 40) return;

    const bars = selectedSample.ohlcv_window;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = Math.floor(klineSize.width);
    const h = Math.floor(klineSize.height);
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.save();
    ctx.scale(dpr, dpr);

    const css = getComputedStyle(document.documentElement);
    const surfaceBg = css.getPropertyValue('--surface-sunk').trim() || '#0A0A0A';
    const lineCol = css.getPropertyValue('--line').trim() || '#242424';
    const inkCol = css.getPropertyValue('--ink').trim() || '#FFFFFF';
    const inkMuted = css.getPropertyValue('--ink-muted').trim() || '#A3A3A3';
    const accent = css.getPropertyValue('--accent').trim() || '#C8F135';
    const accentText = css.getPropertyValue('--accent-text').trim() || accent;
    const upCol = css.getPropertyValue('--up').trim() || '#FF5252';
    const downCol = css.getPropertyValue('--down').trim() || '#2EE59D';

    ctx.fillStyle = surfaceBg;
    ctx.fillRect(0, 0, w, h);

    if (bars.length === 0) {
      ctx.restore();
      return;
    }

    const padL = 52;
    const padR = 16;
    const padT = 36;
    const padB = 26;
    const plotW = Math.max(40, w - padL - padR);
    const plotH = Math.max(40, h - padT - padB);

    let minP = Math.min(...bars.map((b) => b.low));
    let maxP = Math.max(...bars.map((b) => b.high));
    if (Math.abs(maxP - minP) < 1e-6) {
      minP *= 0.98;
      maxP *= 1.02;
    } else {
      const span = maxP - minP;
      minP -= span * 0.1;
      maxP += span * 0.12;
    }

    const yOf = (price: number) => padT + plotH - ((price - minP) / (maxP - minP)) * plotH;
    const step = plotW / Math.max(1, bars.length);
    const candleW = Math.max(6, Math.min(20, step * 0.56));

    // Horizontal gridlines + price axis labels
    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 1;
    ctx.font = '11px "JetBrains Mono", monospace';
    ctx.fillStyle = inkMuted;
    for (let i = 0; i <= 2; i++) {
      const frac = i / 2;
      const y = padT + frac * plotH;
      const price = maxP - frac * (maxP - minP);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillText(price.toFixed(2), 4, y + 4);
    }

    // Draw each candle + highlighted T0 marker line
    bars.forEach((bar, i) => {
      const cx = padL + step * (i + 0.5);
      const isUp = bar.close >= bar.open;
      const col = isUp ? upCol : downCol;

      if (bar.is_t0) {
        ctx.save();
        ctx.strokeStyle = accent;
        ctx.lineWidth = 1.25;
        ctx.setLineDash([4, 3]);
        ctx.beginPath();
        ctx.moveTo(cx, padT - 10);
        ctx.lineTo(cx, padT + plotH + 2);
        ctx.stroke();
        ctx.restore();

        ctx.fillStyle = accentText;
        ctx.font = 'bold 11px "JetBrains Mono", monospace';
        const lbl = `${t('eventStudy.t0MarkerLabel')} ${bar.trade_date.slice(5)}`;
        ctx.fillText(lbl, Math.min(w - padR - 58, Math.max(padL, cx - 22)), 18);
      }

      // Wick
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(cx, yOf(bar.high));
      ctx.lineTo(cx, yOf(bar.low));
      ctx.stroke();

      // Body
      const topY = yOf(Math.max(bar.open, bar.close));
      const botY = yOf(Math.min(bar.open, bar.close));
      const bodyH = Math.max(2, botY - topY);
      ctx.fillStyle = col;
      ctx.fillRect(cx - candleW / 2, topY, candleW, bodyH);

      // X-axis relative day label
      ctx.fillStyle = bar.is_t0 ? inkCol : inkMuted;
      ctx.font = '11px "JetBrains Mono", monospace';
      const relLabel = bar.rel_day === 0 ? 'T0' : bar.rel_day > 0 ? `+${bar.rel_day}` : `${bar.rel_day}`;
      ctx.fillText(relLabel, cx - (relLabel.length * 3.3), h - 7);
    });

    ctx.restore();
  }, [isOpen, selectedSample, klineSize.width, klineSize.height, t]);

  if (!isOpen) return null;

  const drawerNode = (
    <div
      role="presentation"
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1220,
        display: 'flex',
        justifyContent: 'flex-end',
        background: 'rgba(0, 0, 0, 0.72)',
        backdropFilter: 'none',
        WebkitBackdropFilter: 'none',
      }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={drawerRef}
        className="dialog selectable flex h-full flex-col overflow-hidden border-l border-[var(--line-strong)] bg-[var(--surface)]"
        role="dialog"
        aria-modal="true"
        aria-label={t('eventStudy.drawerTitle', { group: groupLabel })}
        data-testid="event-study-drilldown-drawer"
        style={{
          width: 'min(780px, 95vw)',
          maxWidth: '95vw',
          height: '100%',
          maxHeight: '100vh',
          borderRadius: 0,
        }}
      >
        <div className="flex items-start justify-between gap-3 border-b border-[var(--line)] px-4 py-3">
          <div className="min-w-0">
            <h2 className="truncate text-[length:var(--text-base)] font-semibold text-[var(--ink)]">
              {t('eventStudy.drawerTitle', { group: groupLabel })}
            </h2>
            <p className="mt-0.5 text-[length:var(--text-xs)] text-[var(--ink-soft)] num">
              {totalCount !== null && totalCount > samples.length
                ? `${WINDOW_LABELS[windowKey]} · ${t('eventStudy.drawerTotalMismatch', {
                    shown: samples.length,
                    total: totalCount,
                  })}${samples.length >= 50 ? ` · ${t('eventStudy.drawerLimitCapHint')}` : ''}`
                : t('eventStudy.drawerSubtitle', {
                    window: WINDOW_LABELS[windowKey],
                    count: samples.length,
                  })}
            </p>
          </div>
          <button
            type="button"
            className="btn btn--ghost h-8 w-8 shrink-0 p-0"
            onClick={onClose}
            aria-label={t('eventStudy.drawerCloseAria')}
            data-testid="event-study-drawer-close"
          >
            <X size={14} />
          </button>
        </div>

        <div className="flex flex-1 min-h-0 flex-col gap-3 overflow-y-auto p-4">
          {selectedSample && (
            <div className="shrink-0 rounded-md border border-[var(--line)] bg-[var(--surface-sunk)] p-3">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex flex-wrap items-center gap-2 text-[length:var(--text-xs)]">
                    <span className="font-mono font-semibold text-[var(--accent-text)]">
                      {selectedSample.symbol}
                    </span>
                    <span className="font-semibold text-[var(--ink)]">
                      {selectedSample.security_name}
                    </span>
                    <span className="chip chip--quiet" title={selectedSample.event_type}>
                      {formatNewsEventTypeLabel(selectedSample.event_type, locale)}
                    </span>
                    <span className="chip chip--quiet" title={selectedSample.mcap_bucket}>
                      {formatMcapBucketLabel(selectedSample.mcap_bucket, locale)}
                    </span>
                    <span className="chip chip--quiet" title={selectedSample.sentiment}>
                      {formatSentimentLabel(selectedSample.sentiment, locale)}
                    </span>
                    <span className="font-mono text-[var(--ink-soft)] num">
                      T0: {selectedSample.t0_date}
                    </span>
                  </div>
                  <div className="mt-1 truncate text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                    {t('eventStudy.miniKlineTitle')} — {selectedSample.title}
                  </div>
                </div>
                <button
                  type="button"
                  data-testid="event-study-jump-chart-btn"
                  className="btn btn--primary h-7 shrink-0 px-2.5 text-[length:var(--text-xs)]"
                  onClick={() => {
                    onJumpToChart(selectedSample.symbol);
                    onClose();
                  }}
                >
                  <LineChart size={12} />
                  <span>{t('eventStudy.jumpChartBtn')}</span>
                </button>
              </div>
              <div ref={klineStageRef} className="h-[190px] w-full overflow-hidden rounded border border-[var(--hairline)]">
                <canvas
                  ref={klineCanvasRef}
                  role="img"
                  aria-label={t('eventStudy.miniKlineAria', {
                    symbol: selectedSample.symbol,
                    t0: selectedSample.t0_date,
                  })}
                  data-testid="event-study-mini-kline"
                  className="block h-full w-full"
                />
              </div>
            </div>
          )}

          {loading ? (
            <div className="flex flex-1 items-center justify-center py-8 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('news.loadingList')}
            </div>
          ) : error ? (
            <div className="rounded border border-[var(--danger-tint)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--danger-ink)]">
              {error}
            </div>
          ) : samples.length === 0 ? (
            <div className="flex flex-1 items-center justify-center py-8 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('eventStudy.emptyTitle')}
            </div>
          ) : (
            <div className="overflow-x-auto rounded-md border border-[var(--line)]">
              <table className="w-full border-collapse text-left text-[length:var(--text-xs)]">
                <thead>
                  <tr className="border-b border-[var(--line)] bg-[var(--surface-sunk)] text-[var(--ink-soft)]">
                    <th className="px-3 py-2 font-semibold">{t('eventStudy.colSymbol')}</th>
                    <th className="px-3 py-2 font-semibold">{t('eventStudy.colT0')}</th>
                    <th className="px-3 py-2 font-semibold">{t('eventStudy.colTitle')}</th>
                    <th className="px-3 py-2 text-right font-semibold">{t('eventStudy.colCar')}</th>
                    <th className="px-3 py-2 text-right font-semibold">{t('eventStudy.colRaw')}</th>
                    <th className="px-3 py-2 text-right font-semibold">{t('eventStudy.colAction')}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--hairline)]">
                  {samples.map((sample, idx) => {
                    const carFmt = formatCar(sample.car_by_window[windowKey]);
                    const rawFmt = formatCar(sample.raw_by_window[windowKey]);
                    const isSelected = idx === selectedIdx;
                    return (
                      <tr
                        key={`${sample.news_id}:${sample.symbol}`}
                        data-testid={`event-study-sample-row-${idx}`}
                        onClick={() => setSelectedIdx(idx)}
                        className={`cursor-pointer transition-colors ${
                          isSelected ? 'bg-[var(--accent-soft)]' : 'hover:bg-[var(--surface-sunk)]'
                        }`}
                      >
                        <td className="whitespace-nowrap px-3 py-2 font-mono font-semibold text-[var(--ink)]">
                          <div>{sample.symbol}</div>
                          <div className="font-sans font-normal text-[var(--ink-soft)]">
                            {sample.security_name}
                          </div>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 font-mono num text-[var(--ink-soft)]">
                          {sample.t0_date}
                        </td>
                        <td className="max-w-[16rem] px-3 py-2 text-[var(--ink)]">
                          <div className="line-clamp-2">{sample.title}</div>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 text-right font-mono num">
                          <span className={`delta ${carFmt.deltaClass}`}>{carFmt.text}</span>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 text-right font-mono num">
                          <span className={`delta ${rawFmt.deltaClass}`}>{rawFmt.text}</span>
                        </td>
                        <td className="whitespace-nowrap px-3 py-2 text-right">
                          <button
                            type="button"
                            className="btn btn--ghost h-7 px-2 text-[length:var(--text-xs)]"
                            onClick={(e) => {
                              e.stopPropagation();
                              onJumpToChart(sample.symbol);
                              onClose();
                            }}
                          >
                            {t('eventStudy.jumpChartBtn')}
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(drawerNode, document.body) : drawerNode;
};
