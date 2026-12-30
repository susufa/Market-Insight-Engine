import type { Locale } from '../i18n/types';
import { resolveMarketToneClass } from './marketTone';
import type {
  ColorScheme,
  PortfolioCurrencyCode,
  PortfolioPosition,
  PortfolioRiskConfig,
} from '../types';

export const PORTFOLIO_CURRENCIES: PortfolioCurrencyCode[] = [
  'CNY',
  'USD',
  'HKD',
  'TWD',
  'JPY',
  'KRW',
];

const CURRENCY_PREFIX: Record<PortfolioCurrencyCode, string> = {
  CNY: '¥',
  USD: '$',
  HKD: 'HK$',
  TWD: 'NT$',
  JPY: '¥',
  KRW: '₩',
};

export function getCurrencySymbol(
  cur: PortfolioCurrencyCode | string,
  disambiguateYen = false,
): string {
  const code = (cur || 'CNY').toUpperCase();
  if (disambiguateYen) {
    if (code === 'CNY') return 'CN¥';
    if (code === 'JPY') return 'JP¥';
  }
  return CURRENCY_PREFIX[code as PortfolioCurrencyCode] ?? `${code} `;
}

export function isZeroDecimalCurrency(cur: PortfolioCurrencyCode | string): boolean {
  const code = (cur || '').toUpperCase();
  return code === 'JPY' || code === 'KRW';
}

export function formatMoneyWithCurrency(
  raw: string | number | null | undefined,
  cur: PortfolioCurrencyCode | string,
): string {
  const num = Number(raw ?? 0);
  const safe = Number.isFinite(num) ? num : 0;
  const sign = safe < 0 ? '-' : '';
  const digits = isZeroDecimalCurrency(cur) ? 0 : 2;
  const absFormatted = Math.abs(safe).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  return `${sign}${getCurrencySymbol(cur)}${absFormatted}`;
}

export function formatSignedMoney(
  raw: string | number | null | undefined,
  cur: PortfolioCurrencyCode | string,
): string {
  const num = Number(raw ?? 0);
  const digits = isZeroDecimalCurrency(cur) ? 0 : 2;
  if (!Number.isFinite(num) || Math.abs(num) < 1e-9) {
    return `${getCurrencySymbol(cur)}${(0).toFixed(digits)}`;
  }
  const sign = num > 0 ? '+' : '-';
  const absFormatted = Math.abs(num).toLocaleString('en-US', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
  return `${sign}${getCurrencySymbol(cur)}${absFormatted}`;
}

export function formatSignedPct(raw: string | number | null | undefined): string {
  const num = Number(raw ?? 0);
  if (!Number.isFinite(num) || Math.abs(num) < 1e-9) {
    return '0.00%';
  }
  const sign = num > 0 ? '+' : '';
  return `${sign}${num.toFixed(2)}%`;
}

export interface PositionLevelSummary {
  investedPct: number;
  investedCheng: string;
  cashCheng: string;
  label: string;
}

/**
 * Convert `position_ratio_pct` (e.g. `62.5`) into intuitive beginner-friendly
 * 10-point position scale ("约 6.3 成仓 / 留 3.7 成现金") cleanly summing to 10.0.
 */
export function formatPositionChentage(
  pctRaw: string | number | null | undefined,
  locale: Locale,
): PositionLevelSummary {
  const numeric = Number(pctRaw ?? 0);
  const clamped = Number.isFinite(numeric) ? Math.max(0, Math.min(100, numeric)) : 0;
  const investedTenths = Math.round(clamped + 1e-9);
  const investedChengVal = investedTenths / 10;
  const cashChengVal = Math.max(0, 100 - investedTenths) / 10;
  const investedCheng = investedChengVal.toFixed(1);
  const cashCheng = cashChengVal.toFixed(1);

  if (locale === 'en-US') {
    const label = `${clamped.toFixed(1)}% Invested · ${(100 - clamped).toFixed(1)}% Cash`;
    return { investedPct: clamped, investedCheng, cashCheng, label };
  }
  if (locale === 'zh-TW') {
    const label = `約 ${investedCheng} 成倉 · 留 ${cashCheng} 成現金`;
    return { investedPct: clamped, investedCheng, cashCheng, label };
  }
  const label = `约 ${investedCheng} 成仓 · 留 ${cashCheng} 成现金`;
  return { investedPct: clamped, investedCheng, cashCheng, label };
}

/**
 * Map P&L magnitude to semantic direction (`up` | `down` | `flat`).
 * Color mapping for CN (Red-Up), INTL (Green-Up), and CVD (Blue-Up) is handled
 * solely by CSS variables (`--up`, `--down`) so components never double-invert.
 */
export function resolvePortfolioPnlClass(
  raw: string | number | null | undefined,
  _colorScheme?: ColorScheme,
): 'up' | 'down' | 'flat' {
  return resolveMarketToneClass(raw);
}

export function inferDefaultCurrencyForSymbol(
  symbol: string,
  fallback: PortfolioCurrencyCode = 'CNY',
): PortfolioCurrencyCode {
  const up = symbol.trim().toUpperCase();
  if (up.endsWith('.SH') || up.endsWith('.SZ') || up.endsWith('.BJ')) return 'CNY';
  if (up.endsWith('.US')) return 'USD';
  if (up.endsWith('.HK')) return 'HKD';
  if (up.endsWith('.TW') || up.endsWith('.TWO')) return 'TWD';
  if (up.endsWith('.T')) return 'JPY';
  if (up.endsWith('.KS') || up.endsWith('.KQ')) return 'KRW';
  return fallback;
}

export function listOverweightPositionSymbols(
  positions: Pick<PortfolioPosition, 'symbol' | 'weight_pct'>[],
  riskConfig: Pick<PortfolioRiskConfig, 'max_single_weight_pct'>,
): string[] {
  const threshold = Number(riskConfig.max_single_weight_pct || 30);
  if (!Number.isFinite(threshold)) return [];
  return positions
    .filter((p) => {
      const w = Number(p.weight_pct || 0);
      return Number.isFinite(w) && w > threshold;
    })
    .map((p) => p.symbol);
}

export type PortfolioHoldingsSortField = 'weight' | 'pnl' | 'pnl_pct' | 'qty' | 'symbol';
export type SortDirection = 'desc' | 'asc';

export function sortPortfolioPositions(
  positions: readonly PortfolioPosition[],
  field: PortfolioHoldingsSortField,
  direction: SortDirection,
): PortfolioPosition[] {
  const list = [...positions];
  const factor = direction === 'asc' ? 1 : -1;
  list.sort((a, b) => {
    if (field === 'symbol') {
      return factor * a.symbol.localeCompare(b.symbol);
    }
    const readVal = (p: PortfolioPosition): number => {
      if (field === 'weight') return Number(p.weight_pct || 0);
      if (field === 'pnl') return Number(p.unrealized_pnl_base || 0);
      if (field === 'pnl_pct') return Number(p.unrealized_pnl_pct || 0);
      return Number(p.quantity || 0);
    };
    const av = readVal(a);
    const bv = readVal(b);
    if (av === bv) return a.symbol.localeCompare(b.symbol);
    return factor * (av - bv);
  });
  return list;
}

export function formatPortfolioQty(raw: string | number | null | undefined): string {
  const num = Number(raw ?? 0);
  if (!Number.isFinite(num)) return '0';
  const isWhole = Math.abs(num - Math.round(num)) < 1e-6;
  return num.toLocaleString('en-US', {
    minimumFractionDigits: 0,
    maximumFractionDigits: isWhole ? 0 : 4,
  });
}
