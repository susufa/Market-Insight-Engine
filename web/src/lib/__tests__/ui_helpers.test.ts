// Consolidated domain test suite: ui_helpers.test.ts
// Sources: dialogSelectionAndRegion.test.ts, intradayAndFormat.test.ts, tooltipAndFx.test.ts

import { describe, expect, it } from 'vitest';
import { classifyListingRegion, isLiveRegion } from '../listingRegion';
import { DEFAULT_POOL_MEMBERS, applyPresetSelection, reconcilePoolPreflightSymbols, toggleAllSelection, toggleManualSymbolSelection, type SelectionState } from '../selectionState';
import { fmtIntradayTimestamp } from '../format';
import { isIntradayTimeframe } from '../../components/ChartWorkspace';
import { computeFxConversions, resolveTooltipCloseColor } from '../tooltipUtils';
import type { FxRatesResponse } from '../../types';

// --- Merged from dialogSelectionAndRegion.test.ts ---
describe('listingRegion classification strictly follows listing exchange', () => {
  it('classifies China Mainland, HK, TW, JP, KR, and US exchanges properly', () => {
    expect(classifyListingRegion('600519.SH')).toBe('CN');
    expect(classifyListingRegion('000002.SZ')).toBe('CN');
    expect(classifyListingRegion('430047.BJ')).toBe('CN');
    expect(classifyListingRegion('00700.HK')).toBe('HK');
    expect(classifyListingRegion('2330.TW')).toBe('TW');
    expect(classifyListingRegion('7203.T')).toBe('JP');
    expect(classifyListingRegion('005930.KS')).toBe('KR');
    expect(classifyListingRegion('247540.KQ')).toBe('KR');
    expect(classifyListingRegion('AAPL.US')).toBe('US');
  });

  it('routes US-listed Chinese ADRs to US regardless of market tag', () => {
    expect(classifyListingRegion('BABA.US', 'CN_A')).toBe('US');
    expect(classifyListingRegion('PDD.US', 'CN_A')).toBe('US');
    expect(classifyListingRegion('NIO.US')).toBe('US');
    expect(classifyListingRegion('JD.NASDAQ')).toBe('US');
    expect(classifyListingRegion('NTES.NYSE')).toBe('US');
  });

  it('marks all 6 global markets (CN, HK, TW, JP, KR, US) live-supported in 0.6.3', () => {
    expect(isLiveRegion('CN')).toBe(true);
    expect(isLiveRegion('HK')).toBe(true);
    expect(isLiveRegion('TW')).toBe(true);
    expect(isLiveRegion('JP')).toBe(true);
    expect(isLiveRegion('KR')).toBe(true);
    expect(isLiveRegion('US')).toBe(true);
  });
});

describe('DataUpdateDialog selection state machine (Single Source of Truth)', () => {
  const poolsMap = {
    ...DEFAULT_POOL_MEMBERS,
    watchlist: ['600519.SH', '000001.SZ'],
  };

  it('clears prior manual selections immediately when switching to hs300 pool', () => {
    // Start by manually checking non-HS300 stocks (e.g., 000006.SZ, 000007.SZ)
    let state: SelectionState = {
      scope: 'symbols',
      poolName: undefined,
      allSecuritiesFlag: false,
      selectedSymbols: [],
    };
    state = toggleManualSymbolSelection(state, '000006.SZ');
    state = toggleManualSymbolSelection(state, '000007.SZ');
    expect(state.scope).toBe('symbols');
    expect(state.selectedSymbols).toEqual(['000006.SZ', '000007.SZ']);

    // Now click left HS300 preset pool -> manual stocks must vanish and checkboxes sync to HS300
    state = applyPresetSelection('hs300', '600519.SH', poolsMap, poolsMap.watchlist);
    expect(state.scope).toBe('pool');
    expect(state.poolName).toBe('hs300');
    expect(state.selectedSymbols).not.toContain('000006.SZ');
    expect(state.selectedSymbols).not.toContain('000007.SZ');
    expect(state.selectedSymbols).toEqual(DEFAULT_POOL_MEMBERS.hs300);
    expect(state.selectedSymbols.length).toBe(10);
  });

  it('clears active preset pool highlight immediately when toggling a right-side checkbox or ALL', () => {
    let state = applyPresetSelection('hs300', '600519.SH', poolsMap, poolsMap.watchlist);
    expect(state.poolName).toBe('hs300');

    // Clicking any right row moves back to manual symbols mode and clears pool highlight
    state = toggleManualSymbolSelection(state, '000006.SZ');
    expect(state.scope).toBe('symbols');
    expect(state.poolName).toBeUndefined();
    expect(state.selectedSymbols).toContain('000006.SZ');
    expect(state.selectedSymbols.length).toBe(11);

    // Selecting pool then clicking ALL clears poolName
    state = applyPresetSelection('zz500', '600519.SH', poolsMap, poolsMap.watchlist);
    state = toggleAllSelection(state, {
      visibleSymbols: ['600519.SH', '000006.SZ'],
      catalogSymbols: ['600519.SH', '000006.SZ'],
      isFullUnfilteredCatalog: true,
    });
    expect(state.scope).toBe('all');
    expect(state.poolName).toBeUndefined();
    expect(state.selectedSymbols).toEqual(['600519.SH', '000006.SZ']);
  });

  it('reconciles pool symbols from authoritative backend preflight without affecting manual selections', () => {
    const poolState = applyPresetSelection('hs300', '600519.SH', poolsMap, []);
    const reconciled = reconcilePoolPreflightSymbols(poolState, ['600519.SH', '000858.SZ']);
    expect(reconciled.selectedSymbols).toEqual(['600519.SH', '000858.SZ']);

    const manualState = toggleManualSymbolSelection(poolState, '000002.SZ');
    const untouched = reconcilePoolPreflightSymbols(manualState, ['600519.SH']);
    expect(untouched.selectedSymbols).toEqual(manualState.selectedSymbols);
  });
});

// --- Merged from intradayAndFormat.test.ts ---
describe('0.6.4 intraday timeframe & exchange-local timestamp helpers', () => {
  it('detects intraday timeframes accurately while leaving daily/macro false', () => {
    for (const tf of ['1m', '5m', '15m', '30m', '60m'] as const) {
      expect(isIntradayTimeframe(tf)).toBe(true);
    }
    for (const tf of ['1d', '1w', '1M', '1Q', '1Y'] as const) {
      expect(isIntradayTimeframe(tf)).toBe(false);
    }
  });

  it('converts UTC timestamps into exchange-local YYYY-MM-DD HH:MM across Asia/Shanghai & America/New_York', () => {
    // 01:35 UTC == 09:35 Asia/Shanghai
    expect(fmtIntradayTimestamp('2026-04-14T01:35:00+00:00', 'Asia/Shanghai', false)).toBe(
      '2026-04-14 09:35',
    );
    expect(fmtIntradayTimestamp('2026-04-14T01:35:00+00:00', 'Asia/Shanghai', true)).toBe(
      '04-14 09:35',
    );
    // 13:30 UTC in April (EDT UTC-4) == 09:30 America/New_York
    expect(fmtIntradayTimestamp('2026-04-14T13:30:00Z', 'America/New_York', false)).toBe(
      '2026-04-14 09:30',
    );
    // 14:30 UTC in Jan (EST UTC-5) == 09:30 America/New_York
    expect(fmtIntradayTimestamp('2026-01-15T14:30:00Z', 'America/New_York', false)).toBe(
      '2026-01-15 09:30',
    );
  });
});

// --- Merged from tooltipAndFx.test.ts ---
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
