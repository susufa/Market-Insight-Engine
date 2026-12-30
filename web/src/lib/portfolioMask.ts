import type { PortfolioTrade } from '../types';
import type { TradeImportReceipt } from './tradeImportState';

export const MASKED_AMOUNT_PLACEHOLDER = '••••••';

export function formatMaskedValue(formatted: string, masked: boolean): string {
  return masked ? MASKED_AMOUNT_PLACEHOLDER : formatted;
}

export interface PortfolioTradeFilter {
  symbol?: string;
  /** Inclusive upper-bound date (YYYY-MM-DD) when drilling from a NAV chart point, or exact date. */
  date?: string;
  dateMode?: 'exact' | 'on_or_before';
}

export function filterPortfolioTrades(
  trades: readonly PortfolioTrade[],
  filter: PortfolioTradeFilter | null | undefined,
): PortfolioTrade[] {
  if (!filter) return [...trades];
  const sym = (filter.symbol ?? '').trim().toUpperCase();
  const date = (filter.date ?? '').trim();
  const mode = filter.dateMode ?? 'on_or_before';
  if (!sym && !date) return [...trades];
  return trades.filter((tr) => {
    if (sym && (tr.symbol || '').trim().toUpperCase() !== sym) return false;
    if (date) {
      const trDate = (tr.trade_date || '').slice(0, 10);
      if (!trDate) return false;
      if (mode === 'exact' ? trDate !== date : trDate > date) return false;
    }
    return true;
  });
}

export interface ImportSessionReceiptView {
  readonly scopeType: 'session_only';
  readonly accountId: string;
  readonly accountLabel: string;
  readonly sourceLabel: string;
  readonly sortOrder: 'asc' | 'desc';
  readonly importedCount: number;
  readonly validCount: number;
  readonly duplicateCount: number;
  readonly errorCount: number;
  readonly projectedCash: string | null;
  readonly previewRevision: string;
  readonly hasServerBatchId: false;
}

/**
 * Wrap a completed import receipt as an explicit session-only view without
 * fabricating a persistent cross-restart server batch ID.
 */
export function buildImportSessionReceiptView(
  receipt: TradeImportReceipt,
): ImportSessionReceiptView {
  return {
    scopeType: 'session_only',
    accountId: receipt.accountId,
    accountLabel: receipt.accountLabel,
    sourceLabel: receipt.sourceLabel,
    sortOrder: receipt.sortOrder ?? 'asc',
    importedCount: receipt.importedCount,
    validCount: receipt.validCount,
    duplicateCount: receipt.duplicateCount,
    errorCount: receipt.errorCount,
    projectedCash: receipt.projectedCash,
    previewRevision: receipt.previewRevision,
    hasServerBatchId: false,
  };
}
