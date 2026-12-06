import { describe, expect, it } from 'vitest';
import { classifyListingRegion, isLiveRegion } from '../listingRegion';
import {
  DEFAULT_POOL_MEMBERS,
  applyPresetSelection,
  reconcilePoolPreflightSymbols,
  toggleAllSelection,
  toggleManualSymbolSelection,
  type SelectionState,
} from '../selectionState';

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
