import type { TradeImportResult } from '../api/portfolio';

export const MAX_CLIENT_IMPORT_ROWS = 2000;

export type TradeImportPhase =
  | 'idle'
  | 'input_dirty'
  | 'parsing'
  | 'parsed'
  | 'previewing'
  | 'ready'
  | 'committing'
  | 'done'
  | 'unknown_result'
  | 'error';

export type TradeImportSourceKind = 'text' | 'file';
export type TradeImportSortOrder = 'asc' | 'desc';

export interface TradeImportCommitSnapshot {
  readonly accountId: string;
  readonly accountLabel: string;
  readonly sourceKind: TradeImportSourceKind;
  readonly sourceLabel: string;
  readonly mapping: Readonly<Record<string, string>>;
  readonly rows: readonly Readonly<Record<string, string>>[];
  readonly sortOrder: TradeImportSortOrder;
  readonly previewRevision: string;
  readonly totalRows: number;
  readonly validCount: number;
  readonly duplicateCount: number;
  readonly errorCount: number;
  readonly projectedCash: string | null;
  readonly inputRevision: number;
  readonly parsedRevision: number;
  readonly mappingRevision: number;
}

export interface TradeImportReceipt {
  readonly accountId: string;
  readonly accountLabel: string;
  readonly sourceLabel: string;
  readonly sortOrder?: TradeImportSortOrder;
  readonly importedCount: number;
  readonly validCount: number;
  readonly duplicateCount: number;
  readonly errorCount: number;
  readonly projectedCash: string | null;
  readonly previewRevision: string;
}

export function freezeImportCommitSnapshot(args: {
  accountId: string;
  accountLabel: string;
  sourceKind: TradeImportSourceKind;
  sourceLabel: string;
  mapping: Record<string, string>;
  rows: Array<Record<string, string>>;
  sortOrder: TradeImportSortOrder;
  preview: TradeImportResult;
  inputRevision: number;
  parsedRevision: number;
  mappingRevision: number;
}): TradeImportCommitSnapshot {
  const frozenRows = Object.freeze(
    args.rows.map((r) => Object.freeze({ ...r })),
  );
  const frozenMapping = Object.freeze({ ...args.mapping });
  return Object.freeze({
    accountId: args.accountId,
    accountLabel: args.accountLabel,
    sourceKind: args.sourceKind,
    sourceLabel: args.sourceLabel,
    mapping: frozenMapping,
    rows: frozenRows,
    sortOrder: args.sortOrder,
    previewRevision: args.preview.preview_revision ?? '',
    totalRows: args.preview.total_rows ?? args.rows.length,
    validCount: args.preview.valid_count,
    duplicateCount: args.preview.duplicate_count,
    errorCount: args.preview.error_count,
    projectedCash: args.preview.projected_cash,
    inputRevision: args.inputRevision,
    parsedRevision: args.parsedRevision,
    mappingRevision: args.mappingRevision,
  });
}

export function canRunImportPreview(args: {
  accountId: string;
  phase: TradeImportPhase;
  busy: boolean;
  rowsCount: number;
  inputRevision: number;
  parsedRevision: number;
}): boolean {
  if (args.busy) return false;
  if (!args.accountId) return false;
  if (args.rowsCount <= 0 || args.rowsCount > MAX_CLIENT_IMPORT_ROWS) return false;
  if (args.phase === 'parsing' || args.phase === 'previewing' || args.phase === 'committing' || args.phase === 'unknown_result') {
    return false;
  }
  return args.inputRevision > 0 && args.inputRevision === args.parsedRevision;
}

export function canRunImportCommit(args: {
  accountId: string;
  phase: TradeImportPhase;
  busy: boolean;
  preview: TradeImportResult | null;
  snapshot: TradeImportCommitSnapshot | null;
  inputRevision: number;
  parsedRevision: number;
  mappingRevision: number;
}): boolean {
  if (args.busy) return false;
  if (args.phase !== 'ready') return false;
  if (!args.accountId || !args.preview || !args.snapshot) return false;
  if (args.snapshot.accountId !== args.accountId) return false;
  if (args.inputRevision <= 0 || args.inputRevision !== args.parsedRevision) return false;
  if (args.snapshot.inputRevision !== args.inputRevision) return false;
  if (args.snapshot.parsedRevision !== args.parsedRevision) return false;
  if (args.snapshot.mappingRevision !== args.mappingRevision) return false;
  if (!args.preview.replay_ok || args.preview.error_count > 0 || args.preview.valid_count <= 0) {
    return false;
  }
  if (!args.preview.preview_revision || args.snapshot.previewRevision !== args.preview.preview_revision) {
    return false;
  }
  if (args.snapshot.totalRows > MAX_CLIENT_IMPORT_ROWS || args.snapshot.rows.length > MAX_CLIENT_IMPORT_ROWS) {
    return false;
  }
  return true;
}

/**
 * Determine whether a commit failure leaves the server write status unknown
 * (network error / timeout / 5xx) so the UI locks blind re-submission until verified.
 */
export function isAmbiguousCommitError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return true;
  const maybeStatus = (err as { status?: unknown }).status;
  if (typeof maybeStatus === 'number') {
    return maybeStatus >= 500 || maybeStatus === 408 || maybeStatus === 0;
  }
  const msg = err instanceof Error ? err.message : String(err);
  if (/network|fetch|timeout|abort|failed to fetch|connection/i.test(msg)) {
    return true;
  }
  return false;
}
