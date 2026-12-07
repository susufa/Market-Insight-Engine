import type { Locale } from '../i18n/types';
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

export function getCurrencySymbol(cur: PortfolioCurrencyCode | string): string {
  return CURRENCY_PREFIX[(cur || 'CNY').toUpperCase() as PortfolioCurrencyCode] ?? `${cur} `;
}

export function formatMoneyWithCurrency(
  raw: string | number | null | undefined,
  cur: PortfolioCurrencyCode | string,
): string {
  const num = Number(raw ?? 0);
  const safe = Number.isFinite(num) ? num : 0;
  const sign = safe < 0 ? '-' : '';
  const absFormatted = Math.abs(safe).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${sign}${getCurrencySymbol(cur)}${absFormatted}`;
}

export function formatSignedMoney(
  raw: string | number | null | undefined,
  cur: PortfolioCurrencyCode | string,
): string {
  const num = Number(raw ?? 0);
  if (!Number.isFinite(num) || Math.abs(num) < 1e-9) {
    return `${getCurrencySymbol(cur)}0.00`;
  }
  const sign = num > 0 ? '+' : '-';
  const absFormatted = Math.abs(num).toLocaleString('en-US', {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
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
 * Strictly align P&L tone class (`up` / `down` / `flat`) with the user's
 * active CN (Red-Up/Green-Down) or US (Green-Up/Red-Down) color scheme.
 */
export function resolvePortfolioPnlClass(
  raw: string | number | null | undefined,
  colorScheme: ColorScheme,
): 'up' | 'down' | 'flat' {
  const num = Number(raw ?? 0);
  if (!Number.isFinite(num) || Math.abs(num) < 1e-9) return 'flat';
  const isGain = num > 0;
  const upIsRed = colorScheme === 'CN';
  return isGain === upIsRed ? 'up' : 'down';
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
