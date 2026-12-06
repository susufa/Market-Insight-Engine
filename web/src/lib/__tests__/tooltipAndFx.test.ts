import { describe, expect, it } from 'vitest';
import { computeFxConversions, resolveTooltipCloseColor } from '../tooltipUtils';
import type { FxRatesResponse } from '../../types';

describe('resolveTooltipCloseColor (fake-bullish candle fix)', () => {
  const CN_UP = '#ef4444';
  const CN_DOWN = '#22c55e';
  const INTL_UP = '#22c55e';
  const INTL_DOWN = '#ef4444';

  it('colors a fake-bullish candle (low open, higher close, still < prevClose) as DOWN in CN red-up mode', () => {
    // Classic fake-bullish: prevClose=173.73, open=151.01, close=166.19 -> changePct = -4.34%
    const color = resolveTooltipCloseColor({
      prevClose: 173.73,
      open: 151.01,
      close: 166.19,
      upColor: CN_UP,
      downColor: CN_DOWN,
    });
    expect(color).toBe(CN_DOWN);
  });

  it('colors a fake-bullish candle as DOWN in INTL green-up/red-down mode', () => {
    const color = resolveTooltipCloseColor({
      prevClose: 173.73,
      open: 151.01,
      close: 166.19,
      upColor: INTL_UP,
      downColor: INTL_DOWN,
    });
    expect(color).toBe(INTL_DOWN);
  });

  it('colors a genuine gain (close > prevClose) as UP and zero change as neutral', () => {
    expect(
      resolveTooltipCloseColor({
        prevClose: 100.0,
        open: 103.0,
        close: 101.5,
        upColor: CN_UP,
        downColor: CN_DOWN,
      }),
    ).toBe(CN_UP);

    expect(
      resolveTooltipCloseColor({
        prevClose: 100.0,
        open: 99.0,
        close: 100.0,
        upColor: CN_UP,
        downColor: CN_DOWN,
        neutralColor: '#999999',
      }),
    ).toBe('#999999');
  });

  it('falls back to open vs close only when prevClose is absent (first bar)', () => {
    expect(
      resolveTooltipCloseColor({
        prevClose: null,
        open: 151.01,
        close: 166.19,
        upColor: CN_UP,
        downColor: CN_DOWN,
      }),
    ).toBe(CN_UP);
  });
});

describe('computeFxConversions', () => {
  const sampleFx: FxRatesResponse = {
    base: 'USD',
    rates_per_usd: {
      USD: 1.0,
      CNY: 7.25,
      HKD: 7.78,
      TWD: 32.5,
      JPY: 150.0,
      KRW: 1400.0,
    },
    rates_to_cny: {
      USD: 7.25,
      CNY: 1.0,
      HKD: 0.931877,
      TWD: 0.223077,
      JPY: 0.048333,
      KRW: 0.005179,
    },
    as_of: '2026-12-04T10:00:00Z',
    source: 'yahoo',
    is_fallback: false,
  };

  it('returns both CNY and USD conversions for TWD / JPY / KRW / HKD', () => {
    const rows = computeFxConversions(1000, 'TWD', sampleFx);
    expect(rows.map((r) => r.targetCurrency)).toEqual(['CNY', 'USD']);
    expect(rows[0].convertedValue).toBeCloseTo((1000 / 32.5) * 7.25, 4);
    expect(rows[1].convertedValue).toBeCloseTo(1000 / 32.5, 4);
  });

  it('shows USD only for CNY quotes and CNY only for USD quotes', () => {
    const cnyRows = computeFxConversions(725, 'CNY', sampleFx);
    expect(cnyRows).toHaveLength(1);
    expect(cnyRows[0].targetCurrency).toBe('USD');
    expect(cnyRows[0].convertedValue).toBeCloseTo(100, 4);

    const usdRows = computeFxConversions(100, 'USD', sampleFx);
    expect(usdRows).toHaveLength(1);
    expect(usdRows[0].targetCurrency).toBe('CNY');
    expect(usdRows[0].convertedValue).toBeCloseTo(725, 4);
  });
});
