import type { FxRatesResponse } from '../types';

/**
 * Determine the display color for tooltip Close and Change% rows strictly by
 * net change vs previous close (`close - prevClose`), falling back to intraday
 * (`close - open`) only on the very first bar when `prevClose` is unavailable.
 */
export function resolveTooltipCloseColor(params: {
  close: number;
  open: number;
  prevClose: number | null;
  upColor: string;
  downColor: string;
  neutralColor?: string;
}): string {
  const { close, open, prevClose, upColor, downColor, neutralColor = 'var(--ink)' } = params;
  const diff = prevClose !== null && prevClose !== 0 ? close - prevClose : close - open;
  if (Math.abs(diff) < 1e-9) return neutralColor;
  return diff > 0 ? upColor : downColor;
}

export interface FxConversionRow {
  targetCurrency: 'CNY' | 'USD';
  symbol: '¥' | '$';
  convertedValue: number;
  unitRateText: string;
}

/**
 * Convert a security's quote price in `sourceCurrency` into CNY and/or USD
 * using USD-pivoted reference rates.
 */
export function computeFxConversions(
  price: number | null,
  sourceCurrency: string,
  fxRates: FxRatesResponse | null,
): FxConversionRow[] {
  if (price === null || !Number.isFinite(price) || !fxRates?.rates_per_usd) return [];
  const src = sourceCurrency.trim().toUpperCase() || 'CNY';
  const rates = fxRates.rates_per_usd;
  const srcPerUsd = rates[src];
  const cnyPerUsd = rates.CNY;
  if (!srcPerUsd || srcPerUsd <= 0 || !cnyPerUsd || cnyPerUsd <= 0) return [];

  const priceInUsd = price / srcPerUsd;
  const priceInCny = priceInUsd * cnyPerUsd;

  if (src === 'CNY') {
    return [
      {
        targetCurrency: 'USD',
        symbol: '$',
        convertedValue: priceInUsd,
        unitRateText: `1 USD = ${cnyPerUsd.toFixed(4)} CNY`,
      },
    ];
  }
  if (src === 'USD') {
    return [
      {
        targetCurrency: 'CNY',
        symbol: '¥',
        convertedValue: priceInCny,
        unitRateText: `1 USD = ${cnyPerUsd.toFixed(4)} CNY`,
      },
    ];
  }

  const cnyPerUnit = cnyPerUsd / srcPerUsd;
  return [
    {
      targetCurrency: 'CNY',
      symbol: '¥',
      convertedValue: priceInCny,
      unitRateText: `1 ${src} = ${cnyPerUnit.toFixed(4)} CNY`,
    },
    {
      targetCurrency: 'USD',
      symbol: '$',
      convertedValue: priceInUsd,
      unitRateText: `1 USD = ${srcPerUsd.toFixed(4)} ${src}`,
    },
  ];
}
