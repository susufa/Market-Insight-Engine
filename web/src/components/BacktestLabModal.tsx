import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Download,
  FileCode2,
  FileText,
  FlaskConical,
  Loader2,
  Plus,
  Trash2,
  X,
} from 'lucide-react';
import {
  exportResearchReport,
  fetchBacktestTemplates,
  runStrategyBacktest,
} from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import {
  BACKTEST_BLOTTER_DISPLAY_LIMIT,
  diffBacktestFormState,
  formatBacktestModelSummary,
  summarizeBacktestBlotter,
  type BacktestFormStateSnapshot,
} from '../lib/backtestDiff';
import { parseApiError } from '../lib/errorMessages';
import { formatSignedPct, resolvePortfolioPnlClass } from '../lib/portfolioUtils';
import type {
  BacktestAllocationInput,
  BacktestRebalanceFreq,
  BacktestRunResponse,
  BacktestTemplateId,
  BacktestTemplateSpec,
  ColorScheme,
  ResearchReportFormat,
} from '../types';

interface BacktestLabModalProps {
  isOpen: boolean;
  initialSymbol: string;
  colorScheme: ColorScheme;
  onClose: () => void;
}

type BlotterSortKey = 'trade_date' | 'symbol' | 'side' | 'quantity' | 'price' | 'fee' | 'status';

function triggerDownloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

const FALLBACK_TEMPLATES: BacktestTemplateSpec[] = [
  {
    template_id: 'dual_ma',
    name_key: 'backtestTemplateDualMa',
    description_key: 'backtestTemplateDualMaDesc',
    params: [
      { name: 'fast_window', label_key: 'backtestParamFastWindow', type: 'int', default: 10, min_value: 2, max_value: 120 },
      { name: 'slow_window', label_key: 'backtestParamSlowWindow', type: 'int', default: 30, min_value: 5, max_value: 250 },
    ],
  },
  {
    template_id: 'bollinger_breakout',
    name_key: 'backtestTemplateBollinger',
    description_key: 'backtestTemplateBollingerDesc',
    params: [
      { name: 'window', label_key: 'backtestParamWindow', type: 'int', default: 20, min_value: 5, max_value: 120 },
      { name: 'num_std', label_key: 'backtestParamNumStd', type: 'float', default: 2.0, min_value: 0.5, max_value: 4.0 },
    ],
  },
  {
    template_id: 'rsi_mean_reversion',
    name_key: 'backtestTemplateRsi',
    description_key: 'backtestTemplateRsiDesc',
    params: [
      { name: 'period', label_key: 'backtestParamRsiPeriod', type: 'int', default: 14, min_value: 3, max_value: 60 },
      { name: 'oversold', label_key: 'backtestParamRsiOversold', type: 'float', default: 30, min_value: 5, max_value: 49 },
      { name: 'overbought', label_key: 'backtestParamRsiOverbought', type: 'float', default: 70, min_value: 51, max_value: 95 },
    ],
  },
  {
    template_id: 'ai_signal',
    name_key: 'backtestTemplateAiSignal',
    description_key: 'backtestTemplateAiSignalDesc',
    params: [
      { name: 'horizon', label_key: 'backtestParamHorizon', type: 'int', default: 5, min_value: 1, max_value: 60 },
      { name: 'buy_threshold_pct', label_key: 'backtestParamBuyThreshold', type: 'float', default: 0.5, min_value: -5, max_value: 20 },
      { name: 'sell_threshold_pct', label_key: 'backtestParamSellThreshold', type: 'float', default: -0.5, min_value: -20, max_value: 5 },
      { name: 'model_id', label_key: 'backtestParamModelId', type: 'string', default: '' },
    ],
  },
];

export const BacktestLabModal: React.FC<BacktestLabModalProps> = ({
  isOpen,
  initialSymbol,
  colorScheme,
  onClose,
}) => {
  const { locale, t } = useI18n();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const initialFocusRef = useRef<HTMLButtonElement | null>(null);
  useModalBehavior(isOpen, onClose, { containerRef, initialFocusRef });

  const [templates, setTemplates] = useState<BacktestTemplateSpec[]>(FALLBACK_TEMPLATES);
  const [templateId, setTemplateId] = useState<BacktestTemplateId>('dual_ma');
  const [paramValues, setParamValues] = useState<Record<string, string>>({
    fast_window: '10',
    slow_window: '30',
  });
  const [basket, setBasket] = useState<BacktestAllocationInput[]>([]);
  const [newSymbol, setNewSymbol] = useState('');
  const [rebalanceFreq, setRebalanceFreq] = useState<BacktestRebalanceFreq>('daily');
  const [benchmark, setBenchmark] = useState('000300.SH');
  const [initialCapital, setInitialCapital] = useState('100000');
  const [commissionBps, setCommissionBps] = useState('3');
  const [stampDutyBps, setStampDutyBps] = useState('5');
  const [slippageBps, setSlippageBps] = useState('5');
  const [aShareConstraints, setAShareConstraints] = useState(true);

  const [running, setRunning] = useState(false);
  const [exportingFmt, setExportingFmt] = useState<ResearchReportFormat | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [result, setResult] = useState<BacktestRunResponse | null>(null);
  const [lastRunSignature, setLastRunSignature] = useState<string | null>(null);
  const [lastRunSnapshot, setLastRunSnapshot] = useState<BacktestFormStateSnapshot | null>(null);
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [sortKey, setSortKey] = useState<BlotterSortKey>('trade_date');
  const [sortDir, setSortDir] = useState<'asc' | 'desc'>('desc');

  const stageRef = useRef<HTMLDivElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const [boxSize, setBoxSize] = useState({ width: 0, height: 0 });

  useEffect(() => {
    const el = stageRef.current;
    if (!el || !result || !isOpen) return;
    const update = () => {
      const rect = el.getBoundingClientRect();
      const nw = Math.round(rect.width);
      const nh = Math.round(rect.height);
      setBoxSize((prev) => (prev.width === nw && prev.height === nh ? prev : { width: nw, height: nh }));
    };
    update();
    if (typeof ResizeObserver === 'undefined') return;
    const obs = new ResizeObserver(update);
    obs.observe(el);
    return () => obs.disconnect();
  }, [isOpen, result]);

  useEffect(() => {
    if (!isOpen) return;
    if (initialSymbol) {
      setBasket([{ symbol: initialSymbol.toUpperCase(), weight: 1 }]);
    }
    setResult(null);
    setLastRunSignature(null);
    setLastRunSnapshot(null);
    setHoverIdx(null);
    setErrorMsg(null);
    let cancelled = false;
    void fetchBacktestTemplates()
      .then((list) => {
        if (!cancelled && list.length > 0) setTemplates(list);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [isOpen, initialSymbol]);

  const activeTemplate = useMemo(
    () => templates.find((item) => item.template_id === templateId) ?? templates[0],
    [templates, templateId],
  );

  const handleTemplateChange = (nextId: BacktestTemplateId) => {
    setTemplateId(nextId);
    const spec = templates.find((item) => item.template_id === nextId);
    if (spec) {
      const defaults: Record<string, string> = {};
      spec.params.forEach((p) => {
        defaults[p.name] = String(p.default ?? '');
      });
      setParamValues(defaults);
    }
  };

  useEffect(() => {
    const canvas = canvasRef.current;
    const curve = result?.equity_curve ?? [];
    const fallbackRect = stageRef.current?.getBoundingClientRect();
    const w = Math.floor(boxSize.width || fallbackRect?.width || 0);
    const h = Math.floor(boxSize.height || fallbackRect?.height || 0);
    if (!canvas || w <= 40 || h <= 40) return;

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (canvas.width !== Math.floor(w * dpr) || canvas.height !== Math.floor(h * dpr)) {
      canvas.width = Math.floor(w * dpr);
      canvas.height = Math.floor(h * dpr);
    }
    const ctx = canvas.getContext('2d');
    if (!ctx) return;

    ctx.save();
    ctx.scale(dpr, dpr);
    const css = getComputedStyle(document.documentElement);
    const bg = css.getPropertyValue('--surface-sunk').trim() || '#0A0A0A';
    const lineCol = css.getPropertyValue('--line').trim() || '#242424';
    const inkMuted = css.getPropertyValue('--ink-muted').trim() || '#A3A3A3';
    const accent = css.getPropertyValue('--accent').trim() || '#C8F135';
    const accentText = css.getPropertyValue('--accent-text').trim() || accent;
    const downCol = css.getPropertyValue('--down').trim() || '#2EE59D';
    const ddColor = downCol;

    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, w, h);

    if (curve.length < 2) {
      ctx.restore();
      return;
    }

    const padL = 52;
    const padR = 16;
    const padT = 36;
    const padB = 22;
    const ddH = Math.max(36, Math.floor((h - padT - padB) * 0.25));
    const navH = Math.max(64, h - padT - padB - ddH - 12);
    const plotW = Math.max(40, w - padL - padR);

    const navVals = curve.map((p) => p.portfolio_nav);
    const benchVals = curve
      .map((p) => p.benchmark_nav)
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    const allVals = navVals.concat(benchVals);
    let minNav = Math.min(...allVals, 1.0);
    let maxNav = Math.max(...allVals, 1.0);
    const span = Math.max(0.02, maxNav - minNav);
    minNav -= span * 0.08;
    maxNav += span * 0.08;

    const xOf = (idx: number) => padL + (idx / Math.max(1, curve.length - 1)) * plotW;
    const yNav = (v: number) => padT + navH - ((v - minNav) / (maxNav - minNav)) * navH;

    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 1;
    ctx.font = '11px "JetBrains Mono", monospace';
    ctx.fillStyle = inkMuted;
    for (let i = 0; i <= 3; i++) {
      const f = i / 3;
      const y = padT + f * navH;
      const v = maxNav - f * (maxNav - minNav);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillText(v.toFixed(2), 6, y + 4);
    }

    if (curve.some((p) => p.benchmark_nav != null)) {
      ctx.save();
      ctx.strokeStyle = inkMuted;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      let started = false;
      curve.forEach((p, idx) => {
        if (p.benchmark_nav == null) return;
        const x = xOf(idx);
        const y = yNav(p.benchmark_nav);
        if (!started) {
          ctx.moveTo(x, y);
          started = true;
        } else {
          ctx.lineTo(x, y);
        }
      });
      ctx.stroke();
      ctx.restore();
    }

    ctx.strokeStyle = accent;
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    curve.forEach((p, idx) => {
      const x = xOf(idx);
      const y = yNav(p.portfolio_nav);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    const ddTop = padT + navH + 12;
    const minDd = Math.min(-1.0, ...curve.map((p) => p.drawdown_pct));
    ctx.strokeStyle = lineCol;
    ctx.beginPath();
    ctx.moveTo(padL, ddTop);
    ctx.lineTo(w - padR, ddTop);
    ctx.stroke();
    ctx.fillStyle = inkMuted;
    ctx.fillText(`${minDd.toFixed(1)}%`, 6, ddTop + ddH - 2);

    ctx.fillStyle = ddColor;
    ctx.globalAlpha = 0.28;
    ctx.beginPath();
    ctx.moveTo(xOf(0), ddTop);
    curve.forEach((p, idx) => {
      const ratio = Math.min(1, Math.max(0, Math.abs(p.drawdown_pct) / Math.abs(minDd)));
      ctx.lineTo(xOf(idx), ddTop + ratio * ddH);
    });
    ctx.lineTo(xOf(curve.length - 1), ddTop);
    ctx.closePath();
    ctx.fill();
    ctx.globalAlpha = 1;

    ctx.fillStyle = inkMuted;
    ctx.fillText(curve[0].trade_date, padL, h - 5);
    const endDate = curve[curve.length - 1].trade_date;
    ctx.fillText(endDate, Math.max(padL + 60, w - padR - endDate.length * 6.8), h - 5);

    if (hoverIdx !== null && curve[hoverIdx]) {
      const hx = xOf(hoverIdx);
      const hy = yNav(curve[hoverIdx].portfolio_nav);
      ctx.strokeStyle = accentText;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, ddTop + ddH);
      ctx.stroke();
      ctx.fillStyle = accent;
      ctx.beginPath();
      ctx.arc(hx, hy, 3.6, 0, Math.PI * 2);
      ctx.fill();
    }

    ctx.restore();
  }, [result, boxSize.width, boxSize.height, hoverIdx, colorScheme]);

  const currentFormSnapshot: BacktestFormStateSnapshot = useMemo(
    () => ({
      templateId,
      paramValues,
      basket,
      rebalanceFreq,
      benchmark,
      initialCapital,
      commissionBps,
      stampDutyBps,
      slippageBps,
      aShareConstraints,
    }),
    [
      templateId,
      paramValues,
      basket,
      rebalanceFreq,
      benchmark,
      initialCapital,
      commissionBps,
      stampDutyBps,
      slippageBps,
      aShareConstraints,
    ],
  );
  const currentFormSignature = useMemo(
    () => JSON.stringify(currentFormSnapshot),
    [currentFormSnapshot],
  );
  const paramsModifiedSinceRun = Boolean(
    result && lastRunSignature && currentFormSignature !== lastRunSignature,
  );
  const paramDiffs = useMemo(
    () => (paramsModifiedSinceRun ? diffBacktestFormState(lastRunSnapshot, currentFormSnapshot) : []),
    [paramsModifiedSinceRun, lastRunSnapshot, currentFormSnapshot],
  );
  const blotterSummary = useMemo(
    () => summarizeBacktestBlotter(result?.trades ?? [], BACKTEST_BLOTTER_DISPLAY_LIMIT),
    [result?.trades],
  );
  const resultModelSummary = useMemo(
    () => (result ? formatBacktestModelSummary(result) : ''),
    [result],
  );

  const sortedTrades = useMemo(() => {
    const rows = [...(result?.trades ?? [])];
    rows.sort((a, b) => {
      let cmp = 0;
      if (sortKey === 'quantity' || sortKey === 'price' || sortKey === 'fee') {
        cmp = a[sortKey] - b[sortKey];
      } else {
        cmp = String(a[sortKey]).localeCompare(String(b[sortKey]));
      }
      return sortDir === 'asc' ? cmp : -cmp;
    });
    return rows;
  }, [result?.trades, sortKey, sortDir]);

  if (!isOpen) return null;

  const handleAddBasketSymbol = () => {
    const clean = newSymbol.trim().toUpperCase();
    if (!clean || basket.some((b) => b.symbol === clean)) {
      setNewSymbol('');
      return;
    }
    setBasket((prev) => [...prev, { symbol: clean, weight: 1 }]);
    setNewSymbol('');
  };

  const handleRunBacktest = async () => {
    if (basket.length === 0) return;
    setRunning(true);
    setErrorMsg(null);
    try {
      const typedParams: Record<string, number | string> = {};
      activeTemplate?.params.forEach((p) => {
        const raw = paramValues[p.name] ?? String(p.default ?? '');
        const parsed = raw.trim() === '' ? Number.NaN : Number(raw);
        if (p.type === 'int') {
          typedParams[p.name] = Number.isFinite(parsed)
            ? Math.round(parsed)
            : Math.round(Number(p.default));
        } else if (p.type === 'float') {
          typedParams[p.name] = Number.isFinite(parsed) ? parsed : Number(p.default);
        } else {
          typedParams[p.name] = raw.trim();
        }
      });
      const parseNonNeg = (raw: string, fallback: number) => {
        const v = raw.trim() === '' ? Number.NaN : Number(raw);
        return Number.isFinite(v) ? Math.max(0, v) : fallback;
      };
      const capParsed = initialCapital.trim() === '' ? Number.NaN : Number(initialCapital);
      const res = await runStrategyBacktest({
        allocations: basket.map((b) => ({
          symbol: b.symbol,
          weight: Math.max(0.01, Number.isFinite(Number(b.weight)) ? Number(b.weight) : 1),
        })),
        template: templateId,
        params: typedParams,
        rebalance_freq: rebalanceFreq,
        benchmark,
        initial_capital: Number.isFinite(capParsed) ? Math.max(1000, capParsed) : 100000,
        commission_bps: parseNonNeg(commissionBps, 0),
        stamp_duty_bps: parseNonNeg(stampDutyBps, 0),
        slippage_bps: parseNonNeg(slippageBps, 0),
        a_share_constraints: aShareConstraints,
      });
      setResult(res);
      setLastRunSignature(currentFormSignature);
      setLastRunSnapshot(currentFormSnapshot);
      setHoverIdx(null);
    } catch (err) {
      setErrorMsg(parseApiError(err, locale).message);
    } finally {
      setRunning(false);
    }
  };

  const handleExportCsv = () => {
    if (!result) return;
    const header = 'date,symbol,side,quantity,price,gross_amount,fee,slippage_cost,status,reason\n';
    const body = result.trades
      .map(
        (tr) =>
          `${tr.trade_date},${tr.symbol},${tr.side},${tr.quantity},${tr.price},${tr.gross_amount},${tr.fee},${tr.slippage_cost},${tr.status},"${(tr.reason || '').replace(/"/g, '""')}"`,
      )
      .join('\n');
    const blob = new Blob(['\ufeff' + header + body], { type: 'text/csv;charset=utf-8' });
    triggerDownloadBlob(blob, `backtest_${result.template}_${result.end_date}.csv`);
    emitToast({
      message: t('backtest.exportedToast', { format: 'CSV' }),
      variant: 'success',
    });
  };

  const handleExportResearchReport = async (format: ResearchReportFormat) => {
    if (!result) return;
    setExportingFmt(format);
    try {
      // R03/R04: Always bind export to the FROZEN `result` record (never mutated form inputs)
      const frozenSymbols =
        result.basket && result.basket.length > 0
          ? result.basket.map((b) => b.symbol)
          : Object.keys(result.weights_used ?? {});
      const shortSymbol =
        frozenSymbols.length > 2
          ? `${frozenSymbols[0]}+${frozenSymbols.length - 1}`
          : frozenSymbols.join('+') || result.benchmark;
      const resultTpl = templates.find((item) => item.template_id === result.template);
      const resultTplName = resultTpl
        ? t(resultTpl.name_key as TranslationKey)
        : result.template;
      const firstModel = result.model_provenance[0];
      const out = await exportResearchReport({
        report_type: 'backtest',
        format,
        title: `${shortSymbol} · ${resultTplName}${result.run_id ? ` (${result.run_id})` : ''}`,
        symbol: shortSymbol,
        basket: frozenSymbols,
        run_id: result.run_id,
        engine_version: result.engine_version,
        adj_type: result.adj_type,
        write_epoch: result.write_epoch,
        data_snapshot_sha256: result.data_snapshot_sha256,
        model_id: firstModel ? String(firstModel.model_id || '') : '',
        model_sha256: firstModel ? String(firstModel.sha256 || '') : '',
        model_provenance: result.model_provenance,
        params_used: result.params_used,
        language: locale,
        metrics: {
          total_return_pct: `${result.metrics.total_return_pct.toFixed(2)}%`,
          cagr_pct: `${result.metrics.cagr_pct.toFixed(2)}%`,
          sharpe_ratio: result.metrics.sharpe_ratio.toFixed(2),
          sortino_ratio:
            result.metrics.sortino_computable === false
              ? 'N/A'
              : result.metrics.sortino_ratio.toFixed(2),
          max_drawdown_pct: `${result.metrics.max_drawdown_pct.toFixed(2)}%`,
          calmar_ratio: result.metrics.calmar_ratio.toFixed(2),
          win_rate_pct: `${result.metrics.win_rate_pct.toFixed(1)}%`,
          profit_factor: result.metrics.profit_factor.toFixed(2),
          turnover_pct: `${result.metrics.turnover_pct.toFixed(1)}%`,
          total_fees: result.metrics.total_fees.toFixed(2),
        },
        series: result.equity_curve.map((pt) => ({
          trade_date: pt.trade_date,
          portfolio_nav: pt.portfolio_nav,
          benchmark_nav: pt.benchmark_nav,
          drawdown_pct: pt.drawdown_pct,
        })),
        trades: result.trades.map((tr) => ({ ...tr })),
      });
      triggerDownloadBlob(out.blob, out.filename);
      emitToast({
        message: t('backtest.exportedToast', { format: format.toUpperCase() }),
        variant: 'success',
      });
    } catch (err) {
      emitToast({ message: parseApiError(err, locale).message, variant: 'error' });
    } finally {
      setExportingFmt(null);
    }
  };

  const activePoint =
    hoverIdx !== null && result?.equity_curve[hoverIdx]
      ? result.equity_curve[hoverIdx]
      : result?.equity_curve[result.equity_curve.length - 1] ?? null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--scrim-bg)] p-3 sm:p-5"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={containerRef}
        role="dialog"
        aria-modal="true"
        aria-label={t('backtest.modalTitle')}
        className="flex max-h-[92vh] w-full max-w-[76rem] flex-col overflow-hidden rounded-xl border border-[var(--line)] bg-[var(--surface)] shadow-[var(--shadow-dialog)]"
        data-testid="backtest-lab-modal"
      >
        <div className="flex items-center justify-between gap-3 border-b border-[var(--hairline)] px-5 py-3.5">
          <div>
            <div className="flex items-center gap-2">
              <FlaskConical size={16} style={{ color: 'var(--accent)' }} />
              <h2 className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                {t('backtest.modalTitle')}
              </h2>
            </div>
            <p className="mt-0.5 text-[length:var(--text-xs)] text-[var(--ink-muted)]">
              {t('backtest.modalSubtitle')}
            </p>
          </div>
          <button
            ref={initialFocusRef}
            type="button"
            className="icon-btn"
            aria-label={t('pred.settingsClose')}
            onClick={onClose}
          >
            <X size={15} />
          </button>
        </div>

        <div className="grid flex-1 min-h-0 grid-cols-1 gap-4 overflow-y-auto p-5 lg:grid-cols-[20rem_minmax(0,1fr)]">
          {/* Left control column */}
          <div className="space-y-3.5 rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] p-3.5">
            <div>
              <div className="mb-1.5 text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                {t('backtest.basketLabel')}
              </div>
              <div className="flex gap-1.5">
                <input
                  type="text"
                  className="field h-8 flex-1 font-mono text-[length:var(--text-xs)] uppercase"
                  placeholder={t('backtest.addSymbolPlaceholder')}
                  value={newSymbol}
                  onChange={(e) => setNewSymbol(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      handleAddBasketSymbol();
                    }
                  }}
                />
                <button
                  type="button"
                  className="btn btn--quiet h-8 px-2.5 text-[length:var(--text-xs)]"
                  onClick={handleAddBasketSymbol}
                >
                  <Plus size={12} />
                  <span>{t('backtest.addSymbolBtn')}</span>
                </button>
              </div>
              <div className="mt-2 space-y-1.5">
                {basket.map((item) => (
                  <div
                    key={item.symbol}
                    className="flex items-center justify-between gap-2 rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-1 text-[length:var(--text-xs)]"
                  >
                    <span className="font-mono font-semibold text-[var(--ink)]">{item.symbol}</span>
                    <div className="flex items-center gap-1.5">
                      <input
                        type="number"
                        min="0.1"
                        step="0.5"
                        className="field h-7 w-16 text-right font-mono text-[length:var(--text-xs)]"
                        value={item.weight}
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          setBasket((prev) =>
                            prev.map((row) =>
                              row.symbol === item.symbol ? { ...row, weight: v } : row,
                            ),
                          );
                        }}
                      />
                      {basket.length > 1 && (
                        <button
                          type="button"
                          className="icon-btn h-6 w-6"
                          aria-label={`Remove ${item.symbol}`}
                          onClick={() =>
                            setBasket((prev) => prev.filter((row) => row.symbol !== item.symbol))
                          }
                        >
                          <Trash2 size={12} />
                        </button>
                      )}
                    </div>
                  </div>
                ))}
              </div>
            </div>

            <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              <span className="font-semibold text-[var(--ink)]">{t('backtest.templateLabel')}</span>
              <select
                className="select h-8 py-0 text-[length:var(--text-xs)] text-[var(--ink)]"
                value={templateId}
                onChange={(e) => handleTemplateChange(e.target.value as BacktestTemplateId)}
                data-testid="backtest-template-select"
              >
                {templates.map((tpl) => (
                  <option key={tpl.template_id} value={tpl.template_id}>
                    {t(tpl.name_key as TranslationKey)}
                  </option>
                ))}
              </select>
              {activeTemplate && (
                <span className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
                  {t(activeTemplate.description_key as TranslationKey)}
                </span>
              )}
            </label>

            {activeTemplate && (
              <div className="grid grid-cols-2 gap-2">
                {activeTemplate.params.map((param) => (
                  <label
                    key={param.name}
                    className={`flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)] ${
                      param.type === 'string' ? 'col-span-2' : ''
                    }`}
                  >
                    <span>{t(param.label_key as TranslationKey)}</span>
                    <input
                      type={param.type === 'string' ? 'text' : 'number'}
                      step={param.type === 'float' ? '0.1' : '1'}
                      className="field h-8 font-mono text-[length:var(--text-xs)]"
                      value={paramValues[param.name] ?? String(param.default ?? '')}
                      onChange={(e) =>
                        setParamValues((prev) => ({ ...prev, [param.name]: e.target.value }))
                      }
                    />
                  </label>
                ))}
              </div>
            )}

            <div className="grid grid-cols-2 gap-2">
              <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <span>{t('backtest.freqLabel')}</span>
                <select
                  className="select h-8 py-0 text-[length:var(--text-xs)] text-[var(--ink)]"
                  value={rebalanceFreq}
                  onChange={(e) => setRebalanceFreq(e.target.value as BacktestRebalanceFreq)}
                >
                  <option value="daily">{t('backtest.freqDaily')}</option>
                  <option value="weekly">{t('backtest.freqWeekly')}</option>
                  <option value="monthly">{t('backtest.freqMonthly')}</option>
                </select>
              </label>
              <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <span>{t('backtest.benchmarkLabel')}</span>
                <select
                  className="select h-8 py-0 text-[length:var(--text-xs)] text-[var(--ink)]"
                  value={benchmark}
                  onChange={(e) => setBenchmark(e.target.value)}
                >
                  <option value="000300.SH">000300.SH</option>
                  <option value="000001.SH">000001.SH</option>
                  <option value="SPX.US">SPX.US</option>
                  <option value="NONE">NONE</option>
                </select>
              </label>
              <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <span>{t('backtest.initialCapLabel')}</span>
                <input
                  type="number"
                  className="field h-8 font-mono text-[length:var(--text-xs)]"
                  value={initialCapital}
                  onChange={(e) => setInitialCapital(e.target.value)}
                />
              </label>
              <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <span>{t('backtest.commBpsLabel')}</span>
                <input
                  type="number"
                  className="field h-8 font-mono text-[length:var(--text-xs)]"
                  value={commissionBps}
                  onChange={(e) => setCommissionBps(e.target.value)}
                />
              </label>
              <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <span>{t('backtest.stampBpsLabel')}</span>
                <input
                  type="number"
                  className="field h-8 font-mono text-[length:var(--text-xs)]"
                  value={stampDutyBps}
                  onChange={(e) => setStampDutyBps(e.target.value)}
                />
              </label>
              <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <span>{t('backtest.slipBpsLabel')}</span>
                <input
                  type="number"
                  className="field h-8 font-mono text-[length:var(--text-xs)]"
                  value={slippageBps}
                  onChange={(e) => setSlippageBps(e.target.value)}
                />
              </label>
            </div>

            <label className="flex items-start gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              <input
                type="checkbox"
                checked={aShareConstraints}
                onChange={(e) => setAShareConstraints(e.target.checked)}
                className="mt-0.5"
              />
              <span>{t('backtest.aShareConstraints')}</span>
            </label>

            <button
              type="button"
              className="btn btn--primary h-9 w-full justify-center text-[length:var(--text-xs)] font-semibold"
              disabled={running || basket.length === 0}
              onClick={() => void handleRunBacktest()}
              data-testid="backtest-run-btn"
            >
              {running ? <Loader2 size={14} className="spin" /> : <Activity size={14} />}
              <span>{running ? t('backtest.runningBtn') : t('backtest.runBtn')}</span>
            </button>
          </div>

          {/* Right analytics & blotter column */}
          <div className="flex min-w-0 flex-col gap-3">
            {errorMsg && (
              <div className="rounded-lg border border-[var(--err-ink)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--err-ink)]">
                {errorMsg}
              </div>
            )}

            {result ? (
              <>
                {paramsModifiedSinceRun && (
                  <div
                    className="flex flex-col gap-1 rounded-lg border border-[var(--warn-border,var(--line))] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--warn-ink,var(--ink-soft))]"
                    data-testid="backtest-stale-params-banner"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span>{t('backtest.staleParamsBanner')}</span>
                      <button
                        type="button"
                        className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                        disabled={running || basket.length === 0}
                        onClick={() => void handleRunBacktest()}
                      >
                        {t('backtest.rerunBtn')}
                      </button>
                    </div>
                    {paramDiffs.length > 0 && (
                      <div className="flex flex-wrap gap-1.5 font-mono text-[var(--ink-soft)]" data-testid="backtest-param-diff">
                        {paramDiffs.map((d) => (
                          <span key={d.field} className="chip chip--quiet">
                            {d.field}: {d.previous} → {d.current}
                          </span>
                        ))}
                      </div>
                    )}
                  </div>
                )}
                <div
                  className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-1.5 font-mono text-[length:var(--text-xs)] text-[var(--ink-faint)] num"
                  data-testid="backtest-run-provenance"
                >
                  <span>
                    {result.start_date} ~ {result.end_date}
                  </span>
                  <span>
                    BM={result.benchmark === 'NONE' ? t('portfolio.navBenchmarkNone') : result.benchmark}
                  </span>
                  <span>
                    {t('backtest.initialCapLabel')}={result.initial_capital.toLocaleString('en-US')}
                    {result.currency ? ` ${result.currency}` : ''}
                  </span>
                  {resultModelSummary && <span>model={resultModelSummary}</span>}
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2 text-[length:var(--text-xs)] text-[var(--ink-muted)] font-mono">
                    {result.run_id && <span className="chip chip--quiet">run={result.run_id}</span>}
                    <span className="chip chip--quiet">adj={result.adj_type}</span>
                    <span className="chip chip--quiet">epoch={result.write_epoch}</span>
                    <span className="chip chip--quiet">
                      sha256={result.data_snapshot_sha256.slice(0, 12)}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <button
                      type="button"
                      className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                      onClick={handleExportCsv}
                    >
                      <Download size={12} />
                      <span>{t('backtest.exportCsvBtn')}</span>
                    </button>
                    <button
                      type="button"
                      className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                      disabled={exportingFmt !== null}
                      onClick={() => void handleExportResearchReport('markdown')}
                    >
                      <FileCode2 size={12} />
                      <span>{t('backtest.exportMdBtn')}</span>
                    </button>
                    <button
                      type="button"
                      className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                      disabled={exportingFmt !== null}
                      onClick={() => void handleExportResearchReport('html')}
                      data-testid="backtest-export-html-btn"
                    >
                      <FileText size={12} />
                      <span>{t('backtest.exportHtmlBtn')}</span>
                    </button>
                    <button
                      type="button"
                      className="btn btn--primary h-7 px-2.5 text-[length:var(--text-xs)]"
                      disabled={exportingFmt !== null}
                      onClick={() => void handleExportResearchReport('pdf')}
                      data-testid="backtest-export-pdf-btn"
                    >
                      <Download size={12} />
                      <span>{t('backtest.exportPdfBtn')}</span>
                    </button>
                  </div>
                </div>

                {/* KPI Strip */}
                <div className="grid grid-cols-3 gap-2 sm:grid-cols-6 selectable">
                  {[
                    {
                      label: t('backtest.metricTotalRet'),
                      val: formatSignedPct(result.metrics.total_return_pct),
                      cls: resolvePortfolioPnlClass(result.metrics.total_return_pct, colorScheme),
                    },
                    { label: t('backtest.metricCagr'), val: formatSignedPct(result.metrics.cagr_pct), cls: '' },
                    { label: t('backtest.metricSharpe'), val: result.metrics.sharpe_ratio.toFixed(2), cls: '' },
                    { label: t('backtest.metricMaxDd'), val: `${result.metrics.max_drawdown_pct.toFixed(2)}%`, cls: '' },
                    { label: t('backtest.metricWinRate'), val: `${result.metrics.win_rate_pct.toFixed(1)}%`, cls: '' },
                    {
                      label: t('backtest.metricTradesCount'),
                      val: `${result.metrics.trade_count} / ${result.metrics.blocked_trade_count}`,
                      cls: '',
                    },
                  ].map((kpi) => (
                    <div
                      key={kpi.label}
                      className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-2"
                    >
                      <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)] truncate">
                        {kpi.label}
                      </div>
                      <div className={`mt-0.5 font-mono text-[length:var(--text-sm)] font-semibold num ${kpi.cls}`}>
                        {kpi.val}
                      </div>
                    </div>
                  ))}
                </div>

                {/* Canvas */}
                <div
                  ref={stageRef}
                  className="relative h-[14.5rem] w-full overflow-hidden rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)]"
                >
                  <canvas
                    ref={canvasRef}
                    className="block h-full w-full cursor-crosshair"
                    role="img"
                    aria-label={t('backtest.canvasAria', {
                      template: t(activeTemplate.name_key as TranslationKey),
                      ret: formatSignedPct(result.metrics.total_return_pct),
                      sharpe: result.metrics.sharpe_ratio.toFixed(2),
                      dd: `${result.metrics.max_drawdown_pct.toFixed(2)}%`,
                    })}
                    onMouseMove={(e) => {
                      if (!canvasRef.current || result.equity_curve.length < 2) return;
                      const rect = canvasRef.current.getBoundingClientRect();
                      const plotW = Math.max(1, rect.width - 68);
                      const rel = Math.max(0, Math.min(plotW, e.clientX - rect.left - 52));
                      setHoverIdx(
                        Math.round((rel / plotW) * (result.equity_curve.length - 1)),
                      );
                    }}
                    onMouseLeave={() => setHoverIdx(null)}
                  />
                  {activePoint && (
                    <div className="pointer-events-none absolute top-2 right-3 flex flex-wrap gap-3 rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-1 font-mono text-[length:var(--text-xs)] text-[var(--ink-soft)] num">
                      <span>{activePoint.trade_date}</span>
                      <span>NAV {activePoint.portfolio_nav.toFixed(4)}</span>
                      <span>DD {activePoint.drawdown_pct.toFixed(2)}%</span>
                      {activePoint.benchmark_nav != null && (
                        <span>BM {activePoint.benchmark_nav.toFixed(4)}</span>
                      )}
                    </div>
                  )}
                </div>

                {/* Trade Blotter */}
                <div className="flex flex-wrap items-center justify-between gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  <span className="font-semibold text-[var(--ink)]">{t('backtest.blotterTitle')}</span>
                  <span className="font-mono num" data-testid="backtest-blotter-count">
                    {t('backtest.blotterCountSummary', {
                      shown: blotterSummary.displayedTrades,
                      total: blotterSummary.totalTrades,
                      blocked: blotterSummary.blockedCount,
                    })}
                    {' · '}
                    {t('backtest.metricTotalFees')}: {result.metrics.total_fees.toFixed(2)} ·{' '}
                    {t('backtest.metricTurnover')}: {result.metrics.turnover_pct.toFixed(1)}%
                  </span>
                </div>
                <div className="max-h-[12rem] overflow-auto rounded-lg border border-[var(--hairline)] selectable">
                  <table className="w-full text-left font-mono text-[length:var(--text-xs)] num">
                    <thead className="sticky top-0 border-b border-[var(--hairline)] bg-[var(--surface-sunk)] text-[var(--ink-muted)]">
                      <tr>
                        {(
                          [
                            ['trade_date', t('backtest.colDate')],
                            ['symbol', t('backtest.colSymbol')],
                            ['side', t('backtest.colSide')],
                            ['quantity', t('backtest.colQty')],
                            ['price', t('backtest.colPrice')],
                            ['fee', t('backtest.colFee')],
                            ['status', t('backtest.colStatus')],
                          ] as Array<[BlotterSortKey, string]>
                        ).map(([k, lbl]) => (
                          <th key={k} className="px-2.5 py-1.5">
                            <button
                              type="button"
                              className="font-semibold hover:text-[var(--ink)]"
                              onClick={() => {
                                if (sortKey === k) {
                                  setSortDir((prev) => (prev === 'asc' ? 'desc' : 'asc'));
                                } else {
                                  setSortKey(k);
                                  setSortDir('desc');
                                }
                              }}
                            >
                              {lbl}
                            </button>
                          </th>
                        ))}
                        <th className="px-2.5 py-1.5 font-semibold">{t('backtest.colReason')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sortedTrades.slice(0, BACKTEST_BLOTTER_DISPLAY_LIMIT).map((tr, i) => (
                        <tr key={`${tr.trade_date}-${tr.symbol}-${i}`} className="border-b border-[var(--hairline)]">
                          <td className="px-2.5 py-1.5">{tr.trade_date}</td>
                          <td className="px-2.5 py-1.5 font-semibold text-[var(--ink)]">{tr.symbol}</td>
                          <td className="px-2.5 py-1.5">{tr.side}</td>
                          <td className="px-2.5 py-1.5">{tr.quantity}</td>
                          <td className="px-2.5 py-1.5">{tr.price.toFixed(2)}</td>
                          <td className="px-2.5 py-1.5">{tr.fee.toFixed(2)}</td>
                          <td className="px-2.5 py-1.5">{tr.status}</td>
                          <td className="px-2.5 py-1.5 font-sans text-[var(--ink-faint)]">{tr.reason || '—'}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            ) : (
              <div className="flex flex-1 min-h-[24rem] items-center justify-center rounded-lg border border-dashed border-[var(--line)] bg-[var(--surface-sunk)] px-6 text-center text-[length:var(--text-xs)] text-[var(--ink-muted)]">
                {t('backtest.emptyHint')}
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
};
