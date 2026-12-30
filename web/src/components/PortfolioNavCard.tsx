import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Download, FileText, TrendingUp } from 'lucide-react';
import { exportResearchReport, fetchPortfolioNav } from '../api';
import { useElementSize } from '../hooks/useDisplay';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError } from '../lib/errorMessages';
import { formatMaskedValue } from '../lib/portfolioMask';
import { formatMoneyWithCurrency, formatSignedPct, resolvePortfolioPnlClass } from '../lib/portfolioUtils';
import type {
  ColorScheme,
  PortfolioCostMethod,
  PortfolioCurrencyCode,
  PortfolioNavResponse,
  ResearchReportFormat,
} from '../types';

interface PortfolioNavCardProps {
  accountId: string;
  accountName: string;
  baseCurrency: PortfolioCurrencyCode;
  costMethod: PortfolioCostMethod;
  colorScheme: ColorScheme;
  refreshTick: number;
  maskAmounts?: boolean;
  onSelectTradeDate?: (tradeDate: string) => void;
}

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const PortfolioNavCard: React.FC<PortfolioNavCardProps> = ({
  accountId,
  accountName,
  baseCurrency,
  costMethod,
  colorScheme,
  refreshTick,
  maskAmounts = false,
  onSelectTradeDate,
}) => {
  const { locale, t } = useI18n();
  const [navData, setNavData] = useState<PortfolioNavResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [benchmark, setBenchmark] = useState<string>('000300.SH');
  const [metricView, setMetricView] = useState<'twr' | 'mwr'>('twr');
  const [hoverIdx, setHoverIdx] = useState<number | null>(null);
  const [exportingFmt, setExportingFmt] = useState<ResearchReportFormat | null>(null);

  const { ref: stageRef, size: stageSize } = useElementSize<HTMLDivElement>();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);

  useEffect(() => {
    if (!accountId) {
      setNavData(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setErrorMsg(null);
    void fetchPortfolioNav(accountId, { cost_method: costMethod, benchmark })
      .then((res) => {
        if (!cancelled) {
          setNavData(res);
          setHoverIdx(null);
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setErrorMsg(parseApiError(err, locale).message);
        }
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [accountId, costMethod, benchmark, refreshTick, locale]);

  const series = navData?.series ?? [];

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || stageSize.width <= 40 || stageSize.height <= 40) return;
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
    const inkMuted = css.getPropertyValue('--ink-muted').trim() || '#A3A3A3';
    const accent = css.getPropertyValue('--accent').trim() || '#C8F135';
    const accentText = css.getPropertyValue('--accent-text').trim() || accent;
    const downCol = css.getPropertyValue('--down').trim() || '#2EE59D';
    const ddColor = downCol;

    ctx.fillStyle = surfaceBg;
    ctx.fillRect(0, 0, w, h);

    if (series.length < 1) {
      ctx.restore();
      return;
    }

    const padL = 54;
    const padR = 16;
    const padT = 36;
    const padB = 22;
    const ddH = Math.max(32, Math.floor((h - padT - padB) * 0.24));
    const navH = Math.max(56, h - padT - padB - ddH - 12);
    const plotW = Math.max(40, w - padL - padR);

    const navVals = series.map((p) => p.twr_nav);
    const benchVals = series
      .map((p) => p.benchmark_nav)
      .filter((v): v is number => typeof v === 'number' && Number.isFinite(v));
    const allNav = navVals.concat(benchVals);
    let minNav = Math.min(...allNav, 1.0);
    let maxNav = Math.max(...allNav, 1.0);
    if (Math.abs(maxNav - minNav) < 0.01) {
      minNav -= 0.03;
      maxNav += 0.03;
    } else {
      const span = maxNav - minNav;
      minNav -= span * 0.08;
      maxNav += span * 0.08;
    }

    const xOf = (idx: number) =>
      series.length === 1 ? padL + plotW * 0.5 : padL + (idx / (series.length - 1)) * plotW;
    const yNav = (val: number) => padT + navH - ((val - minNav) / (maxNav - minNav)) * navH;

    // Grid & Y labels
    ctx.strokeStyle = lineCol;
    ctx.lineWidth = 1;
    ctx.font = '11px "JetBrains Mono", monospace';
    ctx.fillStyle = inkMuted;
    for (let i = 0; i <= 3; i++) {
      const frac = i / 3;
      const y = padT + frac * navH;
      const val = maxNav - frac * (maxNav - minNav);
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(w - padR, y);
      ctx.stroke();
      ctx.fillText(val.toFixed(2), 6, y + 4);
    }

    // Baseline 1.00
    const yBase = yNav(1.0);
    if (yBase >= padT && yBase <= padT + navH) {
      ctx.save();
      ctx.setLineDash([4, 4]);
      ctx.strokeStyle = inkMuted;
      ctx.beginPath();
      ctx.moveTo(padL, yBase);
      ctx.lineTo(w - padR, yBase);
      ctx.stroke();
      ctx.restore();
    }

    // Benchmark dashed line
    const hasBench = series.some((p) => p.benchmark_nav != null);
    if (hasBench) {
      ctx.save();
      ctx.strokeStyle = inkMuted;
      ctx.lineWidth = 1.5;
      ctx.setLineDash([5, 4]);
      ctx.beginPath();
      let started = false;
      series.forEach((pt, i) => {
        if (pt.benchmark_nav == null) return;
        const x = xOf(i);
        const y = yNav(pt.benchmark_nav);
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

    // Portfolio NAV curve
    ctx.strokeStyle = accent;
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    series.forEach((pt, i) => {
      const x = xOf(i);
      const y = yNav(pt.twr_nav);
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();

    // Lower drawdown sub-chart
    const ddTop = padT + navH + 12;
    const minDd = Math.min(-1.0, ...series.map((p) => p.drawdown_pct));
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
    series.forEach((pt, i) => {
      const ratio = Math.min(1, Math.max(0, Math.abs(pt.drawdown_pct) / Math.abs(minDd)));
      ctx.lineTo(xOf(i), ddTop + ratio * ddH);
    });
    ctx.lineTo(xOf(series.length - 1), ddTop);
    ctx.closePath();
    ctx.fill();
    ctx.globalAlpha = 1;

    // Dates along bottom
    ctx.fillStyle = inkMuted;
    ctx.fillText(series[0].trade_date, padL, h - 5);
    const endLbl = series[series.length - 1].trade_date;
    ctx.fillText(endLbl, Math.max(padL + 60, w - padR - endLbl.length * 6.8), h - 5);

    // Crosshair
    if (hoverIdx !== null && series[hoverIdx]) {
      const hx = xOf(hoverIdx);
      const hy = yNav(series[hoverIdx].twr_nav);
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
  }, [series, stageSize.width, stageSize.height, hoverIdx, colorScheme]);

  const activePoint = useMemo(
    () => (hoverIdx !== null && series[hoverIdx] ? series[hoverIdx] : series[series.length - 1] ?? null),
    [series, hoverIdx],
  );

  const handleMouseMove = (e: React.MouseEvent<HTMLCanvasElement>) => {
    if (!canvasRef.current || series.length === 0) return;
    const rect = canvasRef.current.getBoundingClientRect();
    const padL = 54;
    const padR = 16;
    const plotW = Math.max(1, rect.width - padL - padR);
    const relX = Math.max(0, Math.min(plotW, e.clientX - rect.left - padL));
    const idx = Math.round((relX / plotW) * Math.max(0, series.length - 1));
    setHoverIdx(idx);
  };

  const handleExportReport = async (format: ResearchReportFormat) => {
    if (!navData) return;
    setExportingFmt(format);
    try {
      const res = await exportResearchReport({
        report_type: 'portfolio',
        format,
        title: `${accountName} Historical NAV (${costMethod.toUpperCase()})`,
        symbol: accountName || accountId,
        basket: [accountId],
        adj_type: 'qfq',
        write_epoch: navData.write_epoch,
        data_snapshot_sha256: '',
        params_used: {
          account_id: accountId,
          cost_method: navData.cost_method,
          base_currency: navData.base_currency,
        },
        language: locale,
        metrics: {
          cost_method: navData.cost_method,
          twr_total_return_pct: `${navData.twr_total_return_pct.toFixed(2)}%`,
          mwr_annualized_pct:
            navData.mwr_annualized_pct != null ? `${navData.mwr_annualized_pct.toFixed(2)}%` : 'N/A',
          max_drawdown_pct: `${navData.max_drawdown_pct.toFixed(2)}%`,
          current_equity_base: `${navData.current_equity_base} ${navData.base_currency}`,
          realized_pnl_base: `${navData.realized_pnl_base} ${navData.base_currency}`,
        },
        series: navData.series.map((p) => ({
          trade_date: p.trade_date,
          twr_nav: p.twr_nav,
          benchmark_nav: p.benchmark_nav,
          drawdown_pct: p.drawdown_pct,
        })),
        trades: [],
      });
      downloadBlob(res.blob, res.filename);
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

  const twrStr = navData ? formatSignedPct(navData.twr_total_return_pct) : '--';
  const mwrStr =
    navData?.mwr_annualized_pct != null ? formatSignedPct(navData.mwr_annualized_pct) : '--';
  const ddStr = navData ? `${navData.max_drawdown_pct.toFixed(2)}%` : '--';

  return (
    <section className="moss-card flex flex-col gap-3 p-4" data-testid="portfolio-nav-card">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--hairline)] pb-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <TrendingUp size={15} style={{ color: 'var(--accent)' }} />
          <h2 className="text-[0.88rem] font-semibold text-[var(--ink)]">
            {t('portfolio.navCardTitle')}
          </h2>
          {navData && (
            <span className="chip chip--quiet font-mono text-[length:var(--text-xs)]">
              {t('portfolio.navEpochTag', { epoch: navData.write_epoch })}
              {navData.cache_hit ? ` · ${t('portfolio.navCacheHit')}` : ''}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="moss-seg" role="group" aria-label={t('portfolio.navCardTitle')}>
            <button
              type="button"
              className="moss-seg__btn text-[length:var(--text-xs)]"
              data-active={metricView === 'twr'}
              onClick={() => setMetricView('twr')}
            >
              {t('portfolio.navTwrTab')}
            </button>
            <button
              type="button"
              className="moss-seg__btn text-[length:var(--text-xs)]"
              data-active={metricView === 'mwr'}
              onClick={() => setMetricView('mwr')}
            >
              {t('portfolio.navMwrTab')}
            </button>
          </div>

          <select
            className="select h-7 w-auto min-w-[9rem] py-0 text-[length:var(--text-xs)] text-[var(--ink)]"
            aria-label={t('portfolio.navBenchmarkLabel')}
            data-testid="portfolio-nav-benchmark"
            value={benchmark}
            onChange={(e) => setBenchmark(e.target.value)}
          >
            <option value="000300.SH">{t('portfolio.navBenchmarkCsi300')}</option>
            <option value="000001.SH">{t('portfolio.navBenchmarkSse')}</option>
            <option value="SPX.US">{t('portfolio.navBenchmarkSpx')}</option>
            <option value="NONE">{t('portfolio.navBenchmarkNone')}</option>
          </select>

          <button
            type="button"
            className="btn btn--quiet h-7 px-2 text-[length:var(--text-xs)]"
            disabled={!navData || exportingFmt !== null}
            onClick={() => void handleExportReport('html')}
            data-testid="portfolio-nav-export-html"
          >
            <FileText size={12} />
            <span>{t('portfolio.navExportHtml')}</span>
          </button>
          <button
            type="button"
            className="btn btn--quiet h-7 px-2 text-[length:var(--text-xs)]"
            disabled={!navData || exportingFmt !== null}
            onClick={() => void handleExportReport('pdf')}
            data-testid="portfolio-nav-export-pdf"
          >
            <Download size={12} />
            <span>{t('portfolio.navExportPdf')}</span>
          </button>
        </div>
      </div>

      {/* Key NAV metrics bar */}
      <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4 selectable">
        <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] px-3 py-2">
          <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {metricView === 'twr' ? t('portfolio.navTwrReturn') : t('portfolio.navMwrXirr')}
          </div>
          <div
            className={`mt-0.5 font-mono text-[length:var(--text-md)] font-semibold num ${resolvePortfolioPnlClass(
              metricView === 'twr' ? navData?.twr_total_return_pct ?? 0 : navData?.mwr_annualized_pct ?? 0,
              colorScheme,
            )}`}
            data-testid="portfolio-nav-headline-return"
          >
            {metricView === 'twr' ? twrStr : mwrStr}
          </div>
        </div>

        <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] px-3 py-2">
          <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('portfolio.navMwrXirr')}
          </div>
          <div className="mt-0.5 font-mono text-[length:var(--text-md)] font-semibold text-[var(--ink)] num">
            {mwrStr}
          </div>
        </div>

        <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] px-3 py-2">
          <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('portfolio.navMaxDrawdown')}
          </div>
          <div className="mt-0.5 font-mono text-[length:var(--text-md)] font-semibold text-[var(--ink)] num">
            {ddStr}
          </div>
        </div>

        <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] px-3 py-2">
          <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('portfolio.navExcessReturn')}
          </div>
          <div
            className={`mt-0.5 font-mono text-[length:var(--text-md)] font-semibold num ${resolvePortfolioPnlClass(
              navData?.excess_return_pct ?? 0,
              colorScheme,
            )}`}
          >
            {navData?.excess_return_pct != null ? formatSignedPct(navData.excess_return_pct) : '--'}
          </div>
        </div>
      </div>

      {errorMsg && (
        <div className="rounded-lg border border-[var(--err-ink)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--err-ink)]">
          {errorMsg}
        </div>
      )}

      {/* High-DPR Canvas plot */}
      <div
        ref={stageRef}
        className="relative h-[15.5rem] w-full overflow-hidden rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)]"
      >
        {series.length > 0 ? (
          <>
            <canvas
              ref={canvasRef}
              className="h-full w-full block cursor-crosshair"
              role="img"
              aria-label={t('portfolio.navCanvasAria', {
                account: accountName || accountId,
                twr: twrStr,
                dd: ddStr,
              })}
              onMouseMove={handleMouseMove}
              onMouseLeave={() => setHoverIdx(null)}
              onClick={() => {
                if (activePoint && onSelectTradeDate) {
                  onSelectTradeDate(activePoint.trade_date);
                }
              }}
            />
            {activePoint && (
              <div
                className="pointer-events-none absolute top-2 right-3 flex flex-wrap items-center gap-3 rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-1 font-mono text-[length:var(--text-xs)] text-[var(--ink-soft)] num"
                data-testid="portfolio-nav-tooltip"
              >
                <span>{activePoint.trade_date}</span>
                <span>NAV {activePoint.twr_nav.toFixed(4)}</span>
                <span>
                  {formatMaskedValue(
                    formatMoneyWithCurrency(activePoint.total_equity, navData?.base_currency || baseCurrency),
                    maskAmounts,
                  )}
                </span>
                <span>DD {activePoint.drawdown_pct.toFixed(2)}%</span>
                {activePoint.benchmark_nav != null && (
                  <span>BM {activePoint.benchmark_nav.toFixed(4)}</span>
                )}
              </div>
            )}
          </>
        ) : (
          <div className="flex h-full items-center justify-center px-4 text-center text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {loading ? '...' : t('portfolio.navEmpty')}
          </div>
        )}
      </div>

      {navData && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 text-[length:var(--text-xs)] text-[var(--ink-faint)] num"
          data-testid="portfolio-nav-basis-note"
        >
          <span>
            {t('portfolio.navBasisNote', {
              start: navData.start_date || '—',
              end: navData.end_date || '—',
              currency: navData.base_currency || baseCurrency,
            })}
            {navData.mwr_annualized_pct == null ? ` · ${t('portfolio.navXirrUnavailable')}` : ''}
          </span>
          {onSelectTradeDate && (
            <span>{t('portfolio.navClickDrillHint')}</span>
          )}
        </div>
      )}

      {/* Attribution breakdown */}
      {navData && (navData.currency_exposure.length > 0 || navData.sector_exposure.length > 0) && (
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 text-[length:var(--text-xs)]">
          <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] p-2.5">
            <div className="mb-1.5 font-semibold text-[var(--ink-soft)]">
              {t('portfolio.navCurrencyAttr')}
            </div>
            <div className="flex flex-wrap gap-2">
              {navData.currency_exposure.map((s) => (
                <span key={s.label} className="chip chip--quiet font-mono num">
                  {s.label} {s.weight_pct.toFixed(1)}%
                </span>
              ))}
            </div>
          </div>
          <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] p-2.5">
            <div className="mb-1.5 font-semibold text-[var(--ink-soft)]">
              {t('portfolio.navSectorAttr')}
            </div>
            <div className="flex flex-wrap gap-2">
              {navData.sector_exposure.slice(0, 6).map((s) => (
                <span key={s.label} className="chip chip--quiet font-mono num">
                  {s.label} {s.weight_pct.toFixed(1)}%
                </span>
              ))}
            </div>
          </div>
        </div>
      )}
    </section>
  );
};
