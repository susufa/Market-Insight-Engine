import React, { useEffect, useRef, useState } from 'react';
import { Upload, X, CheckCircle2, TriangleAlert } from 'lucide-react';
import {
  commitTradeImport,
  parseTradeImport,
  previewTradeImport,
  type TradeImportResult,
} from '../api';
import { useI18n } from '../i18n/I18nContext';
import { emitToast } from '../hooks/useToast';
import { useModalBehavior } from '../hooks/useDisplay';
import {
  MAX_CLIENT_IMPORT_ROWS,
  canRunImportCommit,
  canRunImportPreview,
  freezeImportCommitSnapshot,
  isAmbiguousCommitError,
  type TradeImportCommitSnapshot,
  type TradeImportPhase,
  type TradeImportReceipt,
  type TradeImportSortOrder,
  type TradeImportSourceKind,
} from '../lib/tradeImportState';

/** Chunked Base64 encoding yielding to the main thread for large files (F03). */
async function encodeBytesToBase64Async(
  bytes: Uint8Array,
  onProgress?: (pct: number) => void,
): Promise<string> {
  const rawChunk = 3 * 0x4000; // multiple of 3 for safe incremental btoa concatenation
  const total = bytes.length || 1;
  const parts: string[] = [];
  for (let i = 0; i < bytes.length; i += rawChunk) {
    const slice = bytes.subarray(i, Math.min(i + rawChunk, bytes.length));
    let bin = '';
    for (let j = 0; j < slice.length; j += 1) {
      bin += String.fromCharCode(slice[j]);
    }
    parts.push(btoa(bin));
    onProgress?.(Math.min(100, Math.round(((i + slice.length) / total) * 100)));
    if (i + rawChunk < bytes.length) {
      await new Promise<void>((resolve) => setTimeout(resolve, 0));
    }
  }
  return parts.join('');
}

const IMPORT_PAGE_SIZE = 50;

const TARGET_FIELDS = [
  'trade_date',
  'symbol',
  'trade_type',
  'price',
  'quantity',
  'fee',
  'currency',
  'notes',
  'external_id',
] as const;

export const TradeImportModal: React.FC<{
  isOpen: boolean;
  accountId: string;
  accountLabel?: string;
  onClose: () => void;
  onImported: (accountId?: string, receipt?: TradeImportReceipt) => void;
}> = ({ isOpen, accountId, accountLabel, onClose, onImported }) => {
  const { t } = useI18n();
  const [sourceKind, setSourceKind] = useState<TradeImportSourceKind>('text');
  const [filename, setFilename] = useState('trades.csv');
  const [csvText, setCsvText] = useState('');
  const [headers, setHeaders] = useState<string[]>([]);
  const [rows, setRows] = useState<Array<Record<string, string>>>([]);
  const [mapping, setMapping] = useState<Record<string, string>>({});
  const [sortOrder, setSortOrder] = useState<TradeImportSortOrder>('asc');
  const [preview, setPreview] = useState<TradeImportResult | null>(null);
  const [commitSnapshot, setCommitSnapshot] = useState<TradeImportCommitSnapshot | null>(null);
  const [receipt, setReceipt] = useState<TradeImportReceipt | null>(null);
  const [statusFilter, setStatusFilter] = useState<'all' | 'error' | 'duplicate' | 'valid'>('all');
  const [previewPage, setPreviewPage] = useState(0);
  const [jumpRowInput, setJumpRowInput] = useState('');
  const [highlightedRowIdx, setHighlightedRowIdx] = useState<number | null>(null);
  const [expandedErrorRow, setExpandedErrorRow] = useState<number | null>(null);
  const [phase, setPhase] = useState<TradeImportPhase>('idle');
  const [inputRevision, setInputRevision] = useState(0);
  const [parsedRevision, setParsedRevision] = useState(0);
  const [mappingRevision, setMappingRevision] = useState(0);
  const [encodePct, setEncodePct] = useState<number | null>(null);
  const [error, setError] = useState<string | null>(null);

  const reqIdRef = useRef(0);
  const inputRevRef = useRef(0);
  const parsedRevRef = useRef(0);
  const mappingRevRef = useRef(0);
  const commitInFlightRef = useRef(false);
  const dialogRef = useRef<HTMLDivElement | null>(null);
  const titleId = 'trade-import-modal-title';

  const busy = phase === 'parsing' || phase === 'previewing' || phase === 'committing';
  const closeBlocked = busy || phase === 'unknown_result';

  const invalidatePreview = (nextPhase?: TradeImportPhase) => {
    mappingRevRef.current += 1;
    setMappingRevision(mappingRevRef.current);
    setPreview(null);
    setCommitSnapshot(null);
    setStatusFilter('all');
    setPreviewPage(0);
    setHighlightedRowIdx(null);
    setExpandedErrorRow(null);
    if (nextPhase) setPhase(nextPhase);
  };

  const invalidateParsedAndPreview = (nextPhase: TradeImportPhase = 'input_dirty') => {
    reqIdRef.current += 1;
    inputRevRef.current += 1;
    parsedRevRef.current = 0;
    mappingRevRef.current += 1;
    setInputRevision(inputRevRef.current);
    setParsedRevision(0);
    setMappingRevision(mappingRevRef.current);
    setHeaders([]);
    setRows([]);
    setMapping({});
    setPreview(null);
    setCommitSnapshot(null);
    setReceipt(null);
    setStatusFilter('all');
    setPreviewPage(0);
    setJumpRowInput('');
    setHighlightedRowIdx(null);
    setExpandedErrorRow(null);
    setEncodePct(null);
    setError(null);
    setPhase(nextPhase);
  };

  // Reset batch state whenever modal re-opens or target account changes (`D05`, `WEB-04`).
  useEffect(() => {
    reqIdRef.current += 1;
    inputRevRef.current = 0;
    parsedRevRef.current = 0;
    mappingRevRef.current = 0;
    commitInFlightRef.current = false;
    setSourceKind('text');
    setFilename('trades.csv');
    setCsvText('');
    setHeaders([]);
    setRows([]);
    setMapping({});
    setSortOrder('asc');
    setPreview(null);
    setCommitSnapshot(null);
    setReceipt(null);
    setStatusFilter('all');
    setPhase('idle');
    setInputRevision(0);
    setParsedRevision(0);
    setMappingRevision(0);
    setEncodePct(null);
    setError(null);
  }, [isOpen, accountId]);

  const safeClose = () => {
    if (closeBlocked) return;
    onClose();
  };

  useModalBehavior(isOpen, safeClose, {
    containerRef: dialogRef,
    onBeforeEscape: () => closeBlocked,
  });

  if (!isOpen) return null;

  const activeSourceLabel =
    sourceKind === 'file' ? filename : `${t('import.pastedTextSource')} (${filename || 'trades.csv'})`;
  const effectiveAccountLabel = accountLabel || accountId;
  const inputNeedsReparse = inputRevision > 0 && inputRevision !== parsedRevision;
  const previewAllowed = canRunImportPreview({
    accountId,
    phase,
    busy,
    rowsCount: rows.length,
    inputRevision,
    parsedRevision,
  });
  const canCommit = canRunImportCommit({
    accountId,
    phase,
    busy,
    preview,
    snapshot: commitSnapshot,
    inputRevision,
    parsedRevision,
    mappingRevision,
  });

  const handleFileChange = async (file: File | undefined) => {
    if (!file || phase === 'committing' || phase === 'unknown_result') return;
    invalidateParsedAndPreview('parsing');
    const reqId = reqIdRef.current;
    const targetInputRev = inputRevRef.current;
    setSourceKind('file');
    setFilename(file.name);
    setEncodePct(0);
    try {
      const buf = await file.arrayBuffer();
      const b64 = await encodeBytesToBase64Async(new Uint8Array(buf), (pct) => {
        if (reqId === reqIdRef.current) setEncodePct(pct);
      });
      if (reqId !== reqIdRef.current || targetInputRev !== inputRevRef.current) return;
      setEncodePct(null);
      const parsed = await parseTradeImport({ filename: file.name, file_base64: b64 });
      if (reqId !== reqIdRef.current || targetInputRev !== inputRevRef.current) return;
      if (parsed.total_rows > MAX_CLIENT_IMPORT_ROWS || parsed.rows.length > MAX_CLIENT_IMPORT_ROWS) {
        setError(
          t('import.rowLimitExceeded', {
            max: MAX_CLIENT_IMPORT_ROWS,
            count: Math.max(parsed.total_rows, parsed.rows.length),
          }),
        );
        setPhase('error');
        return;
      }
      parsedRevRef.current = targetInputRev;
      setParsedRevision(targetInputRev);
      setHeaders(parsed.headers);
      setRows(parsed.rows);
      setMapping(parsed.suggested_mapping);
      setPhase('parsed');
    } catch (err) {
      if (reqId === reqIdRef.current && targetInputRev === inputRevRef.current) {
        setHeaders([]);
        setRows([]);
        setMapping({});
        setError(err instanceof Error ? err.message : String(err));
        setPhase('error');
      }
    } finally {
      if (reqId === reqIdRef.current) {
        setEncodePct(null);
      }
    }
  };

  const handleParseText = async () => {
    if (!csvText.trim() || phase === 'committing' || phase === 'unknown_result') return;
    reqIdRef.current += 1;
    const reqId = reqIdRef.current;
    const targetInputRev = inputRevRef.current > 0 ? inputRevRef.current : 1;
    if (inputRevRef.current === 0) {
      inputRevRef.current = 1;
      setInputRevision(1);
    }
    parsedRevRef.current = 0;
    setParsedRevision(0);
    setSourceKind('text');
    setHeaders([]);
    setRows([]);
    setMapping({});
    setPreview(null);
    setCommitSnapshot(null);
    setReceipt(null);
    setStatusFilter('all');
    setError(null);
    setPhase('parsing');
    try {
      const parsed = await parseTradeImport({ filename, csv_text: csvText });
      if (reqId !== reqIdRef.current || targetInputRev !== inputRevRef.current) return;
      if (parsed.total_rows > MAX_CLIENT_IMPORT_ROWS || parsed.rows.length > MAX_CLIENT_IMPORT_ROWS) {
        setError(
          t('import.rowLimitExceeded', {
            max: MAX_CLIENT_IMPORT_ROWS,
            count: Math.max(parsed.total_rows, parsed.rows.length),
          }),
        );
        setPhase('error');
        return;
      }
      parsedRevRef.current = targetInputRev;
      setParsedRevision(targetInputRev);
      setHeaders(parsed.headers);
      setRows(parsed.rows);
      setMapping(parsed.suggested_mapping);
      setPhase('parsed');
    } catch (err) {
      if (reqId === reqIdRef.current && targetInputRev === inputRevRef.current) {
        setHeaders([]);
        setRows([]);
        setMapping({});
        setError(err instanceof Error ? err.message : String(err));
        setPhase('error');
      }
    }
  };

  const handlePreview = async () => {
    if (!previewAllowed) {
      if (inputNeedsReparse) {
        setError(t('import.inputChangedReparse'));
      }
      return;
    }
    const reqId = ++reqIdRef.current;
    const snapAccountId = accountId;
    const snapAccountLabel = effectiveAccountLabel;
    const snapSourceKind = sourceKind;
    const snapSourceLabel = activeSourceLabel;
    const snapInputRev = inputRevRef.current;
    const snapParsedRev = parsedRevRef.current;
    const snapMappingRev = mappingRevRef.current;
    const snapMapping = { ...mapping };
    const snapRows = rows.map((r) => ({ ...r }));
    const snapSortOrder = sortOrder;

    setPreview(null);
    setCommitSnapshot(null);
    setError(null);
    setPhase('previewing');
    try {
      const res = await previewTradeImport({
        account_id: snapAccountId,
        mapping: snapMapping,
        rows: snapRows,
        sort_order: snapSortOrder,
      });
      if (
        reqId !== reqIdRef.current ||
        snapInputRev !== inputRevRef.current ||
        snapParsedRev !== parsedRevRef.current ||
        snapMappingRev !== mappingRevRef.current ||
        snapAccountId !== accountId
      ) {
        return;
      }
      setPreview(res);
      const frozen = freezeImportCommitSnapshot({
        accountId: snapAccountId,
        accountLabel: snapAccountLabel,
        sourceKind: snapSourceKind,
        sourceLabel: snapSourceLabel,
        mapping: snapMapping,
        rows: snapRows,
        sortOrder: snapSortOrder,
        preview: res,
        inputRevision: snapInputRev,
        parsedRevision: snapParsedRev,
        mappingRevision: snapMappingRev,
      });
      setCommitSnapshot(frozen);
      setPhase('ready');
    } catch (err) {
      if (
        reqId === reqIdRef.current &&
        snapInputRev === inputRevRef.current &&
        snapParsedRev === parsedRevRef.current &&
        snapMappingRev === mappingRevRef.current
      ) {
        setError(err instanceof Error ? err.message : String(err));
        setPhase('parsed');
      }
    }
  };

  const handleCommit = async () => {
    if (!canCommit || !commitSnapshot || commitInFlightRef.current) return;
    commitInFlightRef.current = true;
    const reqId = ++reqIdRef.current;
    const locked = commitSnapshot;
    setError(null);
    setPhase('committing');
    try {
      const res = await commitTradeImport({
        account_id: locked.accountId,
        mapping: { ...locked.mapping },
        rows: locked.rows.map((r) => ({ ...r })),
        sort_order: locked.sortOrder,
        expected_preview_revision: locked.previewRevision,
        allow_partial: false,
      });
      if (reqId !== reqIdRef.current) return;
      const doneReceipt: TradeImportReceipt = {
        accountId: locked.accountId,
        accountLabel: locked.accountLabel,
        sourceLabel: locked.sourceLabel,
        sortOrder: locked.sortOrder,
        importedCount: res.imported_count,
        validCount: res.valid_count,
        duplicateCount: res.duplicate_count,
        errorCount: res.error_count,
        projectedCash: res.projected_cash,
        previewRevision: locked.previewRevision,
      };
      setReceipt(doneReceipt);
      setPhase('done');
      emitToast({
        variant: res.imported_count > 0 ? 'success' : 'info',
        message:
          res.imported_count > 0
            ? t('import.successToast', { count: res.imported_count })
            : t('import.summaryDup', { count: res.duplicate_count }),
      });
      onImported(locked.accountId, doneReceipt);
    } catch (err) {
      if (reqId !== reqIdRef.current) return;
      if (isAmbiguousCommitError(err)) {
        setError(t('import.commitUnknownNotice'));
        setPhase('unknown_result');
      } else {
        setError(err instanceof Error ? err.message : String(err));
        setPhase('ready');
      }
    } finally {
      commitInFlightRef.current = false;
    }
  };

  const filteredPreviewRows = preview
    ? statusFilter === 'all'
      ? preview.rows
      : preview.rows.filter((r) => r.status === statusFilter)
    : [];
  const totalPreviewPages = Math.max(1, Math.ceil(filteredPreviewRows.length / IMPORT_PAGE_SIZE));
  const safePage = Math.min(Math.max(0, previewPage), totalPreviewPages - 1);
  const pagedPreviewRows = filteredPreviewRows.slice(
    safePage * IMPORT_PAGE_SIZE,
    (safePage + 1) * IMPORT_PAGE_SIZE,
  );
  const unparsedRowsCount = preview ? Math.max(0, rows.length - preview.rows.length) : 0;

  const jumpToFilteredIndex = (targetIdx: number, rowIndex: number) => {
    setPreviewPage(Math.floor(targetIdx / IMPORT_PAGE_SIZE));
    setHighlightedRowIdx(rowIndex);
  };

  const handleJumpNextError = () => {
    if (!preview) return;
    if (statusFilter !== 'all' && statusFilter !== 'error') {
      setStatusFilter('all');
    }
    const list = statusFilter === 'error' ? filteredPreviewRows : preview.rows;
    const errorPositions = list
      .map((r, i) => ({ i, row_index: r.row_index, isErr: r.status === 'error' }))
      .filter((x) => x.isErr);
    if (errorPositions.length === 0) return;
    const curPos =
      highlightedRowIdx !== null
        ? errorPositions.findIndex((x) => x.row_index > highlightedRowIdx)
        : 0;
    const next = errorPositions[curPos >= 0 ? curPos : 0];
    jumpToFilteredIndex(next.i, next.row_index);
    setExpandedErrorRow(next.row_index);
  };

  const handleJumpToRowNumber = () => {
    const num = Number.parseInt(jumpRowInput.trim(), 10);
    if (!Number.isFinite(num) || !preview) return;
    const idx = filteredPreviewRows.findIndex((r) => r.row_index === num);
    if (idx >= 0) {
      jumpToFilteredIndex(idx, filteredPreviewRows[idx].row_index);
      return;
    }
    const fullIdx = preview.rows.findIndex((r) => r.row_index === num);
    if (fullIdx >= 0) {
      setStatusFilter('all');
      jumpToFilteredIndex(fullIdx, preview.rows[fullIdx].row_index);
    }
  };

  const handleJumpLastRow = () => {
    if (filteredPreviewRows.length === 0) return;
    const lastIdx = filteredPreviewRows.length - 1;
    jumpToFilteredIndex(lastIdx, filteredPreviewRows[lastIdx].row_index);
  };

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby={titleId}
      data-testid="trade-import-modal"
      data-import-phase={phase}
      onClick={(e) => {
        if (!closeBlocked && e.target === e.currentTarget) safeClose();
      }}
    >
      <div
        ref={dialogRef}
        tabIndex={-1}
        className="modal-card max-w-[44rem] w-full max-h-[85vh] overflow-y-auto p-4 flex flex-col gap-3"
      >
        <div className="flex items-center justify-between border-b border-[var(--line)] pb-2">
          <div className="flex flex-wrap items-center gap-2">
            <Upload size={15} />
            <span id={titleId} className="font-semibold text-[length:var(--text-md)]">{t('import.title')}</span>
            {effectiveAccountLabel && (
              <span className="chip" data-testid="trade-import-target-account">
                {t('import.targetAccountLabel', { account: effectiveAccountLabel })}
              </span>
            )}
          </div>
          <button
            type="button"
            className="icon-btn"
            disabled={closeBlocked}
            onClick={safeClose}
            aria-label={t('app.dismiss')}
            data-testid="trade-import-close-btn"
          >
            <X size={14} />
          </button>
        </div>

        {!accountId && (
          <div role="alert" className="rounded border border-[var(--warn-ink)] bg-[var(--surface-soft)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--warn-ink)]">
            {t('import.selectAccountRequired')}
          </div>
        )}

        {inputNeedsReparse && phase !== 'parsing' && phase !== 'done' && (
          <div
            role="status"
            aria-live="polite"
            data-testid="trade-import-dirty-notice"
            className="rounded border border-[var(--warn-ink)] bg-[var(--surface-soft)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--warn-ink)]"
          >
            {t('import.inputChangedReparse')}
          </div>
        )}

        {encodePct !== null && (
          <div role="status" aria-live="polite" className="text-[length:var(--text-xs)] text-[var(--ink-muted)] num">
            {t('import.stepUpload')} · {encodePct}%
          </div>
        )}

        {error && (
          <div
            role="alert"
            aria-live="assertive"
            data-testid="trade-import-error"
            className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--danger-ink)] bg-[var(--surface-soft)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--danger-ink)]"
          >
            <span>{error}</span>
            {phase === 'unknown_result' && (
              <button
                type="button"
                className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                data-testid="trade-import-ack-unknown-btn"
                onClick={() => {
                  setError(null);
                  setPhase('parsed');
                  setPreview(null);
                  setCommitSnapshot(null);
                }}
              >
                {t('import.ackUnknownBtn')}
              </button>
            )}
          </div>
        )}

        {phase === 'done' && receipt && (
          <div
            role="status"
            aria-live="polite"
            data-testid="trade-import-receipt"
            className="flex flex-col gap-1.5 rounded border border-[var(--ok-ink)] bg-[var(--surface-soft)] px-3 py-2.5 text-[length:var(--text-xs)]"
          >
            <div className="flex items-center gap-1.5 font-semibold text-[var(--ink)]">
              <CheckCircle2 size={14} className="text-[var(--ok-ink)]" />
              <span>{t('import.receiptTitle')}</span>
            </div>
            <div className="num text-[var(--ink-soft)]">
              {t('import.receiptSummary', {
                account: receipt.accountLabel,
                source: receipt.sourceLabel,
                imported: receipt.importedCount,
                valid: receipt.validCount,
                duplicate: receipt.duplicateCount,
                error: receipt.errorCount,
              })}
            </div>
            {receipt.projectedCash && (
              <div className="num text-[var(--ink-muted)]">
                {t('import.summaryCash', { value: receipt.projectedCash })}
              </div>
            )}
            <div className="text-[var(--ink-faint)]" data-testid="trade-import-session-receipt-note">
              {t('import.sessionReceiptNote', {
                order: receipt.sortOrder === 'desc' ? t('import.orderDesc') : t('import.orderAsc'),
              })}
            </div>
            <div className="flex justify-end pt-1">
              <button type="button" className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]" onClick={safeClose}>
                {t('app.dismiss')}
              </button>
            </div>
          </div>
        )}

        <div className="flex flex-col gap-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="eyebrow">{t('import.stepUpload')}</span>
            <span className="text-[length:var(--text-xs)] text-[var(--ink-faint)]" data-testid="trade-import-source-label">
              {t('import.sourceLabel', { source: activeSourceLabel })}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <label className="btn btn--ghost h-8 cursor-pointer px-3 text-[length:var(--text-xs)]">
              <Upload size={12} />
              <span>{sourceKind === 'file' && filename ? filename : t('import.chooseFileBtn')}</span>
              <input
                type="file"
                accept=".csv,.xlsx,.xlsm"
                className="sr-only"
                disabled={closeBlocked}
                data-testid="trade-import-file-input"
                onChange={(e) => {
                  const chosen = e.target.files?.[0];
                  e.target.value = '';
                  void handleFileChange(chosen);
                }}
              />
            </label>
            <button
              type="button"
              className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
              data-testid="trade-import-parse-btn"
              disabled={closeBlocked || !csvText.trim()}
              onClick={() => void handleParseText()}
            >
              {t('import.parseBtn')}
            </button>
            <select
              className="select h-8 text-[length:var(--text-xs)]"
              value={sortOrder}
              disabled={closeBlocked}
              aria-label={t('import.colRowOrder')}
              data-testid="trade-import-sort-select"
              onChange={(e) => {
                setSortOrder(e.target.value === 'desc' ? 'desc' : 'asc');
                if (preview || commitSnapshot) {
                  invalidatePreview(rows.length > 0 && !inputNeedsReparse ? 'parsed' : 'input_dirty');
                } else {
                  mappingRevRef.current += 1;
                  setMappingRevision(mappingRevRef.current);
                }
              }}
            >
              <option value="asc">{t('import.orderAsc')}</option>
              <option value="desc">{t('import.orderDesc')}</option>
            </select>
          </div>
          <textarea
            className="input min-h-[4.5rem] text-[length:var(--text-xs)] font-mono"
            placeholder="trade_date,symbol,trade_type,price,quantity,fee,external_id"
            data-testid="trade-import-textarea"
            disabled={phase === 'committing' || phase === 'unknown_result'}
            value={csvText}
            onChange={(e) => {
              const nextVal = e.target.value;
              setCsvText(nextVal);
              setSourceKind('text');
              invalidateParsedAndPreview(nextVal.trim() ? 'input_dirty' : 'idle');
            }}
          />
        </div>

        {headers.length > 0 && (
          <div className="flex flex-col gap-1.5">
            <span className="eyebrow">
              {t('import.stepMap')} ({t('import.rowsUnit', { count: rows.length })})
            </span>
            <div className="grid grid-cols-3 gap-2">
              {TARGET_FIELDS.map((field) => (
                <label key={field} className="field">
                  <span className="text-[0.75rem] text-[var(--ink-muted)]">{field}</span>
                  <select
                    className="select h-7 text-[length:var(--text-xs)]"
                    disabled={closeBlocked}
                    value={mapping[field] || ''}
                    onChange={(e) => {
                      const val = e.target.value;
                      setMapping((prev) => ({ ...prev, [field]: val }));
                      invalidatePreview(rows.length > 0 && !inputNeedsReparse ? 'parsed' : 'input_dirty');
                    }}
                  >
                    <option value="">—</option>
                    {headers.map((h) => (
                      <option key={h} value={h}>{h}</option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
            <div className="flex justify-end">
              <button
                type="button"
                className="btn btn--primary"
                data-testid="trade-import-preview-btn"
                disabled={!previewAllowed}
                onClick={() => void handlePreview()}
              >
                {t('import.previewBtn')}
              </button>
            </div>
          </div>
        )}

        {preview && commitSnapshot && (
          <div className="flex flex-col gap-2 border-t border-[var(--line)] pt-2" data-testid="trade-import-preview-section">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="eyebrow">{t('import.stepPreview')}</span>
              <span className="text-[length:var(--text-xs)] text-[var(--ink-faint)] num">
                {commitSnapshot.accountLabel} · {commitSnapshot.sourceLabel} · {t('import.totalRowsLabel', { count: commitSnapshot.totalRows })}
              </span>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-[length:var(--text-xs)]">
              <button type="button" className={`chip ${statusFilter === 'valid' ? 'chip--ok' : ''}`} onClick={() => { setStatusFilter(statusFilter === 'valid' ? 'all' : 'valid'); setPreviewPage(0); }}>
                <CheckCircle2 size={11} /> {t('import.summaryValid', { count: preview.valid_count })}
              </button>
              <button type="button" className="chip" onClick={() => { setStatusFilter(statusFilter === 'duplicate' ? 'all' : 'duplicate'); setPreviewPage(0); }}>
                {t('import.summaryDup', { count: preview.duplicate_count })}
              </button>
              {preview.error_count > 0 && (
                <button type="button" className="chip chip--danger" onClick={() => { setStatusFilter(statusFilter === 'error' ? 'all' : 'error'); setPreviewPage(0); }}>
                  {t('import.summaryErr', { count: preview.error_count })}
                </button>
              )}
              {unparsedRowsCount > 0 && (
                <span className="num text-[var(--warn-ink)]" data-testid="trade-import-unparsed-count">
                  {t('import.unparsedRowsLabel', { count: unparsedRowsCount })}
                </span>
              )}
              {preview.projected_cash && <span className="num text-[var(--ink-muted)]">{t('import.summaryCash', { value: preview.projected_cash })}</span>}
            </div>
            <div className="flex flex-wrap items-center gap-1.5 text-[length:var(--text-xs)]" data-testid="trade-import-nav-bar">
              {preview.error_count > 0 && (
                <button
                  type="button"
                  className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                  data-testid="trade-import-next-error-btn"
                  onClick={handleJumpNextError}
                >
                  {t('import.nextErrorBtn')}
                </button>
              )}
              <button
                type="button"
                className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                data-testid="trade-import-jump-last-btn"
                onClick={handleJumpLastRow}
              >
                {t('import.jumpLastBtn')}
              </button>
              <div className="flex items-center gap-1">
                <input
                  type="number"
                  min={1}
                  className="input h-6 w-20 px-1.5 text-[length:var(--text-xs)] num"
                  placeholder={t('import.jumpRowPlaceholder')}
                  aria-label={t('import.jumpRowPlaceholder')}
                  data-testid="trade-import-jump-row-input"
                  value={jumpRowInput}
                  onChange={(e) => setJumpRowInput(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      e.preventDefault();
                      handleJumpToRowNumber();
                    }
                  }}
                />
                <button
                  type="button"
                  className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                  onClick={handleJumpToRowNumber}
                >
                  {t('import.jumpRowBtn')}
                </button>
              </div>
              <span className="ml-auto num text-[var(--ink-faint)]" data-testid="trade-import-page-info">
                {t('import.pageInfo', {
                  shown: filteredPreviewRows.length,
                  total: preview.rows.length,
                  page: safePage + 1,
                  pages: totalPreviewPages,
                })}
              </span>
              {totalPreviewPages > 1 && (
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                    disabled={safePage <= 0}
                    onClick={() => setPreviewPage((p) => Math.max(0, p - 1))}
                  >
                    {t('import.prevPageBtn')}
                  </button>
                  <button
                    type="button"
                    className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                    disabled={safePage >= totalPreviewPages - 1}
                    onClick={() => setPreviewPage((p) => Math.min(totalPreviewPages - 1, p + 1))}
                  >
                    {t('import.nextPageBtn')}
                  </button>
                </div>
              )}
            </div>
            {!preview.replay_ok && preview.replay_error && (
              <div className="rounded border border-[var(--danger-ink)] px-2.5 py-1.5 text-[length:var(--text-xs)] text-[var(--danger-ink)] flex items-center gap-1.5">
                <TriangleAlert size={13} />
                <span>{t('import.oversellBlocked', { error: preview.replay_error })}</span>
              </div>
            )}
            <div className="max-h-56 overflow-auto border border-[var(--line)] rounded">
              <table className="w-full text-[length:var(--text-xs)]" data-testid="trade-import-preview-table">
                <thead className="sticky top-0 bg-[var(--surface-soft)] border-b border-[var(--line)] text-left text-[var(--ink-muted)]">
                  <tr>
                    <th className="px-2 py-1 num w-12">#</th>
                    <th className="px-2 py-1 whitespace-nowrap">{t('import.colDate')}</th>
                    <th className="px-2 py-1 whitespace-nowrap">{t('import.colSymbol')}</th>
                    <th className="px-2 py-1 whitespace-nowrap">{t('import.colSide')}</th>
                    <th className="px-2 py-1 num text-right whitespace-nowrap">{t('import.colQty')}</th>
                    <th className="px-2 py-1 num text-right whitespace-nowrap">{t('import.colPrice')}</th>
                    <th className="px-2 py-1 num text-right whitespace-nowrap">{t('import.colFee')}</th>
                    <th className="px-2 py-1 whitespace-nowrap">{t('import.colCurrency')}</th>
                    <th className="px-2 py-1 whitespace-nowrap">{t('import.colStatusError')}</th>
                  </tr>
                </thead>
                <tbody>
                  {pagedPreviewRows.map((r) => {
                    const isHighlighted = highlightedRowIdx === r.row_index;
                    const isExpanded = expandedErrorRow === r.row_index;
                    return (
                      <tr
                        key={r.row_index}
                        data-row-index={r.row_index}
                        className={`border-b border-[var(--line)] last:border-b-0 ${isHighlighted ? 'bg-[var(--accent-soft)]' : ''}`}
                      >
                        <td className="px-2 py-1 num w-12">#{r.row_index}</td>
                        <td className="px-2 py-1 num whitespace-nowrap">{String(r.trade?.trade_date || '—')}</td>
                        <td className="px-2 py-1 num whitespace-nowrap">{String(r.trade?.symbol || '—')}</td>
                        <td className="px-2 py-1 whitespace-nowrap">{String(r.trade?.trade_type || '—')}</td>
                        <td className="px-2 py-1 num text-right whitespace-nowrap">{String(r.trade?.quantity || '—')}</td>
                        <td className="px-2 py-1 num text-right whitespace-nowrap">{String(r.trade?.price || '—')}</td>
                        <td className="px-2 py-1 num text-right whitespace-nowrap">{String(r.trade?.fee ?? '—')}</td>
                        <td className="px-2 py-1 whitespace-nowrap">{String(r.trade?.currency || '—')}</td>
                        <td className="px-2 py-1 max-w-[16rem]">
                          <div className="flex items-start gap-1.5">
                            <span
                              className={
                                r.status === 'error'
                                  ? 'text-[var(--danger-ink)] font-medium shrink-0'
                                  : r.status === 'valid'
                                    ? 'text-[var(--ok-ink)] shrink-0'
                                    : 'text-[var(--ink-muted)] shrink-0'
                              }
                            >
                              {r.status === 'valid'
                                ? t('import.statusValid')
                                : r.status === 'duplicate'
                                  ? t('import.statusDuplicate')
                                  : t('import.statusError')}
                            </span>
                            {r.error && (
                              <span className={isExpanded ? 'break-all text-[var(--danger-ink)]' : 'truncate text-[var(--danger-ink)]'}>
                                {r.error}
                              </span>
                            )}
                            {r.error && (
                              <button
                                type="button"
                                className="shrink-0 underline text-[var(--ink-muted)]"
                                onClick={() => setExpandedErrorRow(isExpanded ? null : r.row_index)}
                              >
                                {isExpanded ? t('import.collapseErrorBtn') : t('import.expandErrorBtn')}
                              </button>
                            )}
                            {r.error && isExpanded && (
                              <button
                                type="button"
                                className="shrink-0 underline text-[var(--ink-muted)]"
                                data-testid="trade-import-copy-error-btn"
                                onClick={() => {
                                  void navigator.clipboard?.writeText(`#${r.row_index}: ${r.error}`);
                                }}
                              >
                                {t('import.copyErrorBtn')}
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                className="btn btn--ghost"
                disabled={closeBlocked}
                onClick={safeClose}
                data-testid="trade-import-cancel-btn"
              >
                {t('app.dismiss')}
              </button>
              <button
                type="button"
                className="btn btn--primary"
                data-testid="trade-import-commit-btn"
                disabled={!canCommit}
                onClick={() => void handleCommit()}
              >
                {t('import.commitBtn', { count: commitSnapshot.validCount })}
              </button>
            </div>
          </div>
        )}
        {!(preview && commitSnapshot) && phase !== 'done' && (
          <div className="flex justify-end border-t border-[var(--line)] pt-2">
            <button
              type="button"
              className="btn btn--ghost"
              disabled={closeBlocked}
              onClick={safeClose}
              data-testid="trade-import-cancel-btn"
            >
              {t('app.dismiss')}
            </button>
          </div>
        )}
      </div>
    </div>
  );
};
