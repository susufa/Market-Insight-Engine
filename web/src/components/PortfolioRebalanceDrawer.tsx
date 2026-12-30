import React, { useEffect, useMemo, useRef, useState } from 'react';
import { Copy, Scale, X } from 'lucide-react';
import { previewPortfolioRebalance } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError } from '../lib/errorMessages';
import { formatMoneyWithCurrency } from '../lib/portfolioUtils';
import type {
  PortfolioCurrencyCode,
  PortfolioPosition,
  PortfolioRebalanceResponse,
} from '../types';

interface PortfolioRebalanceDrawerProps {
  isOpen: boolean;
  accountId: string;
  accountName?: string;
  baseCurrency: PortfolioCurrencyCode;
  positions: PortfolioPosition[];
  onClose: () => void;
}

export const PortfolioRebalanceDrawer: React.FC<PortfolioRebalanceDrawerProps> = ({
  isOpen,
  accountId,
  accountName,
  baseCurrency,
  positions,
  onClose,
}) => {
  const { locale, t } = useI18n();
  const containerRef = useRef<HTMLDivElement | null>(null);
  const initialFocusRef = useRef<HTMLButtonElement | null>(null);
  useModalBehavior(isOpen, onClose, { containerRef, initialFocusRef });

  const [weights, setWeights] = useState<Record<string, string>>({});
  const [cashDelta, setCashDelta] = useState('0');
  const [feeRateBps, setFeeRateBps] = useState('3');
  const [minFee, setMinFee] = useState('5');
  const [enforceLot, setEnforceLot] = useState(true);
  const [dcaPeriods, setDcaPeriods] = useState('1');
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [result, setResult] = useState<PortfolioRebalanceResponse | null>(null);

  useEffect(() => {
    if (!isOpen) return;
    const rawVals = positions.map((p) => Math.max(0, Number(p.weight_pct) || 0));
    const total = rawVals.reduce((a, b) => a + b, 0);
    const scale = total > 100 ? 100 / total : 1;
    const init: Record<string, string> = {};
    positions.forEach((p, idx) => {
      init[p.symbol] = (rawVals[idx] * scale).toFixed(1);
    });
    setWeights(init);
    setResult(null);
    setErrorMsg(null);
  }, [isOpen, positions]);

  const targetSum = useMemo(
    () =>
      Object.values(weights).reduce((acc, v) => {
        const n = Number(v);
        return acc + (Number.isFinite(n) && n > 0 ? n : 0);
      }, 0),
    [weights],
  );

  if (!isOpen) return null;

  const handleEqualWeights = () => {
    if (positions.length === 0) return;
    const each = (100 / positions.length).toFixed(2);
    const next: Record<string, string> = {};
    positions.forEach((p) => {
      next[p.symbol] = each;
    });
    setWeights(next);
  };

  const handlePreview = async () => {
    if (!accountId || positions.length === 0) return;
    setLoading(true);
    setErrorMsg(null);
    try {
      const targets = Object.entries(weights).map(([symbol, raw]) => ({
        symbol,
        target_weight_pct: Math.max(0, Math.min(100, Number(raw) || 0)),
      }));
      const res = await previewPortfolioRebalance(accountId, {
        targets,
        cash_delta: cashDelta || '0',
        fee_rate_bps: Math.max(0, Number(feeRateBps) || 0),
        min_fee: Math.max(0, Number(minFee) || 0),
        enforce_lot_size: enforceLot,
        dca_periods: Math.max(1, Math.min(60, Math.round(Number(dcaPeriods) || 1))),
      });
      setResult(res);
    } catch (err) {
      setErrorMsg(parseApiError(err, locale).message);
    } finally {
      setLoading(false);
    }
  };

  const handleCopyOrders = async () => {
    if (!result) return;
    const lines = result.orders.map(
      (o) =>
        `${o.symbol} | ${o.action} | qty=${o.suggested_qty} | px=${o.latest_price} | target=${o.target_weight_pct}% -> post=${o.post_trade_weight_pct}% | dca=${o.dca_qty_per_period}`,
    );
    try {
      await navigator.clipboard.writeText(lines.join('\n'));
      emitToast({ message: t('portfolio.rebalanceCopiedToast'), variant: 'success' });
    } catch {
      emitToast({ message: lines.join('; '), variant: 'info' });
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-end bg-[var(--scrim-bg)]"
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={containerRef}
        role="dialog"
        aria-modal="true"
        aria-label={t('portfolio.rebalanceTitle')}
        className="flex h-full w-full max-w-[46rem] flex-col border-l border-[var(--line)] bg-[var(--surface)] shadow-[var(--shadow-drawer)]"
        data-testid="portfolio-rebalance-drawer"
      >
        <div className="flex items-center justify-between border-b border-[var(--hairline)] px-5 py-3.5">
          <div className="flex items-center gap-2">
            <Scale size={16} style={{ color: 'var(--accent)' }} />
            <h2 className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
              {t('portfolio.rebalanceTitle')}
            </h2>
            {accountName && (
              <span className="chip chip--quiet font-mono text-[length:var(--text-xs)]" data-testid="rebalance-account-badge">
                {accountName} ({baseCurrency})
              </span>
            )}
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

        <div className="flex-1 overflow-y-auto px-5 py-4 space-y-4">
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
            <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              <span>{t('portfolio.rebalanceCashDelta', { currency: baseCurrency })}</span>
              <input
                type="number"
                className="field font-mono text-[length:var(--text-xs)]"
                value={cashDelta}
                onChange={(e) => setCashDelta(e.target.value)}
                data-testid="rebalance-cash-delta"
              />
            </label>
            <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              <span>{t('portfolio.rebalanceFeeBps')}</span>
              <input
                type="number"
                min="0"
                step="0.5"
                className="field font-mono text-[length:var(--text-xs)]"
                value={feeRateBps}
                onChange={(e) => setFeeRateBps(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              <span>{t('portfolio.rebalanceMinFee')}</span>
              <input
                type="number"
                min="0"
                className="field font-mono text-[length:var(--text-xs)]"
                value={minFee}
                onChange={(e) => setMinFee(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              <span>{t('portfolio.rebalanceDcaPeriods')}</span>
              <input
                type="number"
                min="1"
                max="60"
                className="field font-mono text-[length:var(--text-xs)]"
                value={dcaPeriods}
                onChange={(e) => setDcaPeriods(e.target.value)}
                data-testid="rebalance-dca-periods"
              />
            </label>
          </div>

          <label className="flex items-center gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
            <input
              type="checkbox"
              checked={enforceLot}
              onChange={(e) => setEnforceLot(e.target.checked)}
            />
            <span>{t('portfolio.rebalanceLotRound')}</span>
          </label>

          {/* Target weight inputs */}
          <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface-sunk)] p-3">
            <div className="mb-2 flex items-center justify-between text-[length:var(--text-xs)]">
              <span className="font-semibold text-[var(--ink)]">
                {t('portfolio.rebalanceTargetWeight')} · Sum:{' '}
                <span className="font-mono num">{targetSum.toFixed(2)}%</span>
              </span>
              <button
                type="button"
                className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                onClick={handleEqualWeights}
              >
                {t('portfolio.rebalanceEqualWeight')}
              </button>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {positions.map((pos) => (
                <label
                  key={pos.symbol}
                  className="flex items-center justify-between gap-2 rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-1.5 text-[length:var(--text-xs)]"
                >
                  <span className="font-mono font-semibold text-[var(--ink)]">{pos.symbol}</span>
                  <input
                    type="number"
                    min="0"
                    max="100"
                    step="0.5"
                    className="field h-7 w-20 text-right font-mono text-[length:var(--text-xs)]"
                    value={weights[pos.symbol] ?? '0'}
                    onChange={(e) =>
                      setWeights((prev) => ({ ...prev, [pos.symbol]: e.target.value }))
                    }
                  />
                </label>
              ))}
            </div>
          </div>

          <div className="flex items-center justify-end gap-2">
            <button
              type="button"
              className="btn btn--primary h-8 px-4 text-[length:var(--text-xs)]"
              disabled={loading || positions.length === 0}
              onClick={() => void handlePreview()}
              data-testid="rebalance-run-btn"
            >
              {t('portfolio.rebalanceRunPreview')}
            </button>
          </div>

          {errorMsg && (
            <div className="rounded-lg border border-[var(--err-ink)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--err-ink)]">
              {errorMsg}
            </div>
          )}

          {result && (
            <div className="space-y-3" data-testid="rebalance-result-panel">
              {result.warnings.length > 0 && (
                <div className="rounded-lg border border-[var(--warn-ink)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--warn-ink)]">
                  {result.warnings.join(' ')}
                </div>
              )}
              <div className="flex flex-wrap items-center justify-between gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)] font-mono num selectable">
                <span>
                  {t('portfolio.rebalanceProjectedCash', {
                    cash: formatMoneyWithCurrency(result.projected_cash_base, baseCurrency),
                    fee: formatMoneyWithCurrency(result.total_estimated_fee_base, baseCurrency),
                  })}
                </span>
                <button
                  type="button"
                  className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                  onClick={() => void handleCopyOrders()}
                >
                  <Copy size={12} />
                  <span>{t('portfolio.rebalanceCopyOrders')}</span>
                </button>
              </div>
              <div className="overflow-x-auto rounded-lg border border-[var(--hairline)] selectable">
                <table className="w-full text-left font-mono text-[length:var(--text-xs)] num">
                  <thead className="border-b border-[var(--hairline)] bg-[var(--surface-sunk)] text-[var(--ink-muted)]">
                    <tr>
                      <th className="px-2.5 py-2">{t('portfolio.rebalanceColSymbol')}</th>
                      <th className="px-2.5 py-2">{t('portfolio.rebalanceColAction')}</th>
                      <th className="px-2.5 py-2 text-right">{t('portfolio.rebalanceColCurrentW')}</th>
                      <th className="px-2.5 py-2 text-right">{t('portfolio.rebalanceColTargetW')}</th>
                      <th className="px-2.5 py-2 text-right">{t('portfolio.rebalanceColPostW')}</th>
                      <th className="px-2.5 py-2 text-right">{t('portfolio.rebalanceColQty')}</th>
                      <th className="px-2.5 py-2 text-right">{t('portfolio.rebalanceColDcaQty')}</th>
                      <th className="px-2.5 py-2 text-right">{t('portfolio.rebalanceColEstAmt')}</th>
                      <th className="px-2.5 py-2 text-right">{t('portfolio.rebalanceColFee')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {result.orders.map((ord) => (
                      <tr key={ord.symbol} className="border-b border-[var(--hairline)]">
                        <td className="px-2.5 py-1.5 font-semibold text-[var(--ink)]">{ord.symbol}</td>
                        <td className="px-2.5 py-1.5">{ord.action}</td>
                        <td className="px-2.5 py-1.5 text-right">{ord.current_weight_pct.toFixed(1)}%</td>
                        <td className="px-2.5 py-1.5 text-right">{ord.target_weight_pct.toFixed(1)}%</td>
                        <td className="px-2.5 py-1.5 text-right">{ord.post_trade_weight_pct.toFixed(1)}%</td>
                        <td className="px-2.5 py-1.5 text-right font-semibold">{ord.suggested_qty}</td>
                        <td className="px-2.5 py-1.5 text-right">{ord.dca_qty_per_period}</td>
                        <td className="px-2.5 py-1.5 text-right">{ord.estimated_amount_base}</td>
                        <td className="px-2.5 py-1.5 text-right">{ord.estimated_fee_base}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
};
