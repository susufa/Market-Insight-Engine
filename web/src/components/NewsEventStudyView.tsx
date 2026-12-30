import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { BarChart3, RefreshCw } from 'lucide-react';
import { fetchNewsEventStudy, fetchNewsEventStudySamples } from '../api';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError } from '../lib/errorMessages';
import {
  formatEventSigLabel,
  formatMcapBucketLabel,
  formatNewsEventTypeLabel,
  formatSentimentLabel,
} from '../lib/labels';
import { getNewsSessionState, patchEventStudySessionState } from '../lib/newsSessionState';
import { createRequestGuard } from '../lib/requestGuard';
import type {
  EventStudyMatrixMode,
  EventStudyResponse,
  EventStudySampleItem,
  EventStudySigLevel,
  EventStudyWindowKey,
} from '../types';
import { EventStudyDrilldownDrawer } from './EventStudyDrilldownDrawer';

interface NewsEventStudyViewProps {
  onSelectMarketSymbol: (symbol: string) => void;
  initialData?: EventStudyResponse | null;
}

const WINDOWS: Array<{ key: EventStudyWindowKey; label: string }> = [
  { key: 't_minus_1', label: 'T-1' },
  { key: 't_0', label: 'T0' },
  { key: 't_plus_1', label: 'T+1' },
  { key: 't_plus_3', label: 'T+3' },
  { key: 't_plus_5', label: 'T+5' },
];

const BENCHMARKS = [
  { id: '000300.SH', label: 'CSI 300 (000300.SH)' },
  { id: '000001.SH', label: 'SSE Comp (000001.SH)' },
  { id: 'SPX.US', label: 'S&P 500 (SPX.US)' },
];

function sigStars(sig: EventStudySigLevel): string {
  if (sig === 'p<0.01') return '***';
  if (sig === 'p<0.05') return '**';
  if (sig === 'p<0.10') return '*';
  return '';
}

function formatSignedCar(val: number): string {
  const arrow = val > 0 ? '▲' : val < 0 ? '▼' : '—';
  const sign = val > 0 ? '+' : '';
  return `${arrow} ${sign}${val.toFixed(2)}%`;
}

interface AppliedStudyQuery {
  benchmark: string;
  matrixMode: EventStudyMatrixMode;
  matrixWindow: EventStudyWindowKey;
  sentiment: string;
  symbol: string;
}

interface AppliedStudySnapshot {
  queryKey: string;
  version: number;
  query: AppliedStudyQuery;
  data: EventStudyResponse;
}

function buildStudyQueryKey(q: AppliedStudyQuery): string {
  return `${q.benchmark}|${q.matrixMode}|${q.matrixWindow}|${q.sentiment}|${q.symbol}`;
}

export const NewsEventStudyView: React.FC<NewsEventStudyViewProps> = ({
  onSelectMarketSymbol,
  initialData = null,
}) => {
  const { locale, t } = useI18n();
  const initialStudy = useMemo(() => getNewsSessionState().eventStudy, []);
  const [benchmark, setBenchmark] = useState(initialStudy.benchmark);
  const [matrixWindow, setMatrixWindow] = useState<EventStudyWindowKey>(initialStudy.matrixWindow);
  const [sentimentFilter, setSentimentFilter] = useState<string>(initialStudy.sentimentFilter);
  const [matrixMode, setMatrixMode] = useState<EventStudyMatrixMode>(initialStudy.matrixMode);
  const [symbolInput, setSymbolInput] = useState(initialStudy.symbolInput);
  const [appliedSymbol, setAppliedSymbol] = useState(initialStudy.appliedSymbol);

  const [snapshot, setSnapshot] = useState<AppliedStudySnapshot | null>(() =>
    initialData
      ? {
          queryKey: buildStudyQueryKey({
            benchmark: initialData.benchmark,
            matrixMode: initialData.matrix_mode,
            matrixWindow: initialData.matrix_window,
            sentiment: '',
            symbol: '',
          }),
          version: 0,
          query: {
            benchmark: initialData.benchmark,
            matrixMode: initialData.matrix_mode,
            matrixWindow: initialData.matrix_window,
            sentiment: '',
            symbol: '',
          },
          data: initialData,
        }
      : null,
  );
  const [loading, setLoading] = useState(!initialData);
  const [error, setError] = useState<string | null>(null);

  const [drawerOpen, setDrawerOpen] = useState(false);
  const [drawerGroupLabel, setDrawerGroupLabel] = useState('');
  const [drawerSamples, setDrawerSamples] = useState<EventStudySampleItem[]>([]);
  const [drawerTotal, setDrawerTotal] = useState<number | null>(null);
  const [drawerWindow, setDrawerWindow] = useState<EventStudyWindowKey>('t_plus_1');
  const [drawerLoading, setDrawerLoading] = useState(false);
  const [drawerError, setDrawerError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const isComposingRef = useRef(false);
  const debounceRef = useRef<number | null>(null);
  const studyGuardRef = useRef(createRequestGuard());
  const drilldownGuardRef = useRef(createRequestGuard());
  const snapshotRef = useRef<AppliedStudySnapshot | null>(snapshot);
  snapshotRef.current = snapshot;

  const data = snapshot?.data ?? null;
  const activeBenchmark = snapshot?.query.benchmark ?? benchmark;
  const activeWindow = snapshot?.query.matrixWindow ?? matrixWindow;
  const activeMatrixMode = snapshot?.query.matrixMode ?? matrixMode;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (debounceRef.current !== null) {
        window.clearTimeout(debounceRef.current);
        debounceRef.current = null;
      }
      studyGuardRef.current.abort();
      drilldownGuardRef.current.abort();
    };
  }, []);

  const commitSymbolInput = useCallback((raw: string) => {
    const normalized = raw.trim().toUpperCase();
    setAppliedSymbol((prev) => (prev === normalized ? prev : normalized));
  }, []);

  const handleSymbolChange = useCallback(
    (raw: string) => {
      setSymbolInput(raw);
      if (isComposingRef.current) return;
      if (debounceRef.current !== null) window.clearTimeout(debounceRef.current);
      debounceRef.current = window.setTimeout(() => {
        debounceRef.current = null;
        commitSymbolInput(raw);
      }, 250);
    },
    [commitSymbolInput],
  );

  const stageRef = useRef<HTMLDivElement | null>(null);
  const [stageSize, setStageSize] = useState({ width: 0, height: 0 });
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    const el = stageRef.current;
    if (!data || data.valid_sample_count === 0 || !el) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      const nw = Math.max(0, Math.round(rect.width));
      const nh = Math.max(0, Math.round(rect.height));
      setStageSize((prev) => (prev.width === nw && prev.height === nh ? prev : { width: nw, height: nh }));
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const obs = new ResizeObserver(measure);
    obs.observe(el);
    return () => obs.disconnect();
  }, [data, loading]);

  const loadStudy = useCallback(async (overrideSymbol?: string) => {
    const effSymbol = overrideSymbol !== undefined ? overrideSymbol.trim().toUpperCase() : appliedSymbol;
    const query: AppliedStudyQuery = {
      benchmark,
      matrixMode,
      matrixWindow,
      sentiment: sentimentFilter,
      symbol: effSymbol,
    };
    const queryKey = buildStudyQueryKey(query);
    const ticket = studyGuardRef.current.next(queryKey);
    const isStillCurrent = () =>
      mountedRef.current && studyGuardRef.current.isCurrent(ticket.token, queryKey);

    // Invalidate any stale drilldown request from a prior study snapshot (UI07).
    drilldownGuardRef.current.abort();
    setLoading(true);
    setError(null);
    try {
      const res = await fetchNewsEventStudy(
        {
          benchmark: query.benchmark,
          matrix_mode: query.matrixMode,
          matrix_window: query.matrixWindow,
          sentiment: query.sentiment || undefined,
          symbol: query.symbol || undefined,
        },
        ticket.signal,
      );
      if (!isStillCurrent()) return;
      setSnapshot({
        queryKey,
        version: ticket.token,
        query: {
          ...query,
          benchmark: res.benchmark || query.benchmark,
          matrixMode: res.matrix_mode || query.matrixMode,
          matrixWindow: res.matrix_window || query.matrixWindow,
        },
        data: res,
      });
    } catch (err) {
      if ((err as { name?: string } | null)?.name === 'AbortError') return;
      if (!isStillCurrent()) return;
      setError(parseApiError(err, locale).message);
    } finally {
      if (isStillCurrent()) {
        setLoading(false);
      }
    }
  }, [benchmark, matrixMode, matrixWindow, sentimentFilter, appliedSymbol, locale]);

  useEffect(() => {
    if (initialData) return;
    void loadStudy();
  }, [initialData, loadStudy]);

  // Strict match: never fall back to overview_windows[0] when target window is missing (UI07).
  const activeWindowStats = useMemo(() => {
    if (!data) return null;
    return data.overview_windows.find((w) => w.window === activeWindow) ?? null;
  }, [data, activeWindow]);

  const cellLookup = useMemo(() => {
    const map = new Map<string, NonNullable<EventStudyResponse['heatmap_cells']>[number]>();
    if (!data) return map;
    for (const cell of data.heatmap_cells) {
      map.set(`${cell.row_key}::${cell.col_key}`, cell);
    }
    return map;
  }, [data]);

  useEffect(() => {
    patchEventStudySessionState({
      benchmark,
      matrixWindow,
      matrixMode,
      sentimentFilter,
      symbolInput,
      appliedSymbol,
    });
  }, [benchmark, matrixWindow, matrixMode, sentimentFilter, symbolInput, appliedSymbol]);

  const formatDimLabel = useCallback(
    (key: string) => {
      if (activeMatrixMode === 'event_sentiment') {
        if (key === 'bullish' || key === 'bearish' || key === 'neutral') {
          return formatSentimentLabel(key, locale);
        }
        return formatNewsEventTypeLabel(key, locale);
      }
      if (key === 'large_cap' || key === 'mid_cap' || key === 'small_cap' || key === 'unknown') {
        return formatMcapBucketLabel(key, locale);
      }
      return key;
    },
    [activeMatrixMode, locale],
  );

  const closeDrilldown = useCallback(() => {
    drilldownGuardRef.current.abort();
    setDrawerOpen(false);
    setDrawerLoading(false);
    setDrawerError(null);
  }, []);

  const openDrilldown = useCallback(
    async (opts: {
      label: string;
      eventType?: string;
      sector?: string;
      mcapBucket?: string;
      sentiment?: string;
    }) => {
      const snap = snapshotRef.current;
      const effQuery = snap?.query ?? {
        benchmark,
        matrixMode,
        matrixWindow,
        sentiment: sentimentFilter,
        symbol: appliedSymbol,
      };
      const studyVersion = snap?.version ?? 0;
      const cellKey = `${studyVersion}|${effQuery.benchmark}|${effQuery.matrixWindow}|${opts.eventType ?? ''}|${opts.sector ?? ''}|${opts.mcapBucket ?? ''}|${opts.sentiment ?? ''}`;
      const ticket = drilldownGuardRef.current.next(cellKey);
      const isStillCurrent = () =>
        mountedRef.current && drilldownGuardRef.current.isCurrent(ticket.token, cellKey);

      setDrawerGroupLabel(opts.label);
      setDrawerWindow(effQuery.matrixWindow);
      setDrawerOpen(true);
      setDrawerLoading(true);
      setDrawerError(null);
      setDrawerSamples([]);
      setDrawerTotal(null);
      try {
        const res = await fetchNewsEventStudySamples(
          {
            event_type: opts.eventType,
            sector: opts.sector,
            mcap_bucket: opts.mcapBucket,
            sentiment: opts.sentiment || effQuery.sentiment || undefined,
            window: effQuery.matrixWindow,
            symbol: effQuery.symbol || undefined,
            benchmark: effQuery.benchmark,
            limit: 50,
          },
          ticket.signal,
        );
        if (!isStillCurrent()) return;
        setDrawerSamples(res.samples);
        setDrawerTotal(typeof res.total === 'number' ? res.total : res.samples.length);
        if (res.window) setDrawerWindow(res.window);
      } catch (err) {
        if ((err as { name?: string } | null)?.name === 'AbortError') return;
        if (!isStillCurrent()) return;
        setDrawerError(parseApiError(err, locale).message);
      } finally {
        if (isStillCurrent()) {
          setDrawerLoading(false);
        }
      }
    },
    [appliedSymbol, benchmark, locale, matrixMode, matrixWindow, sentimentFilter],
  );

  // High-DPR Canvas for T-1..T+5 CAR bar chart
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || !data || stageSize.width <= 40 || stageSize.height <= 40) return;

    const windows = data.overview_windows;
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const w = Math.floor(stageSize.width);
    const h = Math.floor(stageSize.height);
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
    const upCol = css.getPropertyValue('--up').trim() || '#FF5252';
    const downCol = css.getPropertyValue('--down').trim() || '#2EE59D';

    ctx.fillStyle = surfaceBg;
    ctx.fillRect(0, 0, w, h);

    if (windows.length === 0) {
      ctx.restore();
      return;
    }

    const padL = 56;
    const padR = 20;
    const padT = 36;
    const padB = 34;
    const plotW = Math.max(40, w - padL - padR);
    const plotH = Math.max(40, h - padT - padB);

    const vals = windows.map((item) => item.mean_car_pct);
    const absMax = Math.max(1.0, ...vals.map((v) => Math.abs(v))) * 1.25;
    const yZero = padT + plotH * 0.5;
    const yOf = (val: number) => yZero - (val / absMax) * (plotH * 0.48);

    // Grid & zero axis
    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 1;
    ctx.font = '11px "JetBrains Mono", monospace';
    for (const tick of [absMax, 0, -absMax]) {
      const y = yOf(tick);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillStyle = inkMuted;
      ctx.fillText(`${tick > 0 ? '+' : ''}${tick.toFixed(1)}%`, 4, y + 4);
    }

    const slotW = plotW / windows.length;
    const barW = Math.max(24, Math.min(64, slotW * 0.46));

    windows.forEach((item, i) => {
      const cx = padL + slotW * (i + 0.5);
      const val = item.mean_car_pct;
      const yVal = yOf(val);
      const barTop = Math.min(yZero, yVal);
      const barH = Math.max(3, Math.abs(yZero - yVal));
      const isSelected = item.window === activeWindow;
      const fillCol = val > 0 ? upCol : val < 0 ? downCol : inkMuted;

      ctx.fillStyle = fillCol;
      ctx.fillRect(cx - barW / 2, barTop, barW, barH);

      if (isSelected) {
        ctx.strokeStyle = accent;
        ctx.lineWidth = 2;
        ctx.strokeRect(cx - barW / 2 - 2, barTop - 2, barW + 4, barH + 4);
      }

      // Value + significance stars
      const lbl = `${val >= 0 ? '+' : ''}${val.toFixed(2)}%${sigStars(item.sig_level)}`;
      ctx.fillStyle = inkCol;
      ctx.font = 'bold 11px "JetBrains Mono", monospace';
      const lblY = val >= 0 ? Math.max(16, barTop - 6) : Math.min(padT + plotH - 4, barTop + barH + 14);
      ctx.fillText(lbl, cx - lbl.length * 3.3, lblY);

      // X-axis label
      const winMeta = WINDOWS.find((wItem) => wItem.key === item.window);
      const winLbl = `${winMeta?.label ?? item.window} (n=${item.sample_count})`;
      ctx.fillStyle = isSelected ? inkCol : inkMuted;
      ctx.font = '11px "JetBrains Mono", monospace';
      ctx.fillText(winLbl, cx - winLbl.length * 3.1, h - 10);
    });

    ctx.restore();
  }, [data, activeWindow, stageSize.width, stageSize.height]);

  const canvasAria = useMemo(() => {
    const valid = data?.valid_sample_count ?? 0;
    const meanCar = activeWindowStats
      ? formatSignedCar(activeWindowStats.mean_car_pct)
      : '—';
    const winLbl = WINDOWS.find((w) => w.key === activeWindow)?.label ?? activeWindow;
    return t('eventStudy.carChartAria', { valid, window: winLbl, car: meanCar });
  }, [data?.valid_sample_count, activeWindowStats, activeWindow, t]);

  return (
    <div
      className="flex flex-1 min-h-0 flex-col gap-3 overflow-y-auto pb-2"
      data-testid="event-study-view"
    >
      {/* Controls bar */}
      <div className="moss-card shrink-0 flex flex-col gap-2.5 p-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <BarChart3 size={16} style={{ color: 'var(--accent-text)' }} className="shrink-0" />
            <div className="min-w-0">
              <h2 className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                {t('eventStudy.title')}
              </h2>
              <p className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                {t('eventStudy.subtitle')}
              </p>
            </div>
          </div>

          <button
            type="button"
            data-testid="event-study-refresh-btn"
            className="btn btn--primary h-7 shrink-0 px-2.5 text-[length:var(--text-xs)]"
            onClick={() => void loadStudy()}
            disabled={loading}
          >
            <RefreshCw size={12} className={loading ? 'spin' : ''} />
            <span>{t('eventStudy.refreshBtn')}</span>
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="seg seg--compact shrink-0" role="tablist" aria-label={t('eventStudy.windowLabel')}>
            {WINDOWS.map((wItem) => (
              <button
                key={wItem.key}
                type="button"
                role="tab"
                aria-selected={matrixWindow === wItem.key}
                data-testid={`event-study-win-${wItem.key}`}
                className="seg__item num"
                data-active={matrixWindow === wItem.key}
                onClick={() => setMatrixWindow(wItem.key)}
              >
                {wItem.label}
              </button>
            ))}
          </div>

          <select
            aria-label={t('eventStudy.benchmarkLabel')}
            data-testid="event-study-benchmark"
            className="input h-7 w-auto min-w-[10.5rem] px-2 font-mono text-[length:var(--text-xs)]"
            value={benchmark}
            onChange={(e) => setBenchmark(e.target.value)}
          >
            {BENCHMARKS.map((b) => (
              <option key={b.id} value={b.id}>
                {b.label}
              </option>
            ))}
          </select>

          <select
            aria-label={t('eventStudy.sentimentLabel')}
            data-testid="event-study-sentiment"
            className="input h-7 w-auto min-w-[7rem] px-2 text-[length:var(--text-xs)]"
            value={sentimentFilter}
            onChange={(e) => setSentimentFilter(e.target.value)}
          >
            <option value="">{t('eventStudy.sentimentAll')}</option>
            <option value="bullish">{t('news.sentBullish')}</option>
            <option value="neutral">{t('news.sentNeutral')}</option>
            <option value="bearish">{t('news.sentBearish')}</option>
          </select>

          <div className="seg seg--compact shrink-0" role="group" aria-label={t('eventStudy.matrixModeLabel')}>
            <button
              type="button"
              data-testid="event-study-mode-sector"
              className="seg__item whitespace-nowrap"
              data-active={matrixMode === 'sector_mcap'}
              onClick={() => setMatrixMode('sector_mcap')}
            >
              {t('eventStudy.matrixSectorMcap')}
            </button>
            <button
              type="button"
              data-testid="event-study-mode-event"
              className="seg__item whitespace-nowrap"
              data-active={matrixMode === 'event_sentiment'}
              onClick={() => setMatrixMode('event_sentiment')}
            >
              {t('eventStudy.matrixEventSentiment')}
            </button>
          </div>

          <input
            type="text"
            aria-label={t('eventStudy.colSymbol')}
            data-testid="event-study-symbol-input"
            className="input h-7 w-[8rem] px-2 font-mono text-[length:var(--text-xs)] uppercase"
            placeholder="600519.SH"
            value={symbolInput}
            onChange={(e) => handleSymbolChange(e.target.value)}
            onCompositionStart={() => {
              isComposingRef.current = true;
            }}
            onCompositionEnd={(e) => {
              isComposingRef.current = false;
              handleSymbolChange(e.currentTarget.value);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && !isComposingRef.current) {
                e.preventDefault();
                if (debounceRef.current !== null) {
                  window.clearTimeout(debounceRef.current);
                  debounceRef.current = null;
                }
                const normalized = symbolInput.trim().toUpperCase();
                if (normalized === appliedSymbol) {
                  void loadStudy(normalized);
                } else {
                  setAppliedSymbol(normalized);
                }
              }
            }}
          />
        </div>
      </div>

      {error && (
        <div
          className="rounded border border-[var(--danger-tint)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--danger-ink)]"
          data-testid={snapshot ? 'event-study-stale-warning' : 'event-study-error'}
        >
          {snapshot
            ? t('eventStudy.staleSnapshotWarn', {
                error,
                benchmark: activeBenchmark,
                window: WINDOWS.find((w) => w.key === activeWindow)?.label ?? activeWindow,
              })
            : error}
        </div>
      )}

      {/* KPI strip */}
      {data && (
        <div className="grid shrink-0 grid-cols-2 gap-3 lg:grid-cols-4">
          <div className="moss-card p-3">
            <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('eventStudy.validSamples')}
            </div>
            <div
              className="mt-1 font-mono text-[length:var(--text-lg)] font-semibold text-[var(--ink)] num"
              data-testid="event-study-valid-count"
            >
              {data.valid_sample_count}
              <span className="ml-1.5 text-[length:var(--text-xs)] font-normal text-[var(--ink-faint)]">
                / {data.total_candidate_events}
              </span>
            </div>
          </div>

          <div className="moss-card p-3">
            <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('eventStudy.bestCarWindow')}
            </div>
            <div className="mt-1 flex items-baseline gap-2 font-mono text-[length:var(--text-lg)] font-semibold num">
              <span
                className={`delta ${
                  (activeWindowStats?.mean_car_pct ?? 0) > 0
                    ? 'delta--up'
                    : (activeWindowStats?.mean_car_pct ?? 0) < 0
                      ? 'delta--down'
                      : 'delta--flat'
                }`}
              >
                {activeWindowStats ? formatSignedCar(activeWindowStats.mean_car_pct) : '—'}
              </span>
              <span className="text-[length:var(--text-xs)] font-normal text-[var(--ink-soft)]">
                {activeWindowStats ? `${activeWindowStats.win_rate_pct.toFixed(1)}%` : '—'}
              </span>
            </div>
          </div>

          <div className="moss-card p-3">
            <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('eventStudy.excludedSuspended')}
            </div>
            <div
              className="mt-1 font-mono text-[length:var(--text-lg)] font-semibold text-[var(--ink)] num"
              data-testid="event-study-suspended-count"
            >
              {data.excluded_suspended_count}
            </div>
          </div>

          <div className="moss-card p-3">
            <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('eventStudy.insufficientBars')}
            </div>
            <div className="mt-1 font-mono text-[length:var(--text-lg)] font-semibold text-[var(--ink)] num">
              {data.insufficient_bars_count}
            </div>
          </div>
        </div>
      )}

      {!loading && data && data.valid_sample_count === 0 ? (
        <div
          className="moss-card flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center"
          data-testid="event-study-empty"
        >
          <BarChart3 size={24} className="text-[var(--ink-faint)]" />
          <h3 className="text-[length:var(--text-base)] font-semibold text-[var(--ink)]">
            {t('eventStudy.emptyTitle')}
          </h3>
          <p className="max-w-[30rem] text-[length:var(--text-xs)] text-[var(--ink-soft)]">
            {t('eventStudy.emptyDesc')}
          </p>
        </div>
      ) : data && !activeWindowStats ? (
        <div
          className="moss-card flex flex-1 flex-col items-center justify-center gap-2 p-8 text-center"
          data-testid="event-study-window-missing"
        >
          <BarChart3 size={24} className="text-[var(--ink-faint)]" />
          <h3 className="text-[length:var(--text-base)] font-semibold text-[var(--ink)]">
            {t('eventStudy.windowMissingTitle', {
              window: WINDOWS.find((w) => w.key === activeWindow)?.label ?? activeWindow,
            })}
          </h3>
          <p className="max-w-[30rem] text-[length:var(--text-xs)] text-[var(--ink-soft)]">
            {t('eventStudy.windowMissingDesc')}
          </p>
        </div>
      ) : data ? (
        <div className="grid shrink-0 grid-cols-1 gap-3 lg:grid-cols-12">
          {/* CAR Distribution Canvas */}
          <div className="moss-card flex flex-col gap-2 p-3 lg:col-span-5">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                {t('eventStudy.carChartTitle')}
              </h3>
              <span
                className="chip chip--quiet font-mono num"
                data-testid="event-study-applied-benchmark"
              >
                {t('eventStudy.appliedQueryBadge', {
                  benchmark: activeBenchmark,
                  window: WINDOWS.find((w) => w.key === activeWindow)?.label ?? activeWindow,
                })}
              </span>
            </div>
            <div
              ref={stageRef}
              className="h-[250px] w-full overflow-hidden rounded border border-[var(--hairline)]"
            >
              <canvas
                ref={canvasRef}
                role="img"
                aria-label={canvasAria}
                data-testid="event-study-car-canvas"
                className="block h-full w-full"
              />
            </div>

            {data.by_event_type.length > 0 && (
              <div className="mt-1 flex flex-col gap-1">
                {data.by_event_type.slice(0, 6).map((grp) => {
                  const win = grp.windows.find((w) => w.window === activeWindow);
                  const car = win?.mean_car_pct ?? null;
                  return (
                    <button
                      key={grp.group_key}
                      type="button"
                      data-testid={`event-study-type-row-${grp.group_key}`}
                      className="flex items-center justify-between rounded border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-1.5 text-left text-[length:var(--text-xs)] hover:border-[var(--accent)]"
                      onClick={() =>
                        void openDrilldown({
                          label: formatNewsEventTypeLabel(grp.group_key, locale),
                          eventType: grp.group_key,
                        })
                      }
                    >
                      <span className="font-medium text-[var(--ink)]">
                        {formatNewsEventTypeLabel(grp.group_key, locale)}{' '}
                        <span className="font-mono text-[var(--ink-faint)] num">
                          ({grp.sample_count})
                        </span>
                      </span>
                      <span
                        className={`font-mono num delta ${
                          car !== null && car > 0
                            ? 'delta--up'
                            : car !== null && car < 0
                              ? 'delta--down'
                              : 'delta--flat'
                        }`}
                      >
                        {car !== null ? formatSignedCar(car) : '—'} {win ? sigStars(win.sig_level) : ''}
                      </span>
                    </button>
                  );
                })}
              </div>
            )}
          </div>

          {/* 2D Matrix Heatmap */}
          <div className="moss-card flex flex-col gap-2.5 p-3 lg:col-span-7">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                {t('eventStudy.heatmapTitle')}
              </h3>
              <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                {t('eventStudy.heatmapHint')}
              </span>
            </div>

            <div className="overflow-x-auto">
              <table
                className="w-full border-collapse text-[length:var(--text-xs)]"
                data-testid="event-study-heatmap-table"
              >
                <thead>
                  <tr>
                    <th className="border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-2 text-left font-semibold text-[var(--ink-soft)]">
                      {activeMatrixMode === 'sector_mcap'
                        ? t('eventStudy.matrixSectorMcap')
                        : t('eventStudy.matrixEventSentiment')}
                    </th>
                    {data.heatmap_cols.map((colKey) => (
                      <th
                        key={colKey}
                        title={colKey}
                        className="border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-2 text-center font-semibold text-[var(--ink)]"
                      >
                        {formatDimLabel(colKey)}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {data.heatmap_rows.map((rowKey) => (
                    <tr key={rowKey}>
                      <th className="whitespace-nowrap border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-2 text-left font-semibold text-[var(--ink)]">
                        {formatDimLabel(rowKey)}
                      </th>
                      {data.heatmap_cols.map((colKey) => {
                        const cell = cellLookup.get(`${rowKey}::${colKey}`);
                        if (!cell) {
                          return (
                            <td
                              key={colKey}
                              className="border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-2 text-center font-mono text-[var(--ink-faint)] num"
                            >
                              —
                            </td>
                          );
                        }
                        const isPos = cell.mean_car_pct > 0;
                        const isNeg = cell.mean_car_pct < 0;
                        const tintBg = isPos
                          ? 'color-mix(in srgb, var(--up) 12%, var(--surface))'
                          : isNeg
                            ? 'color-mix(in srgb, var(--down) 12%, var(--surface))'
                            : 'var(--surface)';
                        return (
                          <td key={colKey} className="border border-[var(--hairline)] p-0">
                            <button
                              type="button"
                              data-testid={`event-study-cell-${rowKey}-${colKey}`}
                              style={{ backgroundColor: tintBg }}
                              className="flex h-full w-full flex-col items-center justify-center gap-0.5 px-2.5 py-2 text-center transition-colors hover:outline hover:outline-1 hover:outline-[var(--accent)]"
                              onClick={() => {
                                const label = `${formatDimLabel(rowKey)} × ${formatDimLabel(colKey)}`;
                                if (activeMatrixMode === 'sector_mcap') {
                                  void openDrilldown({
                                    label,
                                    sector: rowKey,
                                    mcapBucket: colKey,
                                  });
                                } else {
                                  void openDrilldown({
                                    label,
                                    eventType: rowKey,
                                    sentiment: colKey,
                                  });
                                }
                              }}
                            >
                              <span
                                className={`font-mono font-semibold num delta ${
                                  isPos ? 'delta--up' : isNeg ? 'delta--down' : 'delta--flat'
                                }`}
                                title={formatEventSigLabel(cell.sig_level, locale)}
                              >
                                {formatSignedCar(cell.mean_car_pct)} {sigStars(cell.sig_level)}
                              </span>
                              <span className="font-mono text-[length:var(--text-xs)] text-[var(--ink-soft)] num">
                                {t('eventStudy.heatmapSamplesUnit', {
                                  count: cell.sample_count,
                                  win: cell.win_rate_pct.toFixed(0),
                                })}
                                {cell.sample_count < 5 ? ` · ${t('eventStudy.smallSampleTag')}` : ''}
                              </span>
                            </button>
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        </div>
      ) : null}

      <EventStudyDrilldownDrawer
        isOpen={drawerOpen}
        groupLabel={drawerGroupLabel}
        windowKey={drawerWindow}
        samples={drawerSamples}
        totalCount={drawerTotal}
        loading={drawerLoading}
        error={drawerError}
        onClose={closeDrilldown}
        onJumpToChart={onSelectMarketSymbol}
      />
    </div>
  );
};
