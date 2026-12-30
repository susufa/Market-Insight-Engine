import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  ArrowDown,
  ArrowUp,
  ArrowUpDown,
  Bell,
  Briefcase,
  Download,
  Edit3,
  Eye,
  EyeOff,
  LineChart,
  Lock,
  Plus,
  Scale,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  TriangleAlert,
} from 'lucide-react';
import {
  createPortfolioAccount,
  deletePortfolioPriceAlert,
  deletePortfolioTrade,
  exportPortfolioLedgerText,
  fetchLlmConfig,
  fetchNewsConfig,
  fetchPortfolioAccounts,
  fetchPortfolioSummary,
  fetchPortfolioTrades,
  updatePortfolioCostMethod,
  updatePortfolioRiskConfig,
  upsertPortfolioPriceAlert,
} from '../api';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { useFormDraft } from '../hooks/useFormDraft';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { hasConfiguredCloudLlm } from '../lib/newsUtils';
import {
  buildPortfolioRequestKey,
  isSnapshotAligned,
  resolveAccountDisplayLabel,
  resolvePortfolioScope,
  resolvePositionAccountId,
} from '../lib/portfolioScope';
import { createRequestGuard } from '../lib/requestGuard';
import {
  buildImportSessionReceiptView,
  filterPortfolioTrades,
  formatMaskedValue,
  type ImportSessionReceiptView,
  type PortfolioTradeFilter,
} from '../lib/portfolioMask';
import {
  PORTFOLIO_CURRENCIES,
  formatMoneyWithCurrency,
  formatPortfolioQty,
  formatPositionChentage,
  formatSignedMoney,
  formatSignedPct,
  resolvePortfolioPnlClass,
  sortPortfolioPositions,
  type PortfolioHoldingsSortField,
  type SortDirection,
} from '../lib/portfolioUtils';
import type {
  ColorScheme,
  LLMGatewayConfigSummary,
  NewsConfigResponse,
  PortfolioAccount,
  PortfolioAllocationSlice,
  PortfolioCostMethod,
  PortfolioCurrencyCode,
  PortfolioPosition,
  PortfolioSummary,
  PortfolioTrade,
  Security,
  SettingsTabId,
} from '../types';
import { PortfolioHealthBriefModal } from './PortfolioHealthBriefModal';
import { PortfolioHeroBento } from './PortfolioHeroBento';
import { PortfolioNavCard } from './PortfolioNavCard';
import { PortfolioRebalanceDrawer } from './PortfolioRebalanceDrawer';
import { PortfolioSkeleton } from './Skeleton';
import { SmartProgressBar } from './SmartProgressBar';
import { TradeEntryModal } from './TradeEntryModal';
import { TradeImportModal } from './TradeImportModal';

interface PortfolioPageProps {
  colorScheme: ColorScheme;
  securities: Security[];
  onSelectMarketSymbol: (symbol: string) => void;
  onOpenSettings?: (tab?: SettingsTabId) => void;
}

function triggerFileDownload(filename: string, content: string, mimeType: string) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

export const PortfolioPage: React.FC<PortfolioPageProps> = ({
  colorScheme,
  securities,
  onSelectMarketSymbol,
  onOpenSettings,
}) => {
  const { locale, t } = useI18n();

  const [loading, setLoading] = useState(true);
  const [accounts, setAccounts] = useState<PortfolioAccount[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState<string>('');
  const [baseCurrency, setBaseCurrency] = useState<PortfolioCurrencyCode>('CNY');
  const [summary, setSummary] = useState<PortfolioSummary | null>(null);
  const [trades, setTrades] = useState<PortfolioTrade[]>([]);
  const [snapshotKey, setSnapshotKey] = useState<string | null>(null);
  const [pageError, setPageError] = useState<FriendlyError | null>(null);

  // Onboarding / Create account state
  const [onboardName, setOnboardName] = useState('主账户');
  const [onboardCurrency, setOnboardCurrency] = useState<PortfolioCurrencyCode>('CNY');
  const [onboardCash, setOnboardCash] = useState('0');
  const [creatingAccount, setCreatingAccount] = useState(false);
  const [showNewAccountBar, setShowNewAccountBar] = useState(false);
  const [newAccName, setNewAccName] = useState('');
  const [newAccCur, setNewAccCur] = useState<PortfolioCurrencyCode>('USD');
  const [newAccCash, setNewAccCash] = useState('0');

  // Risk thresholds state (managed via shared useFormDraft reducer)
  const riskDraft = useFormDraft<{ single: string; sector: string }>(
    { single: '30.00', sector: '50.00' },
    (a, b) => a.single.trim() === b.single.trim() && a.sector.trim() === b.sector.trim(),
  );
  const singleLimitInput = riskDraft.draft.single;
  const sectorLimitInput = riskDraft.draft.sector;
  const riskSaveError = riskDraft.error;
  const [savingRisk, setSavingRisk] = useState(false);
  const [riskNotice, setRiskNotice] = useState('');
  const [riskConflict, setRiskConflict] = useState<{ single: string; sector: string } | null>(null);

  // Bottom panel tab + holdings sort + inline price alert editor
  const [detailTab, setDetailTab] = useState<'holdings' | 'trades'>('holdings');
  const [tradeFilter, setTradeFilter] = useState<PortfolioTradeFilter | null>(null);
  const [maskAmounts, setMaskAmounts] = useState(false);
  const [lastImportReceipt, setLastImportReceipt] = useState<ImportSessionReceiptView | null>(null);
  const [sortField, setSortField] = useState<PortfolioHoldingsSortField>('weight');
  const [sortDir, setSortDir] = useState<SortDirection>('desc');
  const [editingAlertKey, setEditingAlertKey] = useState<string | null>(null);
  const [tpInput, setTpInput] = useState('');
  const [slInput, setSlInput] = useState('');
  const [alertBusy, setAlertBusy] = useState(false);
  const [confirmDeleteTradeId, setConfirmDeleteTradeId] = useState<string | null>(null);

  // Modals: Trade Entry, AI Portfolio Health Brief, Cloud LLM Settings
  const [tradeModalOpen, setTradeModalOpen] = useState(false);
  const [tradeModalRequireAccount, setTradeModalRequireAccount] = useState(false);
  const [tradeModalAccountId, setTradeModalAccountId] = useState('');
  const [importModalOpen, setImportModalOpen] = useState(false);
  const [tradeModalSymbol, setTradeModalSymbol] = useState('');
  const [editingTrade, setEditingTrade] = useState<PortfolioTrade | null>(null);
  const [briefOpen, setBriefOpen] = useState(false);
  const [rebalanceOpen, setRebalanceOpen] = useState(false);
  const [switchingCostMethod, setSwitchingCostMethod] = useState(false);
  const [navRefreshTick, setNavRefreshTick] = useState(0);
  const [newsConfig, setNewsConfig] = useState<NewsConfigResponse | null>(null);
  const [llmConfig, setLlmConfig] = useState<LLMGatewayConfigSummary | null>(null);

  const loadGuardRef = useRef(createRequestGuard());
  const currentScopeKeyRef = useRef<string>(buildPortfolioRequestKey('', 'CNY'));
  const riskDirtyRef = useRef(false);
  const lastRiskScopeKeyRef = useRef<string>('');
  const lastServerRiskRef = useRef<{ single: string; sector: string } | null>(null);
  const rebalanceBtnRef = useRef<HTMLButtonElement | null>(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      loadGuardRef.current.abort();
    };
  }, []);

  const currentRequestKey = buildPortfolioRequestKey(selectedAccountId, baseCurrency);
  currentScopeKeyRef.current = currentRequestKey;

  const scope = useMemo(
    () => resolvePortfolioScope(accounts, selectedAccountId),
    [accounts, selectedAccountId],
  );
  const snapshotAligned = isSnapshotAligned(snapshotKey, currentRequestKey);

  const showProgress = useDelayedLoading(loading, 250, 280);

  const loadPortfolioState = useCallback(
    async (accId: string, cur: PortfolioCurrencyCode) => {
      const reqKey = buildPortfolioRequestKey(accId, cur);
      const ticket = loadGuardRef.current.next(reqKey);
      setLoading(true);
      setPageError(null);
      try {
        const accList = await fetchPortfolioAccounts({ signal: ticket.signal });
        if (!mountedRef.current || !loadGuardRef.current.isCurrent(ticket.token, reqKey)) {
          return;
        }
        setAccounts(accList);

        const nextScope = resolvePortfolioScope(accList, accId);
        if (nextScope.mode === 'invalid') {
          setSelectedAccountId('');
          setSummary(null);
          setTrades([]);
          setSnapshotKey(null);
          return;
        }

        if (nextScope.mode === 'empty') {
          setSummary(null);
          setTrades([]);
          setSnapshotKey(null);
          return;
        }

        const effectiveAccId = nextScope.resolvedAccountId ?? '';
        const [sumRes, trRes] = await Promise.all([
          fetchPortfolioSummary({
            account_id: effectiveAccId || undefined,
            base_currency: cur,
            signal: ticket.signal,
          }),
          fetchPortfolioTrades({
            account_id: effectiveAccId || undefined,
            signal: ticket.signal,
          }),
        ]);
        if (!mountedRef.current || !loadGuardRef.current.isCurrent(ticket.token, reqKey)) {
          return;
        }
        const resolvedKey = buildPortfolioRequestKey(accId, cur);
        setSummary(sumRes);
        setTrades(trRes);
        setSnapshotKey(resolvedKey);
        const sameRiskScope = lastRiskScopeKeyRef.current === resolvedKey;
        const nextSingle = sumRes.risk_config?.max_single_weight_pct || '30.00';
        const nextSector = sumRes.risk_config?.max_sector_weight_pct || '50.00';
        if (!sameRiskScope || !riskDirtyRef.current) {
          riskDraft.reset({ single: nextSingle, sector: nextSector });
          setRiskConflict(null);
          lastRiskScopeKeyRef.current = resolvedKey;
          lastServerRiskRef.current = { single: nextSingle, sector: nextSector };
        } else {
          setRiskNotice(t('portfolio.riskDirtyPreserved'));
          const prev = lastServerRiskRef.current;
          if (prev && (prev.single !== nextSingle || prev.sector !== nextSector)) {
            setRiskConflict({ single: nextSingle, sector: nextSector });
          }
        }
        setNavRefreshTick((v) => v + 1);
      } catch (err) {
        if (!mountedRef.current || !loadGuardRef.current.isCurrent(ticket.token, reqKey)) {
          return;
        }
        setPageError(parseApiError(err, locale));
      } finally {
        if (mountedRef.current && loadGuardRef.current.isCurrent(ticket.token, reqKey)) {
          setLoading(false);
        }
      }
    },
    [locale, t],
  );

  const loadLlmConfigs = useCallback(async () => {
    try {
      const [nCfg, lCfg] = await Promise.all([fetchNewsConfig(), fetchLlmConfig()]);
      setNewsConfig(nCfg);
      setLlmConfig(lCfg);
    } catch {
      /* ignore transient background config fetch */
    }
  }, []);

  useEffect(() => {
    void loadPortfolioState(selectedAccountId, baseCurrency);
  }, [selectedAccountId, baseCurrency, loadPortfolioState]);

  useEffect(() => {
    void loadLlmConfigs();
  }, [loadLlmConfigs]);

  const handleOnboardCreate = async (e: React.FormEvent) => {
    e.preventDefault();
    if (creatingAccount || !onboardName.trim()) return;
    setCreatingAccount(true);
    setPageError(null);
    try {
      const created = await createPortfolioAccount({
        name: onboardName.trim(),
        base_currency: onboardCurrency,
        initial_cash: onboardCash.trim() || '0',
      });
      setSelectedAccountId(created.account_id);
      setBaseCurrency(created.base_currency);
    } catch (err) {
      setPageError(parseApiError(err, locale));
    } finally {
      setCreatingAccount(false);
    }
  };

  const handleCreateExtraAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (creatingAccount || !newAccName.trim()) return;
    setCreatingAccount(true);
    setPageError(null);
    try {
      const created = await createPortfolioAccount({
        name: newAccName.trim(),
        base_currency: newAccCur,
        initial_cash: newAccCash.trim() || '0',
      });
      setShowNewAccountBar(false);
      setNewAccName('');
      setNewAccCash('0');
      setSelectedAccountId(created.account_id);
      setBaseCurrency(created.base_currency);
    } catch (err) {
      setPageError(parseApiError(err, locale));
    } finally {
      setCreatingAccount(false);
    }
  };

  const handleSaveRiskLimits = async (e?: React.FormEvent) => {
    e?.preventDefault();
    if (savingRisk) return;
    const initiatedKey = currentScopeKeyRef.current;
    const initiatedAccId = selectedAccountId;
    const initiatedCur = baseCurrency;
    setSavingRisk(true);
    setRiskNotice('');
    riskDraft.setError(null);
    setPageError(null);
    try {
      const nextSinglePayload = singleLimitInput.trim() || '30';
      const nextSectorPayload = sectorLimitInput.trim() || '50';
      await updatePortfolioRiskConfig({
        max_single_weight_pct: nextSinglePayload,
        max_sector_weight_pct: nextSectorPayload,
      });
      riskDraft.commit({
        single: singleLimitInput.trim() || '30.00',
        sector: sectorLimitInput.trim() || '50.00',
      });
      riskDirtyRef.current = false;
      setRiskConflict(null);
      if (currentScopeKeyRef.current === initiatedKey) {
        await loadPortfolioState(initiatedAccId, initiatedCur);
      }
      setRiskNotice(t('portfolio.riskSavedNotice'));
      emitToast({ message: t('portfolio.riskSavedNotice'), variant: 'success' });
      window.setTimeout(() => setRiskNotice(''), 2400);
    } catch (err) {
      if (currentScopeKeyRef.current === initiatedKey) {
        const parsed = parseApiError(err, locale);
        riskDraft.setError(t('portfolio.riskSaveFailNotice', { message: parsed.message }));
        setPageError(parsed);
      }
    } finally {
      setSavingRisk(false);
    }
  };

  const handleDiscardRiskDraft = (override?: { single: string; sector: string }) => {
    const nextSingle = override?.single ?? lastServerRiskRef.current?.single ?? summary?.risk_config?.max_single_weight_pct ?? '30.00';
    const nextSector = override?.sector ?? lastServerRiskRef.current?.sector ?? summary?.risk_config?.max_sector_weight_pct ?? '50.00';
    riskDraft.reset({ single: nextSingle, sector: nextSector });
    lastServerRiskRef.current = { single: nextSingle, sector: nextSector };
    riskDirtyRef.current = false;
    setRiskConflict(null);
    setRiskNotice('');
  };

  const resolveAccountForPosition = (pos: PortfolioPosition): string =>
    resolvePositionAccountId(pos, scope);

  const openInlineAlertEditor = (pos: PortfolioPosition) => {
    const accId = resolveAccountForPosition(pos);
    if (!accId) {
      emitToast({ message: t('portfolio.positionOwnerMissing'), variant: 'warning' });
      return;
    }
    const key = `${accId}:${pos.symbol}`;
    if (editingAlertKey === key) {
      setEditingAlertKey(null);
      return;
    }
    setEditingAlertKey(key);
    setTpInput(pos.take_profit_price ?? '');
    setSlInput(pos.stop_loss_price ?? '');
  };

  const handleSavePriceAlert = async (pos: PortfolioPosition) => {
    const accId = resolveAccountForPosition(pos);
    if (!accId || alertBusy) return;
    const targetAcc = accounts.find((a) => a.account_id === accId);
    const targetLabel = targetAcc ? resolveAccountDisplayLabel(targetAcc) : accId;
    const initiatedKey = currentScopeKeyRef.current;
    setAlertBusy(true);
    setPageError(null);
    try {
      await upsertPortfolioPriceAlert(pos.symbol, {
        account_id: accId,
        take_profit_price: tpInput.trim() ? tpInput.trim() : null,
        stop_loss_price: slInput.trim() ? slInput.trim() : null,
      });
      if (currentScopeKeyRef.current === initiatedKey) {
        setEditingAlertKey(null);
        await loadPortfolioState(selectedAccountId, baseCurrency);
      }
      emitToast({
        message: t('portfolio.alertSavedAccountToast', { account: targetLabel }),
        variant: 'success',
      });
    } catch (err) {
      if (currentScopeKeyRef.current === initiatedKey) {
        setPageError(parseApiError(err, locale));
      } else {
        emitToast({ message: `${targetLabel}: ${parseApiError(err, locale).message}`, variant: 'error' });
      }
    } finally {
      setAlertBusy(false);
    }
  };

  const handleClearPriceAlert = async (pos: PortfolioPosition) => {
    const accId = resolveAccountForPosition(pos);
    if (!accId || alertBusy) return;
    const targetAcc = accounts.find((a) => a.account_id === accId);
    const targetLabel = targetAcc ? resolveAccountDisplayLabel(targetAcc) : accId;
    const initiatedKey = currentScopeKeyRef.current;
    setAlertBusy(true);
    setPageError(null);
    try {
      await deletePortfolioPriceAlert(pos.symbol, accId);
      if (currentScopeKeyRef.current === initiatedKey) {
        setEditingAlertKey(null);
        await loadPortfolioState(selectedAccountId, baseCurrency);
      }
      emitToast({
        message: t('portfolio.alertSavedAccountToast', { account: targetLabel }),
        variant: 'success',
      });
    } catch (err) {
      if (currentScopeKeyRef.current === initiatedKey) {
        setPageError(parseApiError(err, locale));
      } else {
        emitToast({ message: `${targetLabel}: ${parseApiError(err, locale).message}`, variant: 'error' });
      }
    } finally {
      setAlertBusy(false);
    }
  };

  const handleDeleteTrade = async (tradeId: string) => {
    const initiatedKey = currentScopeKeyRef.current;
    setPageError(null);
    try {
      await deletePortfolioTrade(tradeId);
      if (currentScopeKeyRef.current === initiatedKey) {
        setConfirmDeleteTradeId(null);
        await loadPortfolioState(selectedAccountId, baseCurrency);
      }
    } catch (err) {
      if (currentScopeKeyRef.current === initiatedKey) {
        setPageError(parseApiError(err, locale));
      }
    }
  };

  const handleExport = async (fmt: 'csv' | 'json') => {
    if (!snapshotAligned) {
      emitToast({ message: t('portfolio.snapshotStaleNotice'), variant: 'info' });
      return;
    }
    const exportAccountId = scope.resolvedAccountId ?? undefined;
    try {
      const content = await exportPortfolioLedgerText({
        account_id: exportAccountId,
        format: fmt,
      });
      const suffix = exportAccountId ? `_${exportAccountId}` : '_all';
      triggerFileDownload(
        `mie_portfolio_backup${suffix}.${fmt}`,
        content,
        fmt === 'csv' ? 'text/csv;charset=utf-8' : 'application/json;charset=utf-8',
      );
      emitToast({
        message: t('portfolio.exportSuccessToast', { format: fmt.toUpperCase() }),
        variant: 'success',
      });
    } catch (err) {
      setPageError(parseApiError(err, locale));
    }
  };

  const hasCloudLlmReady = Boolean(
    newsConfig?.has_cloud_llm_ready || hasConfiguredCloudLlm(llmConfig),
  );
  const posLevel = formatPositionChentage(summary?.position_ratio_pct ?? '0', locale);
  const displayCur = summary?.base_currency ?? baseCurrency;
  const riskDirty = riskDraft.dirty;
  riskDirtyRef.current = riskDirty;

  const sortedPositions = useMemo(
    () => (summary?.positions ? sortPortfolioPositions(summary.positions, sortField, sortDir) : []),
    [summary?.positions, sortField, sortDir],
  );
  const visibleTrades = useMemo(
    () => filterPortfolioTrades(trades, tradeFilter),
    [trades, tradeFilter],
  );
  const fmtMoneyMasked = (val: string) => formatMaskedValue(val, maskAmounts);

  const toggleHoldingsSort = (field: PortfolioHoldingsSortField) => {
    if (sortField === field) {
      setSortDir((prev) => (prev === 'desc' ? 'asc' : 'desc'));
    } else {
      setSortField(field);
      setSortDir(field === 'symbol' ? 'asc' : 'desc');
    }
  };

  const renderSortIcon = (field: PortfolioHoldingsSortField) => {
    if (sortField !== field) return <ArrowUpDown size={11} className="opacity-60" />;
    return sortDir === 'asc' ? <ArrowUp size={11} /> : <ArrowDown size={11} />;
  };

  const bumpRiskInput = (
    field: 'single' | 'sector',
    current: string,
    delta: number,
  ) => {
    const num = Number(current);
    const next = Number.isFinite(num) ? Math.min(100, Math.max(5, Math.round(num + delta))) : 30;
    riskDraft.patch({ [field]: next.toFixed(2) });
  };

  // Donut Ring SVG geometry
  const donutRadius = 38;
  const donutCirc = 2 * Math.PI * donutRadius;
  const donutFill = (posLevel.investedPct / 100) * donutCirc;

  const renderAllocationBars = (
    title: string,
    slices: PortfolioAllocationSlice[],
    testId: string,
  ) => (
    <div className="flex flex-col gap-2" data-testid={testId}>
      <span className="eyebrow">{title}</span>
      {slices.length === 0 ? (
        <div className="rounded-md border border-[var(--hairline)] bg-[var(--surface)] px-3 py-3 text-[length:var(--text-xs)] text-[var(--ink-faint)]">
          {t('portfolio.allocEmpty')}
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {slices.slice(0, 6).map((sl) => {
            const pct = Math.max(0, Math.min(100, Number(sl.weight_pct || 0)));
            return (
              <div key={sl.key} className="flex flex-col gap-1">
                <div className="flex items-center justify-between text-[length:var(--text-xs)]">
                  <span className="truncate font-medium text-[var(--ink)]">
                    {sl.key}
                    {sl.count > 0 ? ` (${sl.count})` : ''}
                  </span>
                  <span className="font-mono text-[var(--ink-soft)] num">{sl.weight_pct}%</span>
                </div>
                <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--surface-sunk)] border border-[var(--hairline)]">
                  <div
                    className="h-full rounded-full"
                    style={{
                      width: `${pct}%`,
                      background: 'var(--accent)',
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );

  const alertTypeLabel = (type: string) => {
    if (type === 'single_stock_concentration') return t('portfolio.alertSingleType');
    if (type === 'sector_concentration') return t('portfolio.alertSectorType');
    if (type === 'take_profit_reached') return t('portfolio.alertTpType');
    return t('portfolio.alertSlType');
  };

  return (
    <main
      key="page-portfolio"
      className="page-enter relative flex min-h-0 flex-1 flex-col overflow-y-auto px-5 py-4"
      data-testid="portfolio-page"
    >
      <div className="smart-progress-anchor">
        <SmartProgressBar active={showProgress} variant="top" label={t('app.loadingBars')} />
      </div>

      {/* Top Page Header */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3 border-b border-[var(--line)] pb-3">
        <div className="flex flex-col gap-0.5">
          <div className="flex items-center gap-2">
            <h1 className="text-[1.02rem] font-semibold text-[var(--ink)]">
              {t('portfolio.pageTitle')}
            </h1>
          </div>
          <p className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">{t('portfolio.pageSubtitle')}</p>
        </div>

        {accounts.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <select
              className="select h-8 w-auto min-w-[7.5rem] py-0 text-[length:var(--text-xs)] text-[var(--ink)]"
              aria-label={t('portfolio.tradeAccountLabel')}
              data-testid="portfolio-account-select"
              value={selectedAccountId}
              onChange={(e) => {
                const next = e.target.value;
                setSelectedAccountId(next);
                const found = accounts.find((a) => a.account_id === next);
                if (found) setBaseCurrency(found.base_currency);
              }}
            >
              <option value="">{t('portfolio.scopeAll')}</option>
              {accounts.map((acc) => (
                <option key={acc.account_id} value={acc.account_id}>
                  {acc.name} ({acc.base_currency})
                </option>
              ))}
            </select>

            <button
              type="button"
              className="btn btn--quiet h-8 px-2.5 text-[length:var(--text-xs)]"
              onClick={() => setShowNewAccountBar((v) => !v)}
              data-testid="portfolio-new-account-btn"
            >
              {t('portfolio.newAccountBtn')}
            </button>

            <select
              className="select h-8 w-auto min-w-[5.2rem] py-0 font-mono text-[length:var(--text-xs)] text-[var(--ink)]"
              aria-label={t('portfolio.displayCurrencyLabel')}
              data-testid="portfolio-currency-select"
              value={baseCurrency}
              onChange={(e) => setBaseCurrency(e.target.value as PortfolioCurrencyCode)}
            >
              {PORTFOLIO_CURRENCIES.map((cur) => (
                <option key={cur} value={cur}>
                  {cur}
                </option>
              ))}
            </select>

            <button
              type="button"
              className="btn btn--primary h-8 px-3 text-[length:var(--text-xs)]"
              data-testid="portfolio-add-trade-btn"
              onClick={() => {
                setEditingTrade(null);
                setTradeModalSymbol('');
                if (scope.mode === 'single' && scope.activeAccount) {
                  setTradeModalAccountId(scope.activeAccount.account_id);
                  setTradeModalRequireAccount(false);
                } else {
                  setTradeModalAccountId('');
                  setTradeModalRequireAccount(true);
                }
                setTradeModalOpen(true);
              }}
            >
              <Plus size={13} />
              <span>{t('portfolio.addTradeBtn').replace(/^\+\s*/, '')}</span>
            </button>

            <button
              type="button"
              className="btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]"
              data-testid="portfolio-import-csv-btn"
              disabled={!scope.activeAccount}
              title={!scope.activeAccount ? t('import.selectAccountRequired') : undefined}
              onClick={() => {
                if (!scope.activeAccount) return;
                setImportModalOpen(true);
              }}
            >
              <span>{t('import.btn')}</span>
            </button>

            <button
              type="button"
              className="btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]"
              data-testid="portfolio-health-brief-btn"
              onClick={() => setBriefOpen(true)}
            >
              <Activity size={13} style={{ color: 'var(--accent)' }} />
              <span>{t('portfolio.healthBriefBtn')}</span>
            </button>

            {scope.activeAccount ? (
              <>
                <div
                  className="moss-seg"
                  role="group"
                  aria-label={`${t('portfolio.costMethodLabel')} · ${resolveAccountDisplayLabel(scope.activeAccount)}`}
                  data-testid="portfolio-cost-method-toggle"
                >
                  {(['weighted_avg', 'fifo'] as const).map((m) => {
                    const targetAcc = scope.activeAccount!;
                    const curMethod: PortfolioCostMethod =
                      targetAcc.cost_method === 'fifo' ? 'fifo' : 'weighted_avg';
                    const targetLabel = resolveAccountDisplayLabel(targetAcc);
                    return (
                      <button
                        key={m}
                        type="button"
                        className="moss-seg__btn text-[length:var(--text-xs)]"
                        data-active={curMethod === m}
                        disabled={switchingCostMethod}
                        data-testid={`portfolio-cost-${m}`}
                        onClick={async () => {
                          if (curMethod === m || switchingCostMethod) return;
                          const boundAccountId = targetAcc.account_id;
                          const boundKey = currentScopeKeyRef.current;
                          const methodLabel =
                            m === 'fifo'
                              ? t('portfolio.costMethodFifo')
                              : t('portfolio.costMethodWeighted');
                          setSwitchingCostMethod(true);
                          try {
                            await updatePortfolioCostMethod(boundAccountId, m);
                            if (currentScopeKeyRef.current === boundKey) {
                              await loadPortfolioState(selectedAccountId, baseCurrency);
                            }
                            emitToast({
                              message: t('portfolio.costMethodSwitchedAccountToast', {
                                account: targetLabel,
                                method: methodLabel,
                              }),
                              variant: 'success',
                            });
                          } catch (err) {
                            emitToast({
                              message: `${targetLabel}: ${parseApiError(err, locale).message}`,
                              variant: 'error',
                            });
                          } finally {
                            setSwitchingCostMethod(false);
                          }
                        }}
                      >
                        {m === 'fifo'
                          ? t('portfolio.costMethodFifo')
                          : t('portfolio.costMethodWeighted')}
                      </button>
                    );
                  })}
                </div>

                <button
                  ref={rebalanceBtnRef}
                  type="button"
                  className="btn btn--quiet h-8 px-2.5 text-[length:var(--text-xs)]"
                  data-testid="portfolio-rebalance-btn"
                  disabled={!snapshotAligned || loading}
                  title={!snapshotAligned ? t('portfolio.snapshotStaleNotice') : undefined}
                  onClick={() => {
                    if (!scope.activeAccount || !snapshotAligned) return;
                    setRebalanceOpen(true);
                  }}
                >
                  <Scale size={12} />
                  <span>{t('portfolio.rebalanceBtn')}</span>
                </button>
              </>
            ) : (
              <button
                ref={rebalanceBtnRef}
                type="button"
                className="btn btn--quiet h-8 px-2.5 text-[length:var(--text-xs)]"
                data-testid="portfolio-rebalance-btn"
                disabled
                title={t('portfolio.rebalanceDisabledScope')}
              >
                <Scale size={12} />
                <span>{t('portfolio.rebalanceBtn')}</span>
              </button>
            )}

            <button
              type="button"
              className={`btn h-8 px-2.5 text-[length:var(--text-xs)] ${maskAmounts ? 'btn--primary' : 'btn--quiet'}`}
              data-testid="portfolio-mask-amounts-btn"
              aria-pressed={maskAmounts}
              title={t('portfolio.maskAmountsExportHint')}
              onClick={() => setMaskAmounts((v) => !v)}
            >
              {maskAmounts ? <EyeOff size={12} /> : <Eye size={12} />}
              <span>{maskAmounts ? t('portfolio.unmaskAmountsBtn') : t('portfolio.maskAmountsBtn')}</span>
            </button>

            <button
              type="button"
              className="btn btn--quiet h-8 px-2.5 text-[length:var(--text-xs)]"
              data-testid="portfolio-export-csv-btn"
              title={maskAmounts ? t('portfolio.maskAmountsExportHint') : undefined}
              onClick={() => void handleExport('csv')}
            >
              <Download size={12} />
              <span>{t('portfolio.exportCsvBtn')}</span>
            </button>
            <button
              type="button"
              className="btn btn--quiet h-8 px-2.5 text-[length:var(--text-xs)]"
              data-testid="portfolio-export-json-btn"
              title={maskAmounts ? t('portfolio.maskAmountsExportHint') : undefined}
              onClick={() => void handleExport('json')}
            >
              <Download size={12} />
              <span>{t('portfolio.exportJsonBtn')}</span>
            </button>
          </div>
        )}
      </div>

      {accounts.length > 0 && scope.requiresAccountSelection && (
        <div
          className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] px-3.5 py-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]"
          data-testid="portfolio-scope-banner"
          role="status"
        >
          <span>
            {scope.mode === 'invalid'
              ? t('portfolio.scopeInvalidHint')
              : t('portfolio.scopeAggregateHint')}
          </span>
          {accounts.length > 0 && (
            <span className="flex flex-wrap items-center gap-1.5 font-mono text-[var(--ink-faint)]">
              {accounts.map((acc) => (
                <button
                  key={acc.account_id}
                  type="button"
                  className="chip chip--quiet hover:border-[var(--accent)] hover:text-[var(--ink)]"
                  data-testid={`portfolio-scope-pick-${acc.account_id}`}
                  onClick={() => {
                    setSelectedAccountId(acc.account_id);
                    setBaseCurrency(acc.base_currency);
                  }}
                >
                  {acc.name} ({acc.base_currency}) ·{' '}
                  {acc.cost_method === 'fifo'
                    ? t('portfolio.costMethodFifo')
                    : t('portfolio.costMethodWeighted')}
                </button>
              ))}
            </span>
          )}
        </div>
      )}

      {maskAmounts && (
        <div
          className="mb-3 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] px-3.5 py-1.5 text-[length:var(--text-xs)] text-[var(--ink-soft)]"
          data-testid="portfolio-mask-banner"
          role="status"
        >
          {t('portfolio.maskAmountsBanner')}
        </div>
      )}

      {lastImportReceipt && (
        <div
          className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--ok-ink)] bg-[var(--surface-sunk)] px-3.5 py-2 text-[length:var(--text-xs)]"
          data-testid="portfolio-last-import-receipt"
          role="status"
        >
          <div className="flex flex-wrap items-center gap-2 num text-[var(--ink-soft)]">
            <span className="font-semibold text-[var(--ink)]">{t('import.receiptTitle')}</span>
            <span>
              {t('import.receiptSummary', {
                account: lastImportReceipt.accountLabel,
                source: lastImportReceipt.sourceLabel,
                imported: lastImportReceipt.importedCount,
                valid: lastImportReceipt.validCount,
                duplicate: lastImportReceipt.duplicateCount,
                error: lastImportReceipt.errorCount,
              })}
            </span>
            <span className="text-[var(--ink-faint)]">
              {t('import.sessionReceiptNote', {
                order: lastImportReceipt.sortOrder === 'desc' ? t('import.orderDesc') : t('import.orderAsc'),
              })}
            </span>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
              onClick={() => {
                setTradeFilter(null);
                setDetailTab('trades');
              }}
            >
              {t('portfolio.viewLedgerBtn')}
            </button>
            <button
              type="button"
              className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
              onClick={() => setLastImportReceipt(null)}
            >
              {t('app.dismiss')}
            </button>
          </div>
        </div>
      )}

      {pageError && (
        <div
          className="mb-3 flex items-center justify-between gap-2 rounded-lg border border-[var(--err-ink)] bg-[var(--surface-sunk)] px-3.5 py-2 text-[length:var(--text-xs)]"
          data-testid="portfolio-page-error"
        >
          <div className="flex items-center gap-2">
            <TriangleAlert size={14} className="shrink-0 text-[var(--err-ink)]" />
            <span className="font-semibold text-[var(--err-ink)]">{pageError.title}:</span>
            <span className="text-[var(--ink-soft)]">{pageError.message}</span>
          </div>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
            onClick={() => setPageError(null)}
          >
            {t('app.dismiss')}
          </button>
        </div>
      )}

      {showNewAccountBar && accounts.length > 0 && (
        <form
          onSubmit={handleCreateExtraAccount}
          className="mb-4 flex flex-wrap items-end gap-2.5 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-3"
          data-testid="portfolio-extra-account-form"
        >
          <div className="flex flex-col gap-1">
            <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('portfolio.onboardAccountName')}
            </span>
            <input
              type="text"
              className="field h-8 text-[0.75rem]"
              required
              value={newAccName}
              onChange={(e) => setNewAccName(e.target.value)}
              placeholder={t('portfolio.newAccountTitle')}
            />
          </div>
          <div className="flex flex-col gap-1">
            <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('portfolio.onboardBaseCurrency')}
            </span>
            <select
              className="select h-8 py-0 text-[0.75rem] text-[var(--ink)]"
              value={newAccCur}
              onChange={(e) => setNewAccCur(e.target.value as PortfolioCurrencyCode)}
            >
              {PORTFOLIO_CURRENCIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>
          <div className="flex flex-col gap-1">
            <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('portfolio.onboardInitialCash')}
            </span>
            <input
              type="number"
              step="any"
              min="0"
              className="input portfolio-cash-input h-8 px-2.5 font-mono text-[0.75rem] text-[var(--ink)] num"
              value={newAccCash}
              onChange={(e) => setNewAccCash(e.target.value)}
            />
          </div>
          <button
            type="submit"
            disabled={creatingAccount}
            className="btn btn--primary h-8 px-3 text-[length:var(--text-xs)]"
          >
            {t('portfolio.onboardCreateBtn')}
          </button>
        </form>
      )}

      {/* Cold Onboarding Mode (No accounts created yet) */}
      {!loading && accounts.length === 0 ? (
        <section
          className="mx-auto my-6 w-full max-w-[540px] rounded-xl border border-[var(--line)] bg-[var(--surface)] p-6"
          data-testid="portfolio-onboarding-card"
        >
          <div className="mb-3 flex items-center gap-2">
            <Lock size={15} style={{ color: 'var(--accent)' }} />
            <span className="eyebrow">{t('portfolio.privacyChip')}</span>
          </div>
          <h2 className="text-[1.12rem] font-semibold text-[var(--ink)]">
            {t('portfolio.onboardTitle')}
          </h2>
          <p className="mt-1.5 text-[0.78rem] leading-relaxed text-[var(--ink-soft)]">
            {t('portfolio.onboardDesc')}
          </p>

          <form onSubmit={handleOnboardCreate} className="mt-4 flex flex-col gap-3">
            <div className="flex flex-col gap-1">
              <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                {t('portfolio.onboardAccountName')}
              </label>
              <input
                type="text"
                className="input h-[2.15rem] px-2.5 text-[0.8rem] text-[var(--ink)]"
                required
                data-testid="portfolio-onboard-name"
                value={onboardName}
                onChange={(e) => setOnboardName(e.target.value)}
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.onboardBaseCurrency')}
                </label>
                <select
                  className="select h-[2.15rem] px-2.5 text-[0.8rem] leading-none text-[var(--ink)]"
                  data-testid="portfolio-onboard-currency"
                  value={onboardCurrency}
                  onChange={(e) => setOnboardCurrency(e.target.value as PortfolioCurrencyCode)}
                >
                  {PORTFOLIO_CURRENCIES.map((cur) => (
                    <option key={cur} value={cur}>
                      {cur}
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex flex-col gap-1">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.onboardInitialCash')}
                </label>
                <input
                  type="number"
                  step="any"
                  min="0"
                  required
                  className="input portfolio-cash-input h-[2.15rem] px-2.5 font-mono text-[0.8rem] leading-none text-[var(--ink)] num"
                  data-testid="portfolio-onboard-cash"
                  value={onboardCash}
                  onChange={(e) => setOnboardCash(e.target.value)}
                />
              </div>
            </div>

            <p className="rounded-md border border-[var(--hairline)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--ink-faint)]">
              {t('portfolio.onboardPrivacyNote')}
            </p>

            <button
              type="submit"
              disabled={creatingAccount}
              data-testid="portfolio-onboard-submit"
              className="btn btn--primary mt-1 h-9 justify-center text-[0.8rem]"
            >
              {creatingAccount
                ? t('portfolio.onboardCreatingBtn')
                : t('portfolio.onboardCreateBtn')}
            </button>
          </form>
        </section>
      ) : summary && snapshotAligned ? (
        <div className="flex flex-col gap-4">
          <PortfolioHeroBento
            summary={summary}
            displayCur={displayCur}
            colorScheme={colorScheme}
            donutRadius={donutRadius}
            donutFill={donutFill}
            donutCirc={donutCirc}
            posLevelLabel={posLevel.label}
            maskAmounts={maskAmounts}
          />

          {scope.activeAccount ? (
            <PortfolioNavCard
              accountId={scope.activeAccount.account_id}
              accountName={scope.activeAccount.name}
              baseCurrency={scope.activeAccount.base_currency as PortfolioCurrencyCode}
              costMethod={scope.activeAccount.cost_method === 'fifo' ? 'fifo' : 'weighted_avg'}
              colorScheme={colorScheme}
              refreshTick={navRefreshTick}
              maskAmounts={maskAmounts}
              onSelectTradeDate={(tradeDate) => {
                setTradeFilter({ date: tradeDate, dateMode: 'on_or_before' });
                setDetailTab('trades');
              }}
            />
          ) : null}

          {/* Exposure Breakdown & Concentration Risk Soft Warnings */}
          <section className="moss-card flex flex-col gap-3.5 p-4">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--hairline)] pb-2.5">
              <div className="flex items-center gap-2">
                {summary.risk_alerts.length > 0 ? (
                  <ShieldAlert size={15} className="text-[var(--warn-ink)]" />
                ) : (
                  <ShieldCheck size={15} style={{ color: 'var(--accent)' }} />
                )}
                <h2 className="text-[0.84rem] font-semibold text-[var(--ink)]">
                  {t('portfolio.riskPanelTitle')}
                </h2>
                <span
                  className="chip chip--quiet text-[length:var(--text-xs)]"
                  data-testid="portfolio-alerts-badge"
                >
                  {summary.risk_alerts.length > 0
                    ? t('portfolio.alertsActiveCount', { count: summary.risk_alerts.length })
                    : t('portfolio.alertsAllClear')}
                </span>
              </div>

              <form onSubmit={handleSaveRiskLimits} className="flex flex-wrap items-center gap-2">
                <div className="flex items-center gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  <span>{t('portfolio.maxSingleLabel')}</span>
                  <div className="inline-flex items-center gap-0.5">
                    <button
                      type="button"
                      className="btn btn--ghost h-7 w-7 px-0 text-[length:var(--text-xs)]"
                      aria-label={`${t('portfolio.maxSingleLabel')} -`}
                      onClick={() => bumpRiskInput('single', singleLimitInput, -1)}
                    >
                      −
                    </button>
                    <input
                      type="number"
                      min="5"
                      max="100"
                      step="1"
                      className="input h-7 w-20 text-center font-mono text-[length:var(--text-xs)] num"
                      data-testid="risk-single-limit-input"
                      value={singleLimitInput}
                      onChange={(e) => riskDraft.patch({ single: e.target.value })}
                    />
                    <button
                      type="button"
                      className="btn btn--ghost h-7 w-7 px-0 text-[length:var(--text-xs)]"
                      aria-label={`${t('portfolio.maxSingleLabel')} +`}
                      onClick={() => bumpRiskInput('single', singleLimitInput, 1)}
                    >
                      +
                    </button>
                  </div>
                </div>
                <div className="flex items-center gap-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  <span>{t('portfolio.maxSectorLabel')}</span>
                  <div className="inline-flex items-center gap-0.5">
                    <button
                      type="button"
                      className="btn btn--ghost h-7 w-7 px-0 text-[length:var(--text-xs)]"
                      aria-label={`${t('portfolio.maxSectorLabel')} -`}
                      onClick={() => bumpRiskInput('sector', sectorLimitInput, -1)}
                    >
                      −
                    </button>
                    <input
                      type="number"
                      min="5"
                      max="100"
                      step="1"
                      className="input h-7 w-20 text-center font-mono text-[length:var(--text-xs)] num"
                      data-testid="risk-sector-limit-input"
                      value={sectorLimitInput}
                      onChange={(e) => riskDraft.patch({ sector: e.target.value })}
                    />
                    <button
                      type="button"
                      className="btn btn--ghost h-7 w-7 px-0 text-[length:var(--text-xs)]"
                      aria-label={`${t('portfolio.maxSectorLabel')} +`}
                      onClick={() => bumpRiskInput('sector', sectorLimitInput, 1)}
                    >
                      +
                    </button>
                  </div>
                </div>
                <button
                  type="submit"
                  disabled={savingRisk}
                  data-testid="risk-save-limits-btn"
                  className={`btn h-7 px-2.5 text-[length:var(--text-xs)] ${riskDirty ? 'btn--primary' : 'btn--ghost'}`}
                >
                  {savingRisk ? t('portfolio.savingRiskBtn') : t('portfolio.saveRiskBtn')}
                </button>
                {riskDirty && (
                  <button
                    type="button"
                    disabled={savingRisk}
                    data-testid="risk-discard-limits-btn"
                    className="btn btn--quiet h-7 px-2 text-[length:var(--text-xs)]"
                    onClick={() => handleDiscardRiskDraft()}
                  >
                    {t('portfolio.riskDiscardBtn')}
                  </button>
                )}
                {riskSaveError && (
                  <button
                    type="button"
                    disabled={savingRisk}
                    data-testid="risk-retry-save-btn"
                    className="btn btn--ghost h-7 px-2 text-[length:var(--text-xs)] text-[var(--danger-ink)]"
                    onClick={() => void handleSaveRiskLimits()}
                  >
                    {t('portfolio.riskRetryBtn')}
                  </button>
                )}
                {riskNotice && (
                  <span className="text-[length:var(--text-xs)] text-[var(--accent-text)]">
                    {riskNotice}
                  </span>
                )}
              </form>
            </div>

            {riskSaveError && (
              <div
                role="alert"
                data-testid="risk-save-error"
                className="rounded border border-[var(--danger-ink)] bg-[var(--surface-soft)] px-3 py-1.5 text-[length:var(--text-xs)] text-[var(--danger-ink)]"
              >
                {riskSaveError}
              </div>
            )}

            {riskConflict && (
              <div
                role="alert"
                data-testid="risk-conflict-banner"
                className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--warn-ink)] bg-[var(--surface-soft)] px-3 py-1.5 text-[length:var(--text-xs)] text-[var(--warn-ink)]"
              >
                <span>
                  {t('portfolio.riskConflictNotice', {
                    single: riskConflict.single,
                    sector: riskConflict.sector,
                  })}
                </span>
                <button
                  type="button"
                  className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                  data-testid="risk-accept-server-btn"
                  onClick={() => handleDiscardRiskDraft(riskConflict)}
                >
                  {t('portfolio.riskAcceptServerBtn')}
                </button>
              </div>
            )}

            <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
              {renderAllocationBars(
                t('portfolio.sectorAllocTitle'),
                summary.sector_allocation,
                'portfolio-sector-bars',
              )}
              {renderAllocationBars(
                t('portfolio.regionAllocTitle'),
                summary.market_allocation,
                'portfolio-region-bars',
              )}
            </div>

            {summary.risk_alerts.length > 0 && (
              <div
                className="grid grid-cols-1 gap-2 sm:grid-cols-2"
                data-testid="portfolio-risk-alerts-list"
              >
                {summary.risk_alerts.map((al, idx) => (
                  <div
                    key={`${al.alert_type}-${al.symbol ?? al.sector ?? idx}`}
                    className="flex items-start gap-2 rounded-lg border px-3 py-2 text-[length:var(--text-xs)]"
                    style={{
                      borderColor:
                        al.severity === 'opportunity' ? 'var(--accent)' : 'var(--warn-ink)',
                      background: 'var(--surface-sunk)',
                    }}
                    data-testid={`risk-alert-${al.alert_type}`}
                  >
                    <Bell
                      size={13}
                      className="mt-0.5 shrink-0"
                      style={{
                        color:
                          al.severity === 'opportunity' ? 'var(--accent)' : 'var(--warn-ink)',
                      }}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="font-semibold text-[var(--ink)]">
                        {alertTypeLabel(al.alert_type)}
                        {al.symbol ? ` · ${al.symbol}` : al.sector ? ` · ${al.sector}` : ''}
                      </div>
                      <div className="text-[var(--ink-soft)]">
                        {al.alert_type === 'single_stock_concentration'
                          ? t('portfolio.riskMsgSingle', {
                              symbol: al.symbol ?? '',
                              actual: al.actual_value,
                              threshold: al.threshold_value,
                            })
                          : al.alert_type === 'sector_concentration'
                            ? t('portfolio.riskMsgSector', {
                                sector: al.sector ?? '',
                                actual: al.actual_value,
                                threshold: al.threshold_value,
                              })
                            : al.alert_type === 'take_profit_reached'
                              ? t('portfolio.riskMsgTakeProfit', {
                                  symbol: al.symbol ?? '',
                                  actual: al.actual_value,
                                  threshold: al.threshold_value,
                                })
                              : al.alert_type === 'stop_loss_reached'
                                ? t('portfolio.riskMsgStopLoss', {
                                    symbol: al.symbol ?? '',
                                    actual: al.actual_value,
                                    threshold: al.threshold_value,
                                  })
                                : al.message}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}
          </section>

          {/* Bottom Holdings & Trade Ledger Table Card */}
          <section className="moss-card flex flex-col gap-3 p-4">
            <div className="flex items-center justify-between gap-2 border-b border-[var(--hairline)] pb-2.5">
              <div className="seg seg--compact">
                <button
                  type="button"
                  className="seg__item"
                  data-active={detailTab === 'holdings'}
                  data-testid="portfolio-tab-holdings"
                  onClick={() => setDetailTab('holdings')}
                >
                  {t('portfolio.tabHoldings', { count: summary.positions.length })}
                </button>
                <button
                  type="button"
                  className="seg__item"
                  data-active={detailTab === 'trades'}
                  data-testid="portfolio-tab-trades"
                  onClick={() => setDetailTab('trades')}
                >
                  {t('portfolio.tabTrades', { count: trades.length })}
                </button>
              </div>
              {detailTab === 'trades' && tradeFilter && (
                <div
                  className="flex flex-wrap items-center gap-1.5 text-[length:var(--text-xs)]"
                  data-testid="portfolio-trades-filter-bar"
                >
                  {tradeFilter.symbol && (
                    <span className="chip chip--quiet font-mono">{tradeFilter.symbol}</span>
                  )}
                  {tradeFilter.date && (
                    <span className="chip chip--quiet font-mono num">≤ {tradeFilter.date}</span>
                  )}
                  <span className="num text-[var(--ink-faint)]">
                    {visibleTrades.length} / {trades.length}
                  </span>
                  <button
                    type="button"
                    className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                    data-testid="portfolio-trades-filter-clear"
                    onClick={() => setTradeFilter(null)}
                  >
                    {t('portfolio.clearDrillFilterBtn')}
                  </button>
                </div>
              )}
            </div>

            {detailTab === 'holdings' ? (
              summary.positions.length === 0 ? (
                <div className="flex flex-col items-center justify-center gap-2 py-8 text-center">
                  <Briefcase size={24} className="text-[var(--ink-faint)]" />
                  <div className="text-[0.84rem] font-semibold text-[var(--ink)]">
                    {t('portfolio.holdingsEmptyTitle')}
                  </div>
                  <p className="max-w-md text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                    {t('portfolio.holdingsEmptyDesc')}
                  </p>
                </div>
              ) : (
                <div className="portfolio-table-wrap overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[length:var(--text-xs)]">
                    <thead className="portfolio-table-head">
                      <tr className="border-b border-[var(--line)] text-[length:var(--text-xs)] uppercase text-[var(--ink-faint)]">
                        <th
                          className="py-2 pr-3"
                          aria-sort={
                            sortField === 'symbol'
                              ? sortDir === 'asc'
                                ? 'ascending'
                                : 'descending'
                              : 'none'
                          }
                        >
                          <button
                            type="button"
                            className="table-sort-btn"
                            data-testid="portfolio-sort-symbol"
                            onClick={() => toggleHoldingsSort('symbol')}
                          >
                            <span>{t('portfolio.colSymbol')}</span>
                            {renderSortIcon('symbol')}
                          </button>
                        </th>
                        <th
                          className="px-2 py-2 text-right"
                          aria-sort={
                            sortField === 'qty'
                              ? sortDir === 'asc'
                                ? 'ascending'
                                : 'descending'
                              : 'none'
                          }
                        >
                          <button
                            type="button"
                            className="table-sort-btn ml-auto"
                            data-testid="portfolio-sort-qty"
                            onClick={() => toggleHoldingsSort('qty')}
                          >
                            <span>{t('portfolio.colQty')}</span>
                            {renderSortIcon('qty')}
                          </button>
                        </th>
                        <th className="px-2 py-2 text-right">{t('portfolio.colCost')}</th>
                        <th className="px-2 py-2 text-right">{t('portfolio.colLatest')}</th>
                        <th
                          className="px-2 py-2 text-right"
                          aria-sort={
                            sortField === 'weight'
                              ? sortDir === 'asc'
                                ? 'ascending'
                                : 'descending'
                              : 'none'
                          }
                        >
                          <button
                            type="button"
                            className="table-sort-btn ml-auto"
                            data-testid="portfolio-sort-weight"
                            onClick={() => toggleHoldingsSort('weight')}
                          >
                            <span>{t('portfolio.colWeight')}</span>
                            {renderSortIcon('weight')}
                          </button>
                        </th>
                        <th
                          className="px-2 py-2 text-right"
                          aria-sort={
                            sortField === 'pnl'
                              ? sortDir === 'asc'
                                ? 'ascending'
                                : 'descending'
                              : 'none'
                          }
                        >
                          <button
                            type="button"
                            className="table-sort-btn ml-auto"
                            data-testid="portfolio-sort-pnl"
                            onClick={() => toggleHoldingsSort('pnl')}
                          >
                            <span>{t('portfolio.colPnl')}</span>
                            {renderSortIcon('pnl')}
                          </button>
                        </th>
                        <th className="px-2 py-2">{t('portfolio.colAlerts')}</th>
                        <th className="py-2 pl-2 text-right">{t('portfolio.colActions')}</th>
                      </tr>
                    </thead>
                    <tbody className="selectable">
                      {sortedPositions.map((pos) => {
                        const rowAlertKey = `${resolveAccountForPosition(pos)}:${pos.symbol}`;
                        const isEditingThisAlert = editingAlertKey === rowAlertKey;
                        const pnlCls = resolvePortfolioPnlClass(
                          pos.unrealized_pnl_base,
                          colorScheme,
                        );
                        const pnlVal = Number(pos.unrealized_pnl_base || 0);
                        const weightPct = Math.max(0, Math.min(100, Number(pos.weight_pct || 0)));
                        return (
                          <React.Fragment key={`${pos.account_id ?? 'c'}-${pos.symbol}`}>
                            <tr
                              className="border-b border-[var(--hairline)] hover:bg-[var(--surface-sunk)]"
                              data-testid={`portfolio-holding-row-${pos.symbol}`}
                            >
                              <td className="py-2.5 pr-3">
                                <div className="flex items-center gap-2">
                                  <button
                                    type="button"
                                    className="chip chip--quiet inline-flex items-center gap-1 font-mono text-[length:var(--text-xs)] hover:border-[var(--accent)] hover:text-[var(--accent-text)]"
                                    data-testid={`holding-jump-${pos.symbol}`}
                                    title={t('portfolio.jumpChartBtn')}
                                    onClick={() => onSelectMarketSymbol(pos.symbol)}
                                  >
                                    <LineChart size={11} />
                                    <span>{pos.symbol}</span>
                                  </button>
                                  <div className="min-w-0">
                                    <div className="truncate font-medium text-[var(--ink)]">
                                      {pos.name}
                                    </div>
                                    <div className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                                      {pos.region} · {pos.sector}
                                    </div>
                                  </div>
                                </div>
                              </td>
                              <td className="px-2 py-2.5 text-right font-mono num">
                                {formatPortfolioQty(pos.quantity)}
                              </td>
                              <td className="px-2 py-2.5 text-right font-mono num">
                                {fmtMoneyMasked(formatMoneyWithCurrency(pos.avg_cost, pos.currency))}
                              </td>
                              <td className="px-2 py-2.5 text-right font-mono num">
                                <div>{formatMoneyWithCurrency(pos.latest_price, pos.currency)}</div>
                                {pos.price_source === 'cost_fallback' && (
                                  <div className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                                    {t('portfolio.priceSourceCostFallback')}
                                  </div>
                                )}
                              </td>
                              <td className="px-2 py-2.5 text-right font-mono font-medium num">
                                <div className="inline-flex flex-col items-end gap-1">
                                  <span>{pos.weight_pct}%</span>
                                  <span
                                    aria-hidden="true"
                                    className="h-1 w-14 overflow-hidden rounded-full bg-[var(--surface-sunk)]"
                                  >
                                    <span
                                      className="block h-full rounded-full bg-[var(--accent)]"
                                      style={{ width: `${weightPct}%` }}
                                    />
                                  </span>
                                </div>
                              </td>
                              <td className={`px-2 py-2.5 text-right font-mono num ${pnlCls}`}>
                                <div>
                                  {maskAmounts
                                    ? fmtMoneyMasked('')
                                    : `${pnlVal > 0 ? '▲ ' : pnlVal < 0 ? '▼ ' : ''}${formatSignedMoney(pos.unrealized_pnl_base, displayCur)}`}
                                </div>
                                <div className="text-[length:var(--text-xs)]">
                                  {formatSignedPct(pos.unrealized_pnl_pct)}
                                </div>
                              </td>
                              <td className="px-2 py-2.5">
                                <button
                                  type="button"
                                  className="btn btn--ghost h-6 px-2 font-mono text-[length:var(--text-xs)]"
                                  data-testid={`holding-alert-btn-${pos.symbol}`}
                                  onClick={() => openInlineAlertEditor(pos)}
                                >
                                  {pos.take_profit_price || pos.stop_loss_price
                                    ? `${t('portfolio.tpShort')}:${pos.take_profit_price ?? '—'} / ${t('portfolio.slShort')}:${pos.stop_loss_price ?? '—'}`
                                    : t('portfolio.editAlertBtn')}
                                </button>
                              </td>
                              <td className="py-2.5 pl-2 text-right">
                                <div className="inline-flex items-center gap-1">
                                  <button
                                    type="button"
                                    className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                                    data-testid={`holding-trades-${pos.symbol}`}
                                    onClick={() => {
                                      setTradeFilter({ symbol: pos.symbol });
                                      setDetailTab('trades');
                                    }}
                                  >
                                    {t('portfolio.viewTradesBtn')}
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                                    onClick={() => {
                                      const ownerAccId = resolveAccountForPosition(pos);
                                      if (!ownerAccId) {
                                        emitToast({
                                          message: t('portfolio.positionOwnerMissing'),
                                          variant: 'warning',
                                        });
                                        return;
                                      }
                                      setEditingTrade(null);
                                      setTradeModalSymbol(pos.symbol);
                                      setTradeModalAccountId(ownerAccId);
                                      setTradeModalRequireAccount(false);
                                      setTradeModalOpen(true);
                                    }}
                                  >
                                    {t('portfolio.quickTradeBtn')}
                                  </button>
                                </div>
                              </td>
                            </tr>
                            {isEditingThisAlert && (
                              <tr className="border-b border-[var(--line)] bg-[var(--surface-sunk)]">
                                <td colSpan={8} className="px-3 py-2.5">
                                  <div className="flex flex-wrap items-center gap-2.5 text-[length:var(--text-xs)]">
                                    <span className="font-mono font-semibold text-[var(--ink)]">
                                      {pos.symbol}
                                    </span>
                                    <label className="flex items-center gap-1 text-[var(--ink-soft)]">
                                      <span>{t('portfolio.tpLabel')}</span>
                                      <input
                                        type="number"
                                        step="any"
                                        min="0"
                                        data-testid={`alert-tp-input-${pos.symbol}`}
                                        className="field h-7 w-28 font-mono text-[length:var(--text-xs)] num"
                                        value={tpInput}
                                        onChange={(e) => setTpInput(e.target.value)}
                                        placeholder="—"
                                      />
                                    </label>
                                    <label className="flex items-center gap-1 text-[var(--ink-soft)]">
                                      <span>{t('portfolio.slLabel')}</span>
                                      <input
                                        type="number"
                                        step="any"
                                        min="0"
                                        data-testid={`alert-sl-input-${pos.symbol}`}
                                        className="field h-7 w-28 font-mono text-[length:var(--text-xs)] num"
                                        value={slInput}
                                        onChange={(e) => setSlInput(e.target.value)}
                                        placeholder="—"
                                      />
                                    </label>
                                    <button
                                      type="button"
                                      disabled={alertBusy}
                                      data-testid={`alert-save-btn-${pos.symbol}`}
                                      className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
                                      onClick={() => void handleSavePriceAlert(pos)}
                                    >
                                      {t('portfolio.saveAlertBtn')}
                                    </button>
                                    {(pos.take_profit_price || pos.stop_loss_price) && (
                                      <button
                                        type="button"
                                        disabled={alertBusy}
                                        className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                                        onClick={() => void handleClearPriceAlert(pos)}
                                      >
                                        {t('portfolio.clearAlertBtn')}
                                      </button>
                                    )}
                                  </div>
                                </td>
                              </tr>
                            )}
                          </React.Fragment>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )
            ) : trades.length === 0 ? (
              <div className="py-8 text-center text-[0.78rem] text-[var(--ink-soft)]">
                {t('portfolio.tradesEmptyTitle')}
              </div>
            ) : (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[length:var(--text-xs)]">
                  <thead className="portfolio-table-head">
                    <tr className="border-b border-[var(--line)] text-[length:var(--text-xs)] uppercase text-[var(--ink-faint)]">
                      <th className="py-2 pr-3">{t('portfolio.colTradeDate')}</th>
                      <th className="px-2 py-2">{t('portfolio.colTradeType')}</th>
                      <th className="px-2 py-2">{t('portfolio.colSymbol')}</th>
                      <th className="px-2 py-2 text-right">{t('portfolio.colTradePrice')}</th>
                      <th className="px-2 py-2 text-right">{t('portfolio.colQty')}</th>
                      <th className="px-2 py-2 text-right">{t('portfolio.colTradeFee')}</th>
                      <th className="px-2 py-2">{t('portfolio.colTradeNotes')}</th>
                      <th className="py-2 pl-2 text-right">{t('portfolio.colActions')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleTrades.map((tr) => (
                      <tr
                        key={tr.trade_id}
                        className="border-b border-[var(--hairline)] hover:bg-[var(--surface-sunk)]"
                      >
                        <td className="py-2 pr-3 font-mono num text-[var(--ink-soft)]">
                          {tr.trade_date}
                        </td>
                        <td className="px-2 py-2">
                          <span className="chip chip--quiet text-[length:var(--text-xs)]">
                            {t(`portfolio.type${tr.trade_type}`)}
                          </span>
                        </td>
                        <td className="px-2 py-2 font-mono">{tr.symbol || '—'}</td>
                        <td className="px-2 py-2 text-right font-mono num">
                          {fmtMoneyMasked(formatMoneyWithCurrency(tr.price, tr.currency))}
                        </td>
                        <td className="px-2 py-2 text-right font-mono num">
                          {tr.trade_type === 'BUY' || tr.trade_type === 'SELL' ? tr.quantity : '—'}
                        </td>
                        <td className="px-2 py-2 text-right font-mono num">{fmtMoneyMasked(tr.fee)}</td>
                        <td className="max-w-[180px] truncate px-2 py-2 text-[var(--ink-soft)]">
                          {tr.notes || '—'}
                        </td>
                        <td className="py-2 pl-2 text-right">
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              type="button"
                              className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                              onClick={() => {
                                setEditingTrade(tr);
                                setTradeModalSymbol('');
                                setTradeModalOpen(true);
                              }}
                            >
                              <Edit3 size={10} />
                              <span>{t('portfolio.editTradeBtn')}</span>
                            </button>
                            {confirmDeleteTradeId === tr.trade_id ? (
                              <button
                                type="button"
                                className="btn h-6 border-[var(--err-ink)] px-2 text-[length:var(--text-xs)] text-[var(--err-ink)]"
                                onClick={() => void handleDeleteTrade(tr.trade_id)}
                              >
                                {t('portfolio.confirmDeleteTradeBtn')}
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                                onClick={() => setConfirmDeleteTradeId(tr.trade_id)}
                              >
                                <Trash2 size={10} />
                                <span>{t('portfolio.deleteTradeBtn')}</span>
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </div>
      ) : loading ? (
        <PortfolioSkeleton />
      ) : null}

      <TradeImportModal
        isOpen={importModalOpen}
        accountId={scope.activeAccount?.account_id ?? ''}
        accountLabel={scope.activeAccount ? resolveAccountDisplayLabel(scope.activeAccount) : undefined}
        onClose={() => setImportModalOpen(false)}
        onImported={(importedAccountId, receipt) => {
          if (receipt) {
            setLastImportReceipt(buildImportSessionReceiptView(receipt));
          }
          const targetId = importedAccountId ?? scope.activeAccount?.account_id;
          if (!targetId || targetId === scope.resolvedAccountId || !selectedAccountId) {
            void loadPortfolioState(selectedAccountId, baseCurrency);
          }
        }}
      />

      <TradeEntryModal
        isOpen={tradeModalOpen}
        accounts={accounts}
        defaultAccountId={tradeModalAccountId}
        requireExplicitAccount={tradeModalRequireAccount}
        initialSymbol={tradeModalSymbol}
        editingTrade={editingTrade}
        securities={securities}
        onClose={() => {
          setTradeModalOpen(false);
          setEditingTrade(null);
          setTradeModalAccountId('');
          setTradeModalRequireAccount(false);
        }}
        onSaved={(savedAccountId) => {
          if (!savedAccountId || !selectedAccountId || savedAccountId === selectedAccountId) {
            void loadPortfolioState(selectedAccountId, baseCurrency);
          }
        }}
      />

      <PortfolioHealthBriefModal
        isOpen={briefOpen}
        accountId={scope.resolvedAccountId ?? undefined}
        baseCurrency={displayCur}
        colorScheme={colorScheme}
        hasCloudLlmReady={hasCloudLlmReady}
        onClose={() => setBriefOpen(false)}
        onOpenLlmSettings={() => onOpenSettings?.('news_llm')}
        onSelectMarketSymbol={onSelectMarketSymbol}
      />

      {scope.activeAccount && snapshotAligned && (
        <PortfolioRebalanceDrawer
          isOpen={rebalanceOpen}
          accountId={scope.activeAccount.account_id}
          accountName={scope.activeAccount.name}
          baseCurrency={scope.activeAccount.base_currency as PortfolioCurrencyCode}
          positions={summary?.positions ?? []}
          onClose={() => {
            setRebalanceOpen(false);
            window.setTimeout(() => rebalanceBtnRef.current?.focus(), 0);
          }}
        />
      )}
    </main>
  );
};
