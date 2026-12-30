import type {
  BacktestAllocationInput,
  BacktestRebalanceFreq,
  BacktestRunResponse,
  BacktestTemplateId,
  BacktestTradeRecord,
} from '../types';

export const BACKTEST_BLOTTER_DISPLAY_LIMIT = 120;

export interface BacktestFormStateSnapshot {
  templateId: BacktestTemplateId;
  paramValues: Record<string, string>;
  basket: BacktestAllocationInput[];
  rebalanceFreq: BacktestRebalanceFreq;
  benchmark: string;
  initialCapital: string;
  commissionBps: string;
  stampDutyBps: string;
  slippageBps: string;
  aShareConstraints: boolean;
}

export interface BacktestParamDiffItem {
  field:
    | 'template'
    | 'params'
    | 'basket'
    | 'rebalanceFreq'
    | 'benchmark'
    | 'initialCapital'
    | 'commissionBps'
    | 'stampDutyBps'
    | 'slippageBps'
    | 'aShareConstraints';
  previous: string;
  current: string;
}

function normalizeBasket(basket: readonly BacktestAllocationInput[]): string {
  return [...basket]
    .map((b) => `${b.symbol.trim().toUpperCase()}:${Number.isFinite(Number(b.weight)) ? Number(b.weight) : 1}`)
    .sort()
    .join(',');
}

function formatParamValue(val: unknown): string {
  if (val === 0) return '0';
  if (val === null || val === undefined || val === '') return '—';
  return String(val);
}

/**
 * Compute explicit parameter changes between a frozen backtest run snapshot and
 * current form inputs. Zero thresholds (`0`, `"0"`) are preserved verbatim.
 */
export function diffBacktestFormState(
  previous: BacktestFormStateSnapshot | null | undefined,
  current: BacktestFormStateSnapshot,
): BacktestParamDiffItem[] {
  if (!previous) return [];
  const diffs: BacktestParamDiffItem[] = [];

  if (previous.templateId !== current.templateId) {
    diffs.push({ field: 'template', previous: previous.templateId, current: current.templateId });
  }

  const prevBasket = normalizeBasket(previous.basket);
  const currBasket = normalizeBasket(current.basket);
  if (prevBasket !== currBasket) {
    diffs.push({ field: 'basket', previous: prevBasket || '—', current: currBasket || '—' });
  }

  const paramKeys = new Set([
    ...Object.keys(previous.paramValues ?? {}),
    ...Object.keys(current.paramValues ?? {}),
  ]);
  const changedParams: Array<{ k: string; prev: string; curr: string }> = [];
  for (const k of [...paramKeys].sort()) {
    const pv = formatParamValue(previous.paramValues?.[k]);
    const cv = formatParamValue(current.paramValues?.[k]);
    if (pv !== cv) changedParams.push({ k, prev: pv, curr: cv });
  }
  if (changedParams.length > 0) {
    diffs.push({
      field: 'params',
      previous: changedParams.map((c) => `${c.k}=${c.prev}`).join(', '),
      current: changedParams.map((c) => `${c.k}=${c.curr}`).join(', '),
    });
  }

  const scalarPairs: Array<
    [
      Exclude<BacktestParamDiffItem['field'], 'template' | 'params' | 'basket' | 'aShareConstraints'>,
      string,
      string,
    ]
  > = [
    ['rebalanceFreq', previous.rebalanceFreq, current.rebalanceFreq],
    ['benchmark', previous.benchmark, current.benchmark],
    ['initialCapital', formatParamValue(previous.initialCapital), formatParamValue(current.initialCapital)],
    ['commissionBps', formatParamValue(previous.commissionBps), formatParamValue(current.commissionBps)],
    ['stampDutyBps', formatParamValue(previous.stampDutyBps), formatParamValue(current.stampDutyBps)],
    ['slippageBps', formatParamValue(previous.slippageBps), formatParamValue(current.slippageBps)],
  ];
  for (const [field, pv, cv] of scalarPairs) {
    if (pv !== cv) diffs.push({ field, previous: pv, current: cv });
  }

  if (previous.aShareConstraints !== current.aShareConstraints) {
    diffs.push({
      field: 'aShareConstraints',
      previous: String(previous.aShareConstraints),
      current: String(current.aShareConstraints),
    });
  }

  return diffs;
}

export interface BacktestBlotterDisplaySummary {
  totalTrades: number;
  displayedTrades: number;
  isTruncated: boolean;
  filledCount: number;
  blockedCount: number;
}

export function summarizeBacktestBlotter(
  trades: readonly BacktestTradeRecord[],
  displayLimit: number = BACKTEST_BLOTTER_DISPLAY_LIMIT,
): BacktestBlotterDisplaySummary {
  const totalTrades = trades.length;
  const displayedTrades = Math.min(totalTrades, Math.max(0, displayLimit));
  let filledCount = 0;
  let blockedCount = 0;
  for (const tr of trades) {
    if (tr.status === 'FILLED') filledCount += 1;
    else blockedCount += 1;
  }
  return {
    totalTrades,
    displayedTrades,
    isTruncated: displayedTrades < totalTrades,
    filledCount,
    blockedCount,
  };
}

export function formatBacktestModelSummary(result: Pick<BacktestRunResponse, 'model_provenance'>): string {
  const list = result.model_provenance ?? [];
  if (list.length === 0) return '';
  return list
    .map((item) => {
      const id = typeof item.model_id === 'string' && item.model_id.trim() ? item.model_id.trim() : '';
      const fam = typeof item.model_family === 'string' && item.model_family.trim() ? item.model_family.trim() : '';
      const sha = typeof item.sha256 === 'string' && item.sha256.trim() ? item.sha256.trim().slice(0, 8) : '';
      return [fam || id || 'model', sha ? `#${sha}` : ''].filter(Boolean).join(' ');
    })
    .join(' · ');
}
