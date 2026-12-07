import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  Bell,
  Briefcase,
  Download,
  Edit3,
  LineChart,
  Lock,
  Plus,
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
  updatePortfolioRiskConfig,
  upsertPortfolioPriceAlert,
} from '../api';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { hasConfiguredCloudLlm } from '../lib/newsUtils';
import {
  PORTFOLIO_CURRENCIES,
  formatMoneyWithCurrency,
  formatPositionChentage,
  formatSignedMoney,
  formatSignedPct,
  resolvePortfolioPnlClass,
} from '../lib/portfolioUtils';
import type {
  ColorScheme,
  LLMGatewayConfigSummary,
  NewsConfigResponse,
  PortfolioAccount,
  PortfolioAllocationSlice,
  PortfolioCurrencyCode,
  PortfolioPosition,
  PortfolioSummary,
  PortfolioTrade,
  Security,
} from '../types';
import { NewsLlmSettingsModal } from './NewsLlmSettingsModal';
import { PortfolioHealthBriefModal } from './PortfolioHealthBriefModal';
import { SmartProgressBar } from './SmartProgressBar';
import { TradeEntryModal } from './TradeEntryModal';

interface PortfolioPageProps {
  colorScheme: ColorScheme;
  securities: Security[];
  onSelectMarketSymbol: (symbol: string) => void;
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
}) => {
  const { locale, t } = useI18n();

  const [loading, setLoading] = useState(true);
  const [accounts, setAccounts] = useState<PortfolioAccount[]>([]);
  const [selectedAccountId, setSelectedAccountId] = useState<string>('');
  const [baseCurrency, setBaseCurrency] = useState<PortfolioCurrencyCode>('CNY');
  const [summary, setSummary] = useState<PortfolioSummary | null>(null);
  const [trades, setTrades] = useState<PortfolioTrade[]>([]);
  const [pageError, setPageError] = useState<FriendlyError | null>(null);

  // Onboarding / Create account state
  const [onboardName, setOnboardName] = useState('主账户');
  const [onboardCurrency, setOnboardCurrency] = useState<PortfolioCurrencyCode>('CNY');
  const [onboardCash, setOnboardCash] = useState('100000');
  const [creatingAccount, setCreatingAccount] = useState(false);
  const [showNewAccountBar, setShowNewAccountBar] = useState(false);
  const [newAccName, setNewAccName] = useState('');
  const [newAccCur, setNewAccCur] = useState<PortfolioCurrencyCode>('USD');
  const [newAccCash, setNewAccCash] = useState('0');

  // Risk thresholds state
  const [singleLimitInput, setSingleLimitInput] = useState('30.00');
  const [sectorLimitInput, setSectorLimitInput] = useState('50.00');
  const [savingRisk, setSavingRisk] = useState(false);
  const [riskNotice, setRiskNotice] = useState('');

  // Bottom panel tab + inline price alert editor
  const [detailTab, setDetailTab] = useState<'holdings' | 'trades'>('holdings');
  const [editingAlertKey, setEditingAlertKey] = useState<string | null>(null);
  const [tpInput, setTpInput] = useState('');
  const [slInput, setSlInput] = useState('');
  const [alertBusy, setAlertBusy] = useState(false);
  const [confirmDeleteTradeId, setConfirmDeleteTradeId] = useState<string | null>(null);

  // Modals: Trade Entry, AI Portfolio Health Brief, Cloud LLM Settings
  const [tradeModalOpen, setTradeModalOpen] = useState(false);
  const [tradeModalSymbol, setTradeModalSymbol] = useState('');
  const [editingTrade, setEditingTrade] = useState<PortfolioTrade | null>(null);
  const [briefOpen, setBriefOpen] = useState(false);
  const [llmSettingsOpen, setLlmSettingsOpen] = useState(false);
  const [newsConfig, setNewsConfig] = useState<NewsConfigResponse | null>(null);
  const [llmConfig, setLlmConfig] = useState<LLMGatewayConfigSummary | null>(null);

  const showProgress = useDelayedLoading(loading, 250, 280);

  const loadPortfolioState = useCallback(
    async (accId: string, cur: PortfolioCurrencyCode) => {
      setLoading(true);
      setPageError(null);
      try {
        const accList = await fetchPortfolioAccounts();
        setAccounts(accList);

        const resolvedAccId =
          accId && accList.some((a) => a.account_id === accId) ? accId : '';
        if (accId && !resolvedAccId) {
          setSelectedAccountId('');
        }

        if (accList.length === 0) {
          setSummary(null);
          setTrades([]);
          return;
        }

        const [sumRes, trRes] = await Promise.all([
          fetchPortfolioSummary({
            account_id: resolvedAccId || undefined,
            base_currency: cur,
          }),
          fetchPortfolioTrades({
            account_id: resolvedAccId || undefined,
          }),
        ]);
        setSummary(sumRes);
        setTrades(trRes);
        setSingleLimitInput(sumRes.risk_config?.max_single_weight_pct || '30.00');
        setSectorLimitInput(sumRes.risk_config?.max_sector_weight_pct || '50.00');
      } catch (err) {
        setPageError(parseApiError(err, locale));
      } finally {
        setLoading(false);
      }
    },
    [locale],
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

  const handleSaveRiskLimits = async (e: React.FormEvent) => {
    e.preventDefault();
    if (savingRisk) return;
    setSavingRisk(true);
    setRiskNotice('');
    setPageError(null);
    try {
      await updatePortfolioRiskConfig({
        max_single_weight_pct: singleLimitInput.trim() || '30',
        max_sector_weight_pct: sectorLimitInput.trim() || '50',
      });
      await loadPortfolioState(selectedAccountId, baseCurrency);
      setRiskNotice(t('portfolio.riskSavedNotice'));
      window.setTimeout(() => setRiskNotice(''), 2400);
    } catch (err) {
      setPageError(parseApiError(err, locale));
    } finally {
      setSavingRisk(false);
    }
  };

  const resolveAccountForPosition = (pos: PortfolioPosition): string => {
    if (pos.account_id) return pos.account_id;
    if (selectedAccountId) return selectedAccountId;
    return accounts[0]?.account_id ?? '';
  };

  const openInlineAlertEditor = (pos: PortfolioPosition) => {
    const key = `${resolveAccountForPosition(pos)}:${pos.symbol}`;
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
    setAlertBusy(true);
    setPageError(null);
    try {
      await upsertPortfolioPriceAlert(pos.symbol, {
        account_id: accId,
        take_profit_price: tpInput.trim() ? tpInput.trim() : null,
        stop_loss_price: slInput.trim() ? slInput.trim() : null,
      });
      setEditingAlertKey(null);
      await loadPortfolioState(selectedAccountId, baseCurrency);
    } catch (err) {
      setPageError(parseApiError(err, locale));
    } finally {
      setAlertBusy(false);
    }
  };

  const handleClearPriceAlert = async (pos: PortfolioPosition) => {
    const accId = resolveAccountForPosition(pos);
    if (!accId || alertBusy) return;
    setAlertBusy(true);
    setPageError(null);
    try {
      await deletePortfolioPriceAlert(pos.symbol, accId);
      setEditingAlertKey(null);
      await loadPortfolioState(selectedAccountId, baseCurrency);
    } catch (err) {
      setPageError(parseApiError(err, locale));
    } finally {
      setAlertBusy(false);
    }
  };

  const handleDeleteTrade = async (tradeId: string) => {
    setPageError(null);
    try {
      await deletePortfolioTrade(tradeId);
      setConfirmDeleteTradeId(null);
      await loadPortfolioState(selectedAccountId, baseCurrency);
    } catch (err) {
      setPageError(parseApiError(err, locale));
    }
  };

  const handleExport = async (fmt: 'csv' | 'json') => {
    try {
      const content = await exportPortfolioLedgerText({
        account_id: selectedAccountId || undefined,
        format: fmt,
      });
      triggerFileDownload(
        `mie_portfolio_backup.${fmt}`,
        content,
        fmt === 'csv' ? 'text/csv;charset=utf-8' : 'application/json;charset=utf-8',
      );
    } catch (err) {
      setPageError(parseApiError(err, locale));
    }
  };

  const hasCloudLlmReady = Boolean(
    newsConfig?.has_cloud_llm_ready || hasConfiguredCloudLlm(llmConfig),
  );
  const posLevel = formatPositionChentage(summary?.position_ratio_pct ?? '0', locale);
  const displayCur = summary?.base_currency ?? baseCurrency;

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
        <div className="rounded-md border border-[var(--hairline)] bg-[var(--surface)] px-3 py-3 text-[0.72rem] text-[var(--ink-faint)]">
          {t('portfolio.allocEmpty')}
        </div>
      ) : (
        <div className="flex flex-col gap-2">
          {slices.slice(0, 6).map((sl) => {
            const pct = Math.max(0, Math.min(100, Number(sl.weight_pct || 0)));
            return (
              <div key={sl.key} className="flex flex-col gap-1">
                <div className="flex items-center justify-between text-[0.72rem]">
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
            <Briefcase size={16} style={{ color: 'var(--accent)' }} />
            <h1 className="text-[1.02rem] font-semibold text-[var(--ink)]">
              {t('portfolio.pageTitle')}
            </h1>
            <span className="chip chip--quiet inline-flex items-center gap-1 text-[0.65rem]">
              <Lock size={10} />
              <span>{t('portfolio.privacyChip')}</span>
            </span>
          </div>
          <p className="text-[0.72rem] text-[var(--ink-soft)]">{t('portfolio.pageSubtitle')}</p>
        </div>

        {accounts.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <select
              className="field h-8 text-[0.73rem]"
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
              className="btn btn--quiet h-8 px-2.5 text-[0.72rem]"
              onClick={() => setShowNewAccountBar((v) => !v)}
              data-testid="portfolio-new-account-btn"
            >
              {t('portfolio.newAccountBtn')}
            </button>

            <select
              className="field h-8 font-mono text-[0.73rem]"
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
              className="btn btn--primary h-8 px-3 text-[0.74rem]"
              data-testid="portfolio-add-trade-btn"
              onClick={() => {
                setEditingTrade(null);
                setTradeModalSymbol('');
                setTradeModalOpen(true);
              }}
            >
              <Plus size={13} />
              <span>{t('portfolio.addTradeBtn').replace(/^\+\s*/, '')}</span>
            </button>

            <button
              type="button"
              className="btn btn--quiet h-8 px-3 text-[0.73rem]"
              data-testid="portfolio-health-brief-btn"
              onClick={() => setBriefOpen(true)}
            >
              <Activity size={13} style={{ color: 'var(--accent)' }} />
              <span>{t('portfolio.healthBriefBtn')}</span>
            </button>

            <button
              type="button"
              className="btn btn--quiet h-8 px-2.5 text-[0.7rem]"
              data-testid="portfolio-export-csv-btn"
              onClick={() => void handleExport('csv')}
            >
              <Download size={12} />
              <span>{t('portfolio.exportCsvBtn')}</span>
            </button>
            <button
              type="button"
              className="btn btn--quiet h-8 px-2.5 text-[0.7rem]"
              data-testid="portfolio-export-json-btn"
              onClick={() => void handleExport('json')}
            >
              <Download size={12} />
              <span>{t('portfolio.exportJsonBtn')}</span>
            </button>
          </div>
        )}
      </div>

      {pageError && (
        <div
          className="mb-3 flex items-center justify-between gap-2 rounded-lg border border-[var(--err-ink)] bg-[var(--surface-sunk)] px-3.5 py-2 text-[0.74rem]"
          data-testid="portfolio-page-error"
        >
          <div className="flex items-center gap-2">
            <TriangleAlert size={14} className="shrink-0 text-[var(--err-ink)]" />
            <span className="font-semibold text-[var(--err-ink)]">{pageError.title}:</span>
            <span className="text-[var(--ink-soft)]">{pageError.message}</span>
          </div>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[0.68rem]"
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
            <span className="text-[0.68rem] text-[var(--ink-soft)]">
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
            <span className="text-[0.68rem] text-[var(--ink-soft)]">
              {t('portfolio.onboardBaseCurrency')}
            </span>
            <select
              className="field h-8 text-[0.75rem]"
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
            <span className="text-[0.68rem] text-[var(--ink-soft)]">
              {t('portfolio.onboardInitialCash')}
            </span>
            <input
              type="number"
              step="any"
              min="0"
              className="field h-8 font-mono text-[0.75rem]"
              value={newAccCash}
              onChange={(e) => setNewAccCash(e.target.value)}
            />
          </div>
          <button
            type="submit"
            disabled={creatingAccount}
            className="btn btn--primary h-8 px-3 text-[0.73rem]"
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
              <label className="text-[0.72rem] text-[var(--ink-soft)]">
                {t('portfolio.onboardAccountName')}
              </label>
              <input
                type="text"
                className="field text-[0.8rem]"
                required
                data-testid="portfolio-onboard-name"
                value={onboardName}
                onChange={(e) => setOnboardName(e.target.value)}
              />
            </div>

            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <div className="flex flex-col gap-1">
                <label className="text-[0.72rem] text-[var(--ink-soft)]">
                  {t('portfolio.onboardBaseCurrency')}
                </label>
                <select
                  className="field text-[0.8rem]"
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
                <label className="text-[0.72rem] text-[var(--ink-soft)]">
                  {t('portfolio.onboardInitialCash')}
                </label>
                <input
                  type="number"
                  step="any"
                  min="0"
                  required
                  className="field font-mono text-[0.8rem] num"
                  data-testid="portfolio-onboard-cash"
                  value={onboardCash}
                  onChange={(e) => setOnboardCash(e.target.value)}
                />
              </div>
            </div>

            <p className="rounded-md border border-[var(--hairline)] bg-[var(--surface-sunk)] px-3 py-2 text-[0.7rem] text-[var(--ink-faint)]">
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
      ) : summary ? (
        <div className="flex flex-col gap-4">
          {/* Hero 3-Card Bento Row */}
          <section className="grid grid-cols-1 gap-3 lg:grid-cols-3">
            {/* 1. Large Serif Total Assets */}
            <div className="moss-card flex flex-col justify-between p-4">
              <div>
                <span className="eyebrow">{t('portfolio.totalAssetsLabel')}</span>
                <div
                  className="mt-2 text-[2rem] leading-none tracking-tight text-[var(--ink)] num"
                  style={{ fontFamily: 'var(--font-serif)' }}
                  data-testid="portfolio-total-assets"
                >
                  {formatMoneyWithCurrency(summary.total_assets, displayCur)}
                </div>
              </div>
              <div className="mt-4 grid grid-cols-2 gap-2 border-t border-[var(--hairline)] pt-2.5 text-[0.74rem]">
                <div>
                  <div className="text-[var(--ink-faint)]">{t('portfolio.marketValueLabel')}</div>
                  <div className="mt-0.5 font-mono font-medium text-[var(--ink)] num">
                    {formatMoneyWithCurrency(summary.total_market_value, displayCur)}
                  </div>
                </div>
                <div>
                  <div className="text-[var(--ink-faint)]">{t('portfolio.availableCashLabel')}</div>
                  <div className="mt-0.5 font-mono font-medium text-[var(--ink)] num">
                    {formatMoneyWithCurrency(summary.available_cash, displayCur)}
                  </div>
                </div>
              </div>
            </div>

            {/* 2. Position Utilization Pure Inline SVG Donut Ring */}
            <div className="moss-card flex items-center gap-4 p-4">
              <div className="relative h-24 w-24 shrink-0" data-testid="portfolio-donut-wrap">
                <svg
                  viewBox="0 0 96 96"
                  width="96"
                  height="96"
                  aria-label={t('portfolio.positionLevelTitle')}
                >
                  <circle
                    cx="48"
                    cy="48"
                    r={donutRadius}
                    fill="none"
                    stroke="var(--surface-sunk)"
                    strokeWidth="10"
                  />
                  <circle
                    cx="48"
                    cy="48"
                    r={donutRadius}
                    fill="none"
                    stroke="var(--accent)"
                    strokeWidth="10"
                    strokeLinecap="round"
                    strokeDasharray={`${donutFill} ${donutCirc}`}
                    transform="rotate(-90 48 48)"
                  />
                </svg>
                <div className="pointer-events-none absolute inset-0 flex items-center justify-center">
                  <span className="font-mono text-[0.82rem] font-semibold text-[var(--ink)] num">
                    {summary.position_ratio_pct}%
                  </span>
                </div>
              </div>
              <div className="flex min-w-0 flex-col gap-1">
                <span className="eyebrow">{t('portfolio.positionLevelTitle')}</span>
                <div
                  className="text-[0.9rem] font-semibold text-[var(--ink)]"
                  data-testid="portfolio-position-cheng"
                >
                  {posLevel.label}
                </div>
                <div className="text-[0.7rem] text-[var(--ink-soft)]">
                  {summary.positions_count} positions · {summary.trades_count} entries
                </div>
              </div>
            </div>

            {/* 3. Today & Cumulative P&L Card (Follows CN/US Color Scheme) */}
            <div className="moss-card flex flex-col justify-between p-4">
              <div className="grid grid-cols-2 gap-3">
                <div>
                  <span className="eyebrow">{t('portfolio.todayPnlLabel')}</span>
                  <div
                    className={`mt-1.5 font-mono text-[1.06rem] font-semibold num ${resolvePortfolioPnlClass(
                      summary.today_estimated_pnl,
                      colorScheme,
                    )}`}
                  >
                    {formatSignedMoney(summary.today_estimated_pnl, displayCur)}
                  </div>
                  <div
                    className={`font-mono text-[0.72rem] num ${resolvePortfolioPnlClass(
                      summary.today_estimated_pnl_pct,
                      colorScheme,
                    )}`}
                  >
                    {formatSignedPct(summary.today_estimated_pnl_pct)}
                  </div>
                </div>
                <div>
                  <span className="eyebrow">{t('portfolio.unrealizedPnlLabel')}</span>
                  <div
                    className={`mt-1.5 font-mono text-[1.06rem] font-semibold num ${resolvePortfolioPnlClass(
                      summary.total_unrealized_pnl,
                      colorScheme,
                    )}`}
                  >
                    {formatSignedMoney(summary.total_unrealized_pnl, displayCur)}
                  </div>
                  <div
                    className={`font-mono text-[0.72rem] num ${resolvePortfolioPnlClass(
                      summary.total_unrealized_pnl_pct,
                      colorScheme,
                    )}`}
                  >
                    {formatSignedPct(summary.total_unrealized_pnl_pct)}
                  </div>
                </div>
              </div>
              <div className="mt-3 border-t border-[var(--hairline)] pt-2 text-[0.7rem] text-[var(--ink-soft)] font-mono num">
                {t('portfolio.realizedDividendLabel', {
                  realized: formatSignedMoney(summary.total_realized_pnl, displayCur),
                  dividend: formatMoneyWithCurrency(summary.total_dividend_income, displayCur),
                })}
              </div>
            </div>
          </section>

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
                  className="chip chip--quiet text-[0.66rem]"
                  data-testid="portfolio-alerts-badge"
                >
                  {summary.risk_alerts.length > 0
                    ? t('portfolio.alertsActiveCount', { count: summary.risk_alerts.length })
                    : t('portfolio.alertsAllClear')}
                </span>
              </div>

              <form onSubmit={handleSaveRiskLimits} className="flex flex-wrap items-center gap-2">
                <label className="flex items-center gap-1 text-[0.7rem] text-[var(--ink-soft)]">
                  <span>{t('portfolio.maxSingleLabel')}</span>
                  <input
                    type="number"
                    min="5"
                    max="100"
                    step="1"
                    className="field h-7 w-16 font-mono text-[0.72rem] num"
                    data-testid="risk-single-limit-input"
                    value={singleLimitInput}
                    onChange={(e) => setSingleLimitInput(e.target.value)}
                  />
                </label>
                <label className="flex items-center gap-1 text-[0.7rem] text-[var(--ink-soft)]">
                  <span>{t('portfolio.maxSectorLabel')}</span>
                  <input
                    type="number"
                    min="5"
                    max="100"
                    step="1"
                    className="field h-7 w-16 font-mono text-[0.72rem] num"
                    data-testid="risk-sector-limit-input"
                    value={sectorLimitInput}
                    onChange={(e) => setSectorLimitInput(e.target.value)}
                  />
                </label>
                <button
                  type="submit"
                  disabled={savingRisk}
                  data-testid="risk-save-limits-btn"
                  className="btn btn--quiet h-7 px-2.5 text-[0.7rem]"
                >
                  {savingRisk ? t('portfolio.savingRiskBtn') : t('portfolio.saveRiskBtn')}
                </button>
                {riskNotice && (
                  <span className="text-[0.68rem]" style={{ color: 'var(--accent)' }}>
                    {riskNotice}
                  </span>
                )}
              </form>
            </div>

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
                    className="flex items-start gap-2 rounded-lg border px-3 py-2 text-[0.73rem]"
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
                      <div className="text-[var(--ink-soft)]">{al.message}</div>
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
            </div>

            {detailTab === 'holdings' ? (
              summary.positions.length === 0 ? (
                <div className="flex flex-col items-center justify-center gap-2 py-8 text-center">
                  <Briefcase size={24} className="text-[var(--ink-faint)]" />
                  <div className="text-[0.84rem] font-semibold text-[var(--ink)]">
                    {t('portfolio.holdingsEmptyTitle')}
                  </div>
                  <p className="max-w-md text-[0.74rem] text-[var(--ink-soft)]">
                    {t('portfolio.holdingsEmptyDesc')}
                  </p>
                </div>
              ) : (
                <div className="overflow-x-auto">
                  <table className="w-full border-collapse text-left text-[0.75rem]">
                    <thead>
                      <tr className="border-b border-[var(--line)] text-[0.68rem] uppercase text-[var(--ink-faint)]">
                        <th className="py-2 pr-3">{t('portfolio.colSymbol')}</th>
                        <th className="px-2 py-2 text-right">{t('portfolio.colQty')}</th>
                        <th className="px-2 py-2 text-right">{t('portfolio.colCost')}</th>
                        <th className="px-2 py-2 text-right">{t('portfolio.colLatest')}</th>
                        <th className="px-2 py-2 text-right">{t('portfolio.colWeight')}</th>
                        <th className="px-2 py-2 text-right">{t('portfolio.colPnl')}</th>
                        <th className="px-2 py-2">{t('portfolio.colAlerts')}</th>
                        <th className="py-2 pl-2 text-right">{t('portfolio.colActions')}</th>
                      </tr>
                    </thead>
                    <tbody>
                      {summary.positions.map((pos) => {
                        const rowAlertKey = `${resolveAccountForPosition(pos)}:${pos.symbol}`;
                        const isEditingThisAlert = editingAlertKey === rowAlertKey;
                        const pnlCls = resolvePortfolioPnlClass(
                          pos.unrealized_pnl_base,
                          colorScheme,
                        );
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
                                    className="chip chip--quiet inline-flex items-center gap-1 font-mono text-[0.72rem] hover:border-[var(--accent)] hover:text-[var(--accent)]"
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
                                    <div className="text-[0.65rem] text-[var(--ink-faint)]">
                                      {pos.region} · {pos.sector}
                                    </div>
                                  </div>
                                </div>
                              </td>
                              <td className="px-2 py-2.5 text-right font-mono num">{pos.quantity}</td>
                              <td className="px-2 py-2.5 text-right font-mono num">
                                {formatMoneyWithCurrency(pos.avg_cost, pos.currency)}
                              </td>
                              <td className="px-2 py-2.5 text-right font-mono num">
                                <div>{formatMoneyWithCurrency(pos.latest_price, pos.currency)}</div>
                                {pos.price_source === 'cost_fallback' && (
                                  <div className="text-[0.62rem] text-[var(--ink-faint)]">
                                    {t('portfolio.priceSourceCostFallback')}
                                  </div>
                                )}
                              </td>
                              <td className="px-2 py-2.5 text-right font-mono font-medium num">
                                {pos.weight_pct}%
                              </td>
                              <td className={`px-2 py-2.5 text-right font-mono num ${pnlCls}`}>
                                <div>{formatSignedMoney(pos.unrealized_pnl_base, displayCur)}</div>
                                <div className="text-[0.66rem]">
                                  {formatSignedPct(pos.unrealized_pnl_pct)}
                                </div>
                              </td>
                              <td className="px-2 py-2.5">
                                <button
                                  type="button"
                                  className="btn btn--quiet h-6 px-2 font-mono text-[0.68rem]"
                                  data-testid={`holding-alert-btn-${pos.symbol}`}
                                  onClick={() => openInlineAlertEditor(pos)}
                                >
                                  {pos.take_profit_price || pos.stop_loss_price
                                    ? `${t('portfolio.tpShort')}:${pos.take_profit_price ?? '—'} / ${t('portfolio.slShort')}:${pos.stop_loss_price ?? '—'}`
                                    : t('portfolio.editAlertBtn')}
                                </button>
                              </td>
                              <td className="py-2.5 pl-2 text-right">
                                <button
                                  type="button"
                                  className="btn btn--quiet h-6 px-2 text-[0.68rem]"
                                  onClick={() => {
                                    setEditingTrade(null);
                                    setTradeModalSymbol(pos.symbol);
                                    setTradeModalOpen(true);
                                  }}
                                >
                                  {t('portfolio.quickTradeBtn')}
                                </button>
                              </td>
                            </tr>
                            {isEditingThisAlert && (
                              <tr className="border-b border-[var(--line)] bg-[var(--surface-sunk)]">
                                <td colSpan={8} className="px-3 py-2.5">
                                  <div className="flex flex-wrap items-center gap-2.5 text-[0.72rem]">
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
                                        className="field h-7 w-28 font-mono text-[0.72rem] num"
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
                                        className="field h-7 w-28 font-mono text-[0.72rem] num"
                                        value={slInput}
                                        onChange={(e) => setSlInput(e.target.value)}
                                        placeholder="—"
                                      />
                                    </label>
                                    <button
                                      type="button"
                                      disabled={alertBusy}
                                      data-testid={`alert-save-btn-${pos.symbol}`}
                                      className="btn btn--primary h-7 px-3 text-[0.7rem]"
                                      onClick={() => void handleSavePriceAlert(pos)}
                                    >
                                      {t('portfolio.saveAlertBtn')}
                                    </button>
                                    {(pos.take_profit_price || pos.stop_loss_price) && (
                                      <button
                                        type="button"
                                        disabled={alertBusy}
                                        className="btn btn--quiet h-7 px-2.5 text-[0.7rem]"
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
                <table className="w-full border-collapse text-left text-[0.74rem]">
                  <thead>
                    <tr className="border-b border-[var(--line)] text-[0.68rem] uppercase text-[var(--ink-faint)]">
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
                    {trades.map((tr) => (
                      <tr
                        key={tr.trade_id}
                        className="border-b border-[var(--hairline)] hover:bg-[var(--surface-sunk)]"
                      >
                        <td className="py-2 pr-3 font-mono num text-[var(--ink-soft)]">
                          {tr.trade_date}
                        </td>
                        <td className="px-2 py-2">
                          <span className="chip chip--quiet text-[0.66rem]">
                            {t(`portfolio.type${tr.trade_type}`)}
                          </span>
                        </td>
                        <td className="px-2 py-2 font-mono">{tr.symbol || '—'}</td>
                        <td className="px-2 py-2 text-right font-mono num">
                          {formatMoneyWithCurrency(tr.price, tr.currency)}
                        </td>
                        <td className="px-2 py-2 text-right font-mono num">
                          {tr.trade_type === 'BUY' || tr.trade_type === 'SELL' ? tr.quantity : '—'}
                        </td>
                        <td className="px-2 py-2 text-right font-mono num">{tr.fee}</td>
                        <td className="max-w-[180px] truncate px-2 py-2 text-[var(--ink-soft)]">
                          {tr.notes || '—'}
                        </td>
                        <td className="py-2 pl-2 text-right">
                          <div className="inline-flex items-center gap-1.5">
                            <button
                              type="button"
                              className="btn btn--quiet h-6 px-2 text-[0.66rem]"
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
                                className="btn h-6 border-[var(--err-ink)] px-2 text-[0.66rem] text-[var(--err-ink)]"
                                onClick={() => void handleDeleteTrade(tr.trade_id)}
                              >
                                {t('portfolio.confirmDeleteTradeBtn')}
                              </button>
                            ) : (
                              <button
                                type="button"
                                className="btn btn--quiet h-6 px-2 text-[0.66rem]"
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
      ) : null}

      <TradeEntryModal
        isOpen={tradeModalOpen}
        accounts={accounts}
        defaultAccountId={selectedAccountId || accounts[0]?.account_id || ''}
        initialSymbol={tradeModalSymbol}
        editingTrade={editingTrade}
        securities={securities}
        onClose={() => {
          setTradeModalOpen(false);
          setEditingTrade(null);
        }}
        onSaved={() => {
          void loadPortfolioState(selectedAccountId, baseCurrency);
        }}
      />

      <PortfolioHealthBriefModal
        isOpen={briefOpen}
        accountId={selectedAccountId || undefined}
        baseCurrency={displayCur}
        colorScheme={colorScheme}
        hasCloudLlmReady={hasCloudLlmReady}
        onClose={() => setBriefOpen(false)}
        onOpenLlmSettings={() => setLlmSettingsOpen(true)}
        onSelectMarketSymbol={onSelectMarketSymbol}
      />

      <NewsLlmSettingsModal
        isOpen={llmSettingsOpen}
        initialTab="llm"
        newsConfig={newsConfig}
        llmConfig={llmConfig}
        onClose={() => setLlmSettingsOpen(false)}
        onConfigUpdated={(nextNews, nextLlm) => {
          setNewsConfig(nextNews);
          setLlmConfig(nextLlm);
        }}
      />
    </main>
  );
};
