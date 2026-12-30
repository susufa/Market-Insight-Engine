import type { AcquisitionPoolName, AcquisitionScope } from '../types';

export interface SelectionState {
  scope: AcquisitionScope;
  poolName: AcquisitionPoolName | undefined;
  allSecuritiesFlag: boolean;
  selectedSymbols: string[];
}

export const DEFAULT_POOL_MEMBERS: Record<
  | 'hs300'
  | 'zz500'
  | 'cyb50'
  | 'hk_core'
  | 'us_tech'
  | 'tw_core'
  | 'jp_core'
  | 'kr_core'
  | 'global_indices',
  string[]
> = {
  hs300: [
    '600519.SH',
    '601318.SH',
    '600036.SH',
    '600900.SH',
    '601166.SH',
    '000333.SZ',
    '000858.SZ',
    '002594.SZ',
    '300750.SZ',
    '601899.SH',
  ],
  zz500: [
    '000001.SZ',
    '000002.SZ',
    '002230.SZ',
    '600030.SH',
    '600276.SH',
    '600585.SH',
    '600887.SH',
    '002415.SZ',
  ],
  cyb50: [
    '300750.SZ',
    '300059.SZ',
    '300015.SZ',
    '300124.SZ',
    '300274.SZ',
    '300760.SZ',
    '300308.SZ',
    '300122.SZ',
  ],
  hk_core: [
    '00700.HK',
    '09988.HK',
    '03690.HK',
    '01810.HK',
    '09618.HK',
    '09999.HK',
    '00981.HK',
    '01211.HK',
    '00388.HK',
    '01299.HK',
    'HSI.HK',
    'HSTECH.HK',
  ],
  us_tech: [
    'AAPL.US',
    'NVDA.US',
    'MSFT.US',
    'AMZN.US',
    'TSLA.US',
    'GOOGL.US',
    'META.US',
    'AVGO.US',
    'BABA.US',
    'PDD.US',
    'JD.US',
    'BIDU.US',
  ],
  tw_core: [
    '2330.TW',
    '2454.TW',
    '2317.TW',
    '2308.TW',
    '2881.TW',
    '2303.TW',
    '3711.TW',
    '0050.TW',
    'TWII.TW',
  ],
  jp_core: [
    '7203.T',
    '6758.T',
    '7974.T',
    '9984.T',
    '8035.T',
    '6861.T',
    '9983.T',
    '8306.T',
    'N225.JP',
  ],
  kr_core: [
    '005930.KS',
    '000660.KS',
    '005380.KS',
    '035420.KS',
    '373220.KS',
    '000270.KS',
    '247540.KQ',
    'KS11.KR',
  ],
  global_indices: [
    '000001.SH',
    '399001.SZ',
    'HSI.HK',
    'SPX.US',
    'NDX.US',
    'DJI.US',
  ],
};

export function dedupeUpperSymbols(items: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of items) {
    const clean = (raw || '').trim().toUpperCase();
    if (!clean || seen.has(clean)) continue;
    seen.add(clean);
    out.push(clean);
  }
  return out;
}

/**
 * Single Source of Truth transition when choosing a left-side quick pool:
 * immediately clears all stale manual selections and synchronizes right-side
 * checked symbols to the pool's authoritative constituent list.
 */
export function applyPresetSelection(
  preset: 'current' | AcquisitionPoolName,
  currentSymbol: string,
  poolsMap: Record<string, string[]>,
  watchlistSymbols: string[],
): SelectionState {
  if (preset === 'current') {
    const cleanCurrent = currentSymbol.trim().toUpperCase();
    return {
      scope: 'symbols',
      poolName: undefined,
      allSecuritiesFlag: false,
      selectedSymbols: cleanCurrent ? [cleanCurrent] : [],
    };
  }
  if (preset === 'watchlist') {
    const resolvedWl =
      poolsMap.watchlist && poolsMap.watchlist.length > 0
        ? poolsMap.watchlist
        : watchlistSymbols;
    return {
      scope: 'watchlist',
      poolName: 'watchlist',
      allSecuritiesFlag: false,
      selectedSymbols: dedupeUpperSymbols(resolvedWl),
    };
  }
  const poolMembers =
    poolsMap[preset] && poolsMap[preset].length > 0
      ? poolsMap[preset]
      : DEFAULT_POOL_MEMBERS[preset] ?? [];
  return {
    scope: 'pool',
    poolName: preset,
    allSecuritiesFlag: false,
    selectedSymbols: dedupeUpperSymbols(poolMembers),
  };
}

/**
 * Toggling an individual stock on the right switches to explicit manual symbols
 * mode and immediately clears any active preset pool highlight.
 */
export function toggleManualSymbolSelection(prev: SelectionState, symbol: string): SelectionState {
  const clean = symbol.trim().toUpperCase();
  if (!clean) return prev;
  const current = dedupeUpperSymbols(prev.selectedSymbols);
  const nextSymbols = current.includes(clean)
    ? current.filter((item) => item !== clean)
    : [...current, clean];
  return {
    scope: 'symbols',
    poolName: undefined,
    allSecuritiesFlag: false,
    selectedSymbols: nextSymbols,
  };
}

/**
 * Toggling the right-side ALL action button clears any active left preset pool.
 */
export function toggleAllSelection(
  prev: SelectionState,
  opts: {
    visibleSymbols: string[];
    catalogSymbols: string[];
    isFullUnfilteredCatalog: boolean;
  },
): SelectionState {
  const cleanVisible = dedupeUpperSymbols(opts.visibleSymbols);
  const cleanCatalog = dedupeUpperSymbols(opts.catalogSymbols);
  const currentSet = new Set(dedupeUpperSymbols(prev.selectedSymbols));
  const allVisibleChecked =
    opts.isFullUnfilteredCatalog
      ? prev.allSecuritiesFlag ||
        (cleanCatalog.length > 0 && cleanCatalog.every((sym) => currentSet.has(sym)))
      : cleanVisible.length > 0 && cleanVisible.every((sym) => currentSet.has(sym));

  if (opts.isFullUnfilteredCatalog) {
    if (allVisibleChecked) {
      return {
        scope: 'symbols',
        poolName: undefined,
        allSecuritiesFlag: false,
        selectedSymbols: [],
      };
    }
    return {
      scope: 'all',
      poolName: undefined,
      allSecuritiesFlag: true,
      selectedSymbols: cleanCatalog,
    };
  }

  if (allVisibleChecked) {
    const drop = new Set(cleanVisible);
    return {
      scope: 'symbols',
      poolName: undefined,
      allSecuritiesFlag: false,
      selectedSymbols: dedupeUpperSymbols(prev.selectedSymbols).filter((s) => !drop.has(s)),
    };
  }

  return {
    scope: 'symbols',
    poolName: undefined,
    allSecuritiesFlag: false,
    selectedSymbols: dedupeUpperSymbols([...prev.selectedSymbols, ...cleanVisible]),
  };
}

/**
 * Reconciles active pool/watchlist selection with authoritative preflight
 * `resolved_symbols` from backend without touching manual selections.
 */
export function reconcilePoolPreflightSymbols(
  prev: SelectionState,
  resolvedSymbols?: string[],
): SelectionState {
  if (!resolvedSymbols || resolvedSymbols.length === 0) return prev;
  if (prev.scope !== 'pool' && prev.scope !== 'watchlist') return prev;
  return {
    ...prev,
    selectedSymbols: dedupeUpperSymbols(resolvedSymbols),
  };
}

export type PreflightStatus = 'idle' | 'loading' | 'ready' | 'unavailable';

export interface SelectionBreakdown {
  matchedCount: number;
  selectedInMatchedCount: number;
  crossRegionRetainedCount: number;
  finalTargetCount: number;
  scope: AcquisitionScope;
}

/**
 * Pure summary separating current visible matches, cross-region retained symbols,
 * and final deduplicated target count so users never confuse scope before dispatch.
 */
export function computeSelectionSummary(params: {
  selection: SelectionState;
  visibleSymbols: string[];
  resolvedAllCount?: number | null;
}): SelectionBreakdown {
  const { selection, visibleSymbols, resolvedAllCount } = params;
  const dedupedSelected = dedupeUpperSymbols(selection.selectedSymbols);
  const dedupedVisible = dedupeUpperSymbols(visibleSymbols);
  const visibleSet = new Set(dedupedVisible);
  let selectedInMatchedCount = 0;
  for (const sym of dedupedSelected) {
    if (visibleSet.has(sym)) selectedInMatchedCount += 1;
  }
  const crossRegionRetainedCount =
    selection.scope === 'all' ? 0 : Math.max(0, dedupedSelected.length - selectedInMatchedCount);
  const finalTargetCount =
    selection.scope === 'all'
      ? (typeof resolvedAllCount === 'number' && resolvedAllCount >= 0
          ? resolvedAllCount
          : dedupedSelected.length)
      : dedupedSelected.length;
  return {
    matchedCount: dedupedVisible.length,
    selectedInMatchedCount,
    crossRegionRetainedCount,
    finalTargetCount,
    scope: selection.scope,
  };
}

/** Stable preflight request signature binding target set, date window, source & force flag. */
export function buildPreflightRequestKey(params: {
  scope: AcquisitionScope;
  poolName?: AcquisitionPoolName;
  symbols: string[];
  timeframe: string;
  dateMode: string;
  presetRange?: string;
  startDate?: string;
  endDate?: string;
  provider?: string;
  forceRefresh?: boolean;
}): string {
  const sortedSymbols = params.scope === 'symbols' ? dedupeUpperSymbols(params.symbols).sort() : [];
  return JSON.stringify({
    s: params.scope,
    p: params.scope === 'pool' || params.scope === 'watchlist' ? (params.poolName ?? '') : '',
    y: sortedSymbols,
    tf: params.timeframe,
    dm: params.dateMode,
    pr: params.dateMode === 'preset' ? (params.presetRange ?? '') : '',
    sd: params.dateMode === 'custom' ? (params.startDate ?? '') : '',
    ed: params.dateMode === 'custom' ? (params.endDate ?? '') : '',
    pv: params.provider ?? 'auto',
    fr: Boolean(params.forceRefresh),
  });
}

export type AcquisitionDispatchState =
  | 'ready'
  | 'ready_no_eta'
  | 'blocked_empty'
  | 'blocked_unconfirmed';

/**
 * Separates target confirmation from ETA availability:
 * - Explicit symbol lists with preflight unavailable may proceed (no ETA shown as 0).
 * - Broad scopes (`all`/`pool`/`watchlist`) require confirmed preflight target count.
 */
export function evaluateAcquisitionDispatch(params: {
  scope: AcquisitionScope;
  selectedCount: number;
  preflightStatus: PreflightStatus;
  preflightKeyMatches: boolean;
  preflightResolvedCount?: number | null;
}): AcquisitionDispatchState {
  const { scope, selectedCount, preflightStatus, preflightKeyMatches, preflightResolvedCount } =
    params;
  if (scope === 'symbols') {
    if (selectedCount <= 0) return 'blocked_empty';
    if (preflightStatus === 'ready' && preflightKeyMatches) return 'ready';
    if (preflightStatus === 'unavailable') return 'ready_no_eta';
    return 'ready_no_eta';
  }
  if (scope === 'watchlist' && selectedCount <= 0 && preflightStatus !== 'ready') {
    return 'blocked_empty';
  }
  if (
    preflightStatus === 'ready' &&
    preflightKeyMatches &&
    typeof preflightResolvedCount === 'number' &&
    preflightResolvedCount > 0
  ) {
    return 'ready';
  }
  return 'blocked_unconfirmed';
}

/** Explicit clearing helper so users can reset all selected symbols unambiguously. */
export function clearAllSelection(): SelectionState {
  return {
    scope: 'symbols',
    poolName: undefined,
    allSecuritiesFlag: false,
    selectedSymbols: [],
  };
}

/** Explicit region-level selection replacement/addition helper. */
export function selectRegionSymbols(prev: SelectionState, regionSymbols: string[]): SelectionState {
  const next = dedupeUpperSymbols([...prev.selectedSymbols, ...regionSymbols]);
  return {
    scope: 'symbols',
    poolName: undefined,
    allSecuritiesFlag: false,
    selectedSymbols: next,
  };
}
