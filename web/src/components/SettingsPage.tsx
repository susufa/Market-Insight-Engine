import React, { useCallback, useEffect, useState } from 'react';
import {
  Activity,
  CheckCircle2,
  Clock,
  Cpu,
  Database,
  Download,
  FolderOpen,
  HardDrive,
  MonitorCog,
  Newspaper,
  Palette,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldAlert,
  ShieldCheck,
  Trash2,
  TriangleAlert,
} from 'lucide-react';
import {
  clearSystemCache,
  compactStorage,
  exportSystemLogs,
  fetchHealth,
  fetchLlmConfig,
  fetchNewsConfig,
  fetchPortfolioRiskConfig,
  fetchStorageStats,
  fetchSystemInfo,
  fetchSystemOverview,
  pruneIntradayStorage,
  updatePortfolioRiskConfig,
} from '../api';
import type { FontScale } from '../hooks/useUiPreferences';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import type { Locale, TranslationKey } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type {
  CacheClearResponse,
  ColorScheme,
  DesktopPreferences,
  HealthState,
  LLMGatewayConfigSummary,
  NewsConfigResponse,
  PortfolioRiskConfig,
  SettingsTabId,
  StorageCompactResponse,
  StorageStatsResponse,
  SystemInfoResponse,
  SystemOverview,
  ThemeMode,
} from '../types';
import { NewsLlmConfigForm } from './NewsLlmConfigForm';
import { ProviderSettingsForm } from './ProviderSettingsForm';
import { DiagnosticsMetricsCard } from './DiagnosticsMetricsCard';
import { SecurityAuditSettingsPanel } from './SecurityAuditSettingsPanel';
import { AlertWebhookSettings } from './AlertWebhookSettings';
import { DesktopShellSettingsCard } from './DesktopShellSettingsCard';
import { SettingsQualityTab } from './SettingsQualityTab';
import { SettingsScheduleTab } from './SettingsScheduleTab';
import { SettingsAppearanceTab } from './SettingsAppearanceTab';

export interface SettingsPageProps {
  activeTab: SettingsTabId;
  onTabChange: (tab: SettingsTabId) => void;
  onBackToMarket?: () => void;
  theme: ThemeMode;
  onToggleTheme: () => void;
  colorScheme: ColorScheme;
  onColorSchemeChange: (cs: ColorScheme) => void;
  fontScale: FontScale;
  onFontScaleChange: (scale: FontScale) => void;
  dockCollapsed: boolean;
  onDockCollapsedChange: (collapsed: boolean) => void;
  chartFocusMode?: boolean;
  onChartFocusModeChange?: (next: boolean) => void;
  onResetLayout?: () => void;
  health: HealthState;
  onHealthUpdate: (next: HealthState) => void;
  isDesktop: boolean;
  closeToTray?: boolean;
  resizable?: boolean;
  sizePreset?: string;
  onUpdateDesktopPrefs?: (prefs: DesktopPreferences) => Promise<void>;
  onApplyWindowPreset?: (preset: 'compact' | 'standard' | 'large') => Promise<void>;
  onOpenDataDir?: () => Promise<boolean>;
  onResetDefaultIndices: () => Promise<void> | void;
  onNewsLlmConfigUpdated?: (nextNews: NewsConfigResponse, nextLlm: LLMGatewayConfigSummary) => void;
  onUnsavedChangesChange?: (dirty: boolean) => void;
}

export const SETTINGS_TABS: Array<{
  id: SettingsTabId;
  labelKey: TranslationKey;
  icon: React.ReactNode;
}> = [
  { id: 'appearance', labelKey: 'settings.tab.appearance', icon: <Palette size={15} /> },
  { id: 'providers', labelKey: 'settings.tab.providers', icon: <MonitorCog size={15} /> },
  { id: 'news_llm', labelKey: 'settings.tab.newsLlm', icon: <Newspaper size={15} /> },
  { id: 'storage_risk', labelKey: 'settings.tab.storageRisk', icon: <HardDrive size={15} /> },
  { id: 'schedules', labelKey: 'settings.tab.schedules', icon: <Clock size={15} /> },
  { id: 'quality', labelKey: 'settings.tab.quality', icon: <ShieldAlert size={15} /> },
  { id: 'security', labelKey: 'settings.tab.security', icon: <ShieldCheck size={15} /> },
  { id: 'system', labelKey: 'settings.tab.system', icon: <Activity size={15} /> },
];

const LOCALE_CHOICES: Array<{ id: Locale; label: string }> = [
  { id: 'zh-CN', label: '简体中文' },
  { id: 'zh-TW', label: '繁體中文' },
  { id: 'en-US', label: 'English' },
];

/** Reload `custom-theme.css` strictly via external `<link>` query parameter (CSP-safe). */
export function refreshCustomThemeStylesheet(): string {
  const baseUrl =
    (typeof import.meta !== 'undefined' && import.meta.env?.BASE_URL) || './';
  const normalizedBase = baseUrl.endsWith('/') ? baseUrl : `${baseUrl}/`;
  const nextHref = `${normalizedBase}custom-theme.css?t=${Date.now()}`;
  if (typeof document === 'undefined' || !document.head) return nextHref;
  const existing = Array.from(document.querySelectorAll('link[rel="stylesheet"]')).find((el) =>
    (el.getAttribute('href') || '').includes('custom-theme.css'),
  ) as HTMLLinkElement | undefined;
  if (existing) {
    existing.href = nextHref;
  } else if (typeof document.createElement === 'function') {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = nextHref;
    document.head.appendChild(link);
  }
  return nextHref;
}

/**
 * Full-page pure-matte Settings Center organizing appearance, data providers,
 * news & dual LLM, storage & risk thresholds, and system diagnostics under 5 tabs.
 */
export const SettingsPage: React.FC<SettingsPageProps> = ({
  activeTab,
  onTabChange,
  onBackToMarket: _onBackToMarket,
  theme,
  onToggleTheme,
  colorScheme,
  onColorSchemeChange,
  fontScale,
  onFontScaleChange,
  dockCollapsed,
  onDockCollapsedChange,
  chartFocusMode,
  onChartFocusModeChange,
  onResetLayout,
  health,
  onHealthUpdate,
  isDesktop,
  closeToTray = false,
  resizable = true,
  sizePreset = 'standard',
  onUpdateDesktopPrefs,
  onApplyWindowPreset,
  onOpenDataDir,
  onResetDefaultIndices,
  onNewsLlmConfigUpdated,
  onUnsavedChangesChange,
}) => {
  const { locale, t } = useI18n();

  const [systemInfo, setSystemInfo] = useState<SystemInfoResponse | null>(null);
  const [overview, setOverview] = useState<SystemOverview | null>(null);
  const [storageStats, setStorageStats] = useState<StorageStatsResponse | null>(null);
  const [riskConfig, setRiskConfig] = useState<PortfolioRiskConfig | null>(null);
  const [riskLoadError, setRiskLoadError] = useState<string | null>(null);
  const [singleLimitInput, setSingleLimitInput] = useState('');
  const [sectorLimitInput, setSectorLimitInput] = useState('');

  const [newsConfig, setNewsConfig] = useState<NewsConfigResponse | null>(null);
  const [llmConfig, setLlmConfig] = useState<LLMGatewayConfigSummary | null>(null);

  const [themeRefreshNotice, setThemeRefreshNotice] = useState<string | null>(null);
  const [storageBusy, setStorageBusy] = useState(false);
  const [pruningBusy, setPruningBusy] = useState(false);
  const [riskSaving, setRiskSaving] = useState(false);
  const [probingHealth, setProbingHealth] = useState(false);
  const [clearingCache, setClearingCache] = useState(false);
  const [exportingDiag, setExportingDiag] = useState(false);
  const [resettingIndices, setResettingIndices] = useState(false);

  const [compactResult, setCompactResult] = useState<StorageCompactResponse | null>(null);
  const [cacheResult, setCacheResult] = useState<CacheClearResponse | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);
  const [actionError, setActionError] = useState<FriendlyError | null>(null);
  const [providersDirty, setProvidersDirty] = useState(false);
  const [newsLlmDirty, setNewsLlmDirty] = useState(false);
  const [pendingTab, setPendingTab] = useState<SettingsTabId | null>(null);

  const riskDirty = Boolean(
    activeTab === 'storage_risk' &&
      riskConfig !== null &&
      (singleLimitInput !== riskConfig.max_single_weight_pct ||
        sectorLimitInput !== riskConfig.max_sector_weight_pct),
  );
  const hasUnsavedChanges =
    (activeTab === 'providers' && providersDirty) ||
    (activeTab === 'news_llm' && newsLlmDirty) ||
    riskDirty;

  useEffect(() => {
    onUnsavedChangesChange?.(hasUnsavedChanges);
    return () => onUnsavedChangesChange?.(false);
  }, [hasUnsavedChanges, onUnsavedChangesChange]);

  useEffect(() => {
    if (typeof window === 'undefined' || !hasUnsavedChanges) return undefined;
    const onBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => window.removeEventListener('beforeunload', onBeforeUnload);
  }, [hasUnsavedChanges]);

  const loadSystemMeta = useCallback(async () => {
    try {
      const [info, ov] = await Promise.all([fetchSystemInfo(), fetchSystemOverview()]);
      setSystemInfo(info);
      setOverview(ov);
    } catch {
      /* ignore transient offline metadata load */
    }
  }, []);

  const loadStorageAndRisk = useCallback(async () => {
    try {
      const st = await fetchStorageStats();
      setStorageStats(st);
    } catch {
      /* ignore transient storage stats load error */
    }
    try {
      const rc = await fetchPortfolioRiskConfig();
      setRiskLoadError(null);
      setRiskConfig(rc);
      setSingleLimitInput(rc.max_single_weight_pct);
      setSectorLimitInput(rc.max_sector_weight_pct);
    } catch (err) {
      const friendly = parseApiError(err, locale);
      setRiskLoadError(t('settings.sr.riskLoadFail', { message: friendly.message }));
    }
  }, [locale, t]);

  const loadNewsAndLlm = useCallback(async () => {
    try {
      const [nc, lc] = await Promise.all([fetchNewsConfig(), fetchLlmConfig()]);
      setNewsConfig(nc);
      setLlmConfig(lc);
    } catch {
      /* ignore transient config load error */
    }
  }, []);

  useEffect(() => {
    void loadSystemMeta();
  }, [loadSystemMeta]);

  useEffect(() => {
    if (activeTab === 'storage_risk') {
      void loadStorageAndRisk();
    } else if (activeTab === 'news_llm') {
      void loadNewsAndLlm();
    } else if (activeTab === 'system' || activeTab === 'appearance' || activeTab === 'providers') {
      void loadSystemMeta();
    }
  }, [activeTab, loadStorageAndRisk, loadNewsAndLlm, loadSystemMeta]);

  const handleRefreshCustomCss = async () => {
    refreshCustomThemeStylesheet();
    setThemeRefreshNotice(t('settings.app.customCssRefreshed'));
    await loadSystemMeta();
  };

  const handleCompactStorage = async () => {
    if (storageBusy) return;
    setStorageBusy(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const rep = await compactStorage(false);
      setCompactResult(rep);
      setActionNotice(
        t('settings.sr.compactDone', {
          hot: rep.compacted_hot_files,
          rows: rep.rows_compacted,
          ms: rep.duration_ms.toFixed(0),
        }),
      );
      await loadStorageAndRisk();
    } catch (err) {
      setActionError(parseApiError(err, locale));
    } finally {
      setStorageBusy(false);
    }
  };

  const handlePruneIntraday = async () => {
    if (pruningBusy) return;
    setPruningBusy(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const rep = await pruneIntradayStorage(false);
      setActionNotice(
        t('dock.gov.intradayPrunedNotice', {
          deleted: rep.deleted_files,
          trimmed: rep.trimmed_files,
          mb: (rep.reclaimed_bytes / (1024 * 1024)).toFixed(2),
        }),
      );
      await loadStorageAndRisk();
    } catch (err) {
      setActionError(parseApiError(err, locale));
    } finally {
      setPruningBusy(false);
    }
  };

  const handleSaveRiskConfig = async (singleVal: string, sectorVal: string) => {
    if (riskSaving) return;
    setRiskSaving(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const saved = await updatePortfolioRiskConfig({
        max_single_weight_pct: singleVal,
        max_sector_weight_pct: sectorVal,
      });
      setRiskConfig(saved);
      setSingleLimitInput(saved.max_single_weight_pct);
      setSectorLimitInput(saved.max_sector_weight_pct);
      setActionNotice(t('settings.sr.riskSaved'));
      emitToast({ message: t('settings.sr.riskSaved'), variant: 'success' });
    } catch (err) {
      setActionError(parseApiError(err, locale));
    } finally {
      setRiskSaving(false);
    }
  };

  const handleProbeHealth = async () => {
    if (probingHealth) return;
    setProbingHealth(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const h = await fetchHealth();
      onHealthUpdate(h ? 'live' : 'offline');
      await loadSystemMeta();
      setActionNotice(h ? t('settings.sys.probeOk') : t('settings.sys.probeOffline'));
    } catch (err) {
      setActionError(parseApiError(err, locale));
    } finally {
      setProbingHealth(false);
    }
  };

  const handleResetIndices = async () => {
    if (resettingIndices) return;
    setResettingIndices(true);
    setActionError(null);
    setActionNotice(null);
    try {
      await onResetDefaultIndices();
      setActionNotice(t('sys.indicesResetOk'));
    } catch (err) {
      setActionError(parseApiError(err, locale));
    } finally {
      setResettingIndices(false);
    }
  };

  const handleClearCache = async () => {
    if (clearingCache) return;
    setClearingCache(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const res = await clearSystemCache();
      setCacheResult(res);
      const clearedNotice = t('settings.sys.cacheClearedNotice', {
        total: res.cleared_entries,
        bars: res.bars_cache_cleared,
        analytics: res.analytics_cache_cleared,
        read: res.sqlite_read_cache_cleared,
      });
      setActionNotice(clearedNotice);
      emitToast({ message: clearedNotice, variant: 'success' });
    } catch (err) {
      setActionError(parseApiError(err, locale));
    } finally {
      setClearingCache(false);
    }
  };

  const handleExportDiagnostics = async () => {
    if (exportingDiag) return;
    setExportingDiag(true);
    setActionError(null);
    setActionNotice(null);
    try {
      const { blob, filename } = await exportSystemLogs({ format: 'zip', limit: 1500 });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setActionNotice(t('logs.exportOk', { filename }));
    } catch (err) {
      setActionError(parseApiError(err, locale));
    } finally {
      setExportingDiag(false);
    }
  };

  const handleOpenLogsDir = async () => {
    setActionError(null);
    const bridgeFn = window.pywebview?.api?.open_logs_dir;
    if (typeof bridgeFn === 'function') {
      try {
        await bridgeFn();
        setActionNotice(t('logs.openDirDesktopOk'));
        return;
      } catch {
        /* ignore fallback */
      }
    }
    setActionNotice(t('settings.sys.openLogsWebHint'));
  };

  const handleOpenDataDir = async () => {
    setActionError(null);
    if (typeof onOpenDataDir === 'function') {
      const ok = await onOpenDataDir();
      if (ok) {
        setActionNotice(t('settings.sys.openDataDesktopOk'));
        return;
      }
    }
    const bridgeFn = window.pywebview?.api?.open_data_dir;
    if (typeof bridgeFn === 'function') {
      try {
        await bridgeFn();
        setActionNotice(t('settings.sys.openDataDesktopOk'));
        return;
      } catch {
        /* ignore fallback */
      }
    }
    setActionNotice(t('settings.sys.openDataWebHint'));
  };

  const providerEntries = Object.entries(overview?.providers ?? {});
  const intradayInfo = storageStats?.intraday;
  const quotaPct = storageStats ? Math.min(100, Math.max(0, storageStats.quota_usage_pct)) : 0;

  return (
    <section className="settings-page" aria-label={t('settings.aria')} data-testid="settings-page">
      <div className="logs-toolbar">
        <h1 className="text-[0.95rem] font-semibold text-[var(--ink)]">{t('settings.title')}</h1>
      </div>

      <div className="settings-shell">
        <nav className="settings-nav" aria-label={t('settings.navAria')}>
          {SETTINGS_TABS.map((tab) => (
            <button
              key={tab.id}
              type="button"
              className="settings-nav__item"
              data-testid={`settings-tab-${tab.id}`}
              data-active={activeTab === tab.id}
              aria-current={activeTab === tab.id ? 'page' : undefined}
              onClick={() => {
                if (tab.id === activeTab) return;
                if (hasUnsavedChanges) {
                  setPendingTab(tab.id);
                  return;
                }
                setPendingTab(null);
                setActionNotice(null);
                setActionError(null);
                onTabChange(tab.id);
              }}
            >
              {tab.icon}
              <span>{t(tab.labelKey)}</span>
            </button>
          ))}
        </nav>

        <div className="settings-content selectable" data-testid={`settings-panel-${activeTab}`}>
          {pendingTab && (
            <div
              className="settings-dirty-bar"
              style={{ position: 'static', marginTop: 0 }}
              data-testid="settings-dirty-confirm-bar"
              role="alert"
            >
              <span className="text-[length:var(--text-xs)] font-semibold text-[var(--warn-ink)]">
                {t('settings.leaveDirtyConfirm')}
              </span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                  data-testid="settings-dirty-stay-btn"
                  onClick={() => setPendingTab(null)}
                >
                  {t('modal.dirtyKeepBtn')}
                </button>
                <button
                  type="button"
                  className="btn h-7 border-[var(--warn-ink)] px-2.5 text-[length:var(--text-xs)] text-[var(--warn-ink)]"
                  data-testid="settings-dirty-discard-btn"
                  onClick={() => {
                    const next = pendingTab;
                    setPendingTab(null);
                    setProvidersDirty(false);
                    setNewsLlmDirty(false);
                    if (riskConfig) {
                      setSingleLimitInput(riskConfig.max_single_weight_pct);
                      setSectorLimitInput(riskConfig.max_sector_weight_pct);
                    }
                    onTabChange(next);
                  }}
                >
                  {t('modal.dirtyDiscardBtn')}
                </button>
              </div>
            </div>
          )}
          {actionError && (
            <div className="note note--warn justify-between gap-2">
              <div className="flex items-start gap-2">
                <TriangleAlert size={14} className="mt-0.5 shrink-0" />
                <div className="flex flex-col gap-0.5">
                  <span className="font-semibold">{actionError.title}</span>
                  <span>{actionError.message}</span>
                </div>
              </div>
            </div>
          )}

          {actionNotice && (
            <div className="note note--ok" data-testid="settings-action-notice">
              <CheckCircle2 size={14} className="shrink-0" />
              <span>{actionNotice}</span>
            </div>
          )}

          {activeTab === 'appearance' && (
            <SettingsAppearanceTab
              theme={theme}
              onToggleTheme={onToggleTheme}
              colorScheme={colorScheme}
              onColorSchemeChange={onColorSchemeChange}
              localeChoices={LOCALE_CHOICES}
              fontScale={fontScale}
              onFontScaleChange={onFontScaleChange}
              dockCollapsed={dockCollapsed}
              onDockCollapsedChange={onDockCollapsedChange}
              chartFocusMode={chartFocusMode}
              onChartFocusModeChange={onChartFocusModeChange}
              onResetLayout={onResetLayout}
              systemInfo={systemInfo}
              themeRefreshNotice={themeRefreshNotice}
              onRefreshCustomCss={() => void handleRefreshCustomCss()}
            />
          )}

          {activeTab === 'providers' && (
            <div className="flex flex-col gap-3">
              <div className="moss-card p-3.5 gap-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2">
                  <div className="flex items-center gap-2">
                    <MonitorCog size={15} style={{ color: 'var(--accent)' }} />
                    <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                      {t('prov.title')}
                    </span>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="chip chip--quiet num">
                      {t('settings.prov.cooldownBadge', {
                        sec: (systemInfo?.em_cooldown_seconds ?? 300).toFixed(0),
                      })}
                    </span>
                    <span
                      className={'chip ' + (systemInfo?.proxy_configured ? 'chip--ok' : 'chip--quiet')}
                    >
                      {systemInfo?.proxy_configured
                        ? t('settings.prov.proxyActive')
                        : t('settings.prov.proxyUnset')}
                    </span>
                  </div>
                </div>
                <div className="note note--info text-[length:var(--text-xs)]">
                  <span>{t('settings.prov.smartRoutingNote')}</span>
                </div>
                <ProviderSettingsForm
                  mode="page"
                  onDirtyChange={setProvidersDirty}
                  onConfigSaved={() => void loadSystemMeta()}
                />
              </div>
            </div>
          )}

          {activeTab === 'news_llm' && (
            <div className="flex flex-col gap-3">
              <NewsLlmConfigForm
                mode="page"
                newsConfig={newsConfig}
                llmConfig={llmConfig}
                onDirtyChange={setNewsLlmDirty}
                onConfigUpdated={(nextN, nextL) => {
                  setNewsConfig(nextN);
                  setLlmConfig(nextL);
                  onNewsLlmConfigUpdated?.(nextN, nextL);
                }}
              />
            </div>
          )}

          {activeTab === 'storage_risk' && (
            <div className="flex flex-col gap-3.5">
              <div className="moss-card p-4 gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
                  <div className="flex items-center gap-2">
                    <HardDrive size={15} style={{ color: 'var(--accent)' }} />
                    <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                      {t('settings.sr.storageTitle')}
                    </span>
                    <span className="chip chip--ok uppercase num">
                      {(storageStats?.effective_io_profile ?? systemInfo?.effective_io_profile ?? 'hdd').toUpperCase()}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn btn--primary h-8 px-3 text-[length:var(--text-xs)]"
                    data-testid="settings-compact-storage-btn"
                    disabled={storageBusy}
                    onClick={() => void handleCompactStorage()}
                  >
                    {storageBusy ? <RefreshCw size={12} className="spin" /> : <Database size={12} />}
                    <span>{t('settings.sr.compactBtn')}</span>
                  </button>
                </div>

                <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.hotTier')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats ? `${storageStats.hot_files} · ${storageStats.hot_size_mb.toFixed(2)} MB` : '—'}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.coldTier')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats ? `${storageStats.cold_files} · ${storageStats.cold_size_mb.toFixed(2)} MB` : '—'}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.legacyTier')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats ? `${storageStats.legacy_files} · ${storageStats.legacy_size_mb.toFixed(2)} MB` : '—'}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.quotaTier')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats
                        ? `${storageStats.total_size_gb.toFixed(2)} / ${storageStats.disk_quota_gb.toFixed(1)} GB (${quotaPct.toFixed(1)}%)`
                        : '—'}
                    </div>
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4" data-testid="settings-storage-full-breakdown">
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.dailyTotal')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats
                        ? `${(storageStats.daily_size_mb ?? (storageStats.hot_size_mb + storageStats.cold_size_mb + storageStats.legacy_size_mb)).toFixed(2)} MB`
                        : '—'}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.intradayTotal')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats
                        ? `${storageStats.intraday_files ?? intradayInfo?.file_count ?? 0} · ${(storageStats.intraday_size_mb ?? intradayInfo?.size_mb ?? 0).toFixed(2)} MB`
                        : '—'}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.rawTotal')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats
                        ? `${storageStats.raw_files ?? 0} · ${(storageStats.raw_size_mb ?? 0).toFixed(2)} MB`
                        : '—'}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('settings.sr.modelsTotal')}</span>
                    <div className="num mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {storageStats
                        ? `${storageStats.models_files ?? 0} · ${(storageStats.models_size_mb ?? 0).toFixed(2)} MB`
                        : '—'}
                    </div>
                  </div>
                </div>

                <div className="moss-bar-track">
                  <div
                    className="moss-bar-fill moss-bar-fill--lime"
                    style={{ width: `${quotaPct}%` }}
                  />
                </div>
                {compactResult && (
                  <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)] num">
                    {t('settings.sr.compactMeta', {
                      before: compactResult.before_files,
                      after: compactResult.after_files,
                      buckets: compactResult.cold_buckets_written,
                    })}
                  </div>
                )}
              </div>

              <div className="moss-card p-4 gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-col gap-0.5">
                    <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {t('settings.sr.intradayTitle')}
                    </span>
                    <span className="num text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                      {intradayInfo
                        ? t('settings.sr.intradayDetail', {
                            symbols: intradayInfo.symbol_count,
                            files: intradayInfo.file_count,
                            mb: intradayInfo.size_mb.toFixed(2),
                            d1m: intradayInfo.retention_1m_days,
                            dOther: intradayInfo.retention_days,
                          })
                        : t('dock.gov.intradayEmpty')}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
                    data-testid="settings-prune-intraday-btn"
                    disabled={pruningBusy}
                    onClick={() => void handlePruneIntraday()}
                  >
                    {pruningBusy ? <RefreshCw size={12} className="spin" /> : <Trash2 size={12} />}
                    <span>{t('dock.gov.intradayPruneBtn')}</span>
                  </button>
                </div>
              </div>

              <div className="moss-card p-4 gap-3">
                <div className="flex items-center gap-2 border-b border-[var(--line)] pb-2.5">
                  <ShieldAlert size={15} style={{ color: 'var(--accent)' }} />
                  <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                    {t('settings.sr.riskTitle')}
                  </span>
                </div>
                {riskLoadError && (
                  <div className="note note--warn flex items-center justify-between gap-2" role="alert">
                    <span>{riskLoadError}</span>
                    <button
                      type="button"
                      className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                      onClick={() => void loadStorageAndRisk()}
                    >
                      {t('onboard.retryConnBtn')}
                    </button>
                  </div>
                )}
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                  <label className="field">
                    <span className="eyebrow">{t('settings.sr.singleWeightLabel')}</span>
                    <input
                      type="number"
                      min={5}
                      max={100}
                      step="0.5"
                      className="input num"
                      data-testid="settings-risk-single-input"
                      value={singleLimitInput}
                      onChange={(e) => setSingleLimitInput(e.target.value)}
                    />
                  </label>
                  <label className="field">
                    <span className="eyebrow">{t('settings.sr.sectorWeightLabel')}</span>
                    <input
                      type="number"
                      min={5}
                      max={100}
                      step="0.5"
                      className="input num"
                      data-testid="settings-risk-sector-input"
                      value={sectorLimitInput}
                      onChange={(e) => setSectorLimitInput(e.target.value)}
                    />
                  </label>
                </div>
                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <span className="text-[length:var(--text-xs)] text-[var(--ink-faint)] num">
                    {riskConfig?.updated_at
                      ? t('settings.sr.riskUpdatedAt', { time: riskConfig.updated_at.slice(0, 19) })
                      : t('settings.sr.riskRangeHint')}
                  </span>
                  <div className="flex items-center gap-2">
                    {riskDirty && (
                      <button
                        type="button"
                        className="btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]"
                        disabled={riskSaving}
                        onClick={() => {
                          if (riskConfig) {
                            setSingleLimitInput(riskConfig.max_single_weight_pct);
                            setSectorLimitInput(riskConfig.max_sector_weight_pct);
                          }
                        }}
                      >
                        <RotateCcw size={12} />
                        <span>{t('settings.dirtyResetBtn')}</span>
                      </button>
                    )}
                    <button
                      type="button"
                      className="btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]"
                      data-testid="settings-reset-risk-btn"
                      disabled={riskSaving}
                      onClick={() => void handleSaveRiskConfig('30.00', '50.00')}
                    >
                      <RotateCcw size={12} />
                      <span>{t('settings.sr.riskResetBtn')}</span>
                    </button>
                    <button
                      type="button"
                      className={`btn h-8 px-3 text-[length:var(--text-xs)] ${riskDirty ? 'btn--primary' : 'btn--ghost'}`}
                      data-testid="settings-save-risk-btn"
                      disabled={riskSaving}
                      onClick={() => void handleSaveRiskConfig(singleLimitInput, sectorLimitInput)}
                    >
                      {riskSaving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
                      <span>{t('settings.sr.riskSaveBtn')}</span>
                    </button>
                  </div>
                </div>
              </div>
            </div>
          )}

          {activeTab === 'schedules' && <SettingsScheduleTab />}

          {activeTab === 'quality' && <SettingsQualityTab />}

          {activeTab === 'security' && (
            <>
              <SecurityAuditSettingsPanel />
              <AlertWebhookSettings />
            </>
          )}

          {activeTab === 'system' && (
            <div className="flex flex-col gap-3.5">
              <div className="moss-card p-4 gap-3">
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
                  <div className="flex items-center gap-2">
                    <span
                      className={
                        'led ' +
                        (health === 'live'
                          ? 'led--live'
                          : health === 'checking'
                            ? 'led--warn'
                            : 'led--off')
                      }
                    />
                    <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                      {t('settings.sys.statusTitle')}
                    </span>
                    <span className="chip chip--ok num">
                      v{systemInfo?.version ?? __APP_VERSION__}
                    </span>
                  </div>
                  <button
                    type="button"
                    className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
                    data-testid="settings-probe-health-btn"
                    disabled={probingHealth}
                    onClick={() => void handleProbeHealth()}
                  >
                    <RefreshCw size={12} className={probingHealth ? 'spin' : undefined} />
                    <span>{t('sys.probeBtn')}</span>
                  </button>
                </div>

                <div className="grid grid-cols-1 gap-2.5 md:grid-cols-3">
                  <div className="provider-card">
                    <span className="eyebrow">{t('sys.coverageTitle')}</span>
                    <div className="num mt-1 text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                      {overview
                        ? t('sys.coverageValue', {
                            securities: overview.cached_securities_count.toLocaleString(),
                            covered: overview.covered_symbols_count.toLocaleString(),
                          })
                        : '—'}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('sys.latestDateTitle')}</span>
                    <div className="num mt-1 text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                      {overview?.latest_bar_date ? overview.latest_bar_date.slice(0, 10) : t('sys.noDataText')}
                    </div>
                  </div>
                  <div className="provider-card">
                    <span className="eyebrow">{t('sys.watchlistTitle')}</span>
                    <div className="num mt-1 text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                      {overview ? t('sys.watchlistValue', { count: overview.watchlist_count }) : '—'}
                    </div>
                  </div>
                </div>

                {providerEntries.length > 0 && (
                  <div className="flex flex-wrap gap-1.5 pt-1">
                    {providerEntries.map(([name, info]) => {
                      const enabled = Boolean(info?.enabled);
                      const configured = Boolean(info?.configured);
                      return (
                        <span
                          key={name}
                          className={'chip ' + (enabled && configured ? 'chip--ok' : 'chip--quiet')}
                        >
                          {name.toUpperCase()} ·{' '}
                          {enabled && configured
                            ? t('sys.configuredBadge')
                            : enabled
                              ? t('sys.unconfiguredBadge')
                              : t('sys.disabledBadge')}
                        </span>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="moss-card p-4 gap-3">
                <div className="flex items-center gap-2 border-b border-[var(--line)] pb-2.5">
                  <Cpu size={15} style={{ color: 'var(--accent)' }} />
                  <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                    {t('settings.sys.maintenanceTitle')}
                  </span>
                </div>

                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
                  <button
                    type="button"
                    className="btn btn--ghost h-10 justify-start px-3.5 text-[length:var(--text-xs)]"
                    data-testid="settings-reset-indices-btn"
                    disabled={resettingIndices}
                    onClick={() => void handleResetIndices()}
                  >
                    <RotateCcw size={13} />
                    <span>{t('settings.sys.resetIndicesBtn')}</span>
                  </button>

                  <button
                    type="button"
                    className="btn btn--ghost h-10 justify-start px-3.5 text-[length:var(--text-xs)]"
                    data-testid="settings-clear-cache-btn"
                    disabled={clearingCache}
                    onClick={() => void handleClearCache()}
                  >
                    {clearingCache ? <RefreshCw size={13} className="spin" /> : <Trash2 size={13} />}
                    <span>{t('settings.sys.clearCacheBtn')}</span>
                  </button>

                  <button
                    type="button"
                    className="btn btn--ghost h-10 justify-start px-3.5 text-[length:var(--text-xs)]"
                    data-testid="settings-export-diag-btn"
                    disabled={exportingDiag}
                    onClick={() => void handleExportDiagnostics()}
                  >
                    {exportingDiag ? <RefreshCw size={13} className="spin" /> : <Download size={13} />}
                    <span>{t('settings.sys.exportDiagBtn')}</span>
                  </button>

                  <button
                    type="button"
                    className="btn btn--ghost h-10 justify-start px-3.5 text-[length:var(--text-xs)]"
                    data-testid="settings-open-logs-dir-btn"
                    disabled={!isDesktop}
                    title={isDesktop ? t('logs.openDirBtn') : t('settings.sys.openLogsWebHint')}
                    onClick={() => void handleOpenLogsDir()}
                  >
                    <FolderOpen size={13} />
                    <span>{t('settings.sys.openLogsDirBtn')}</span>
                  </button>
                </div>

                {cacheResult && (
                  <div
                    className="num text-[length:var(--text-xs)] text-[var(--ink-soft)]"
                    data-testid="settings-cache-clear-summary"
                  >
                    {t('settings.sys.cacheClearedAt', { time: cacheResult.cleared_at })}
                  </div>
                )}
              </div>

              <DesktopShellSettingsCard
                isDesktop={isDesktop}
                closeToTray={closeToTray}
                resizable={resizable}
                sizePreset={sizePreset}
                onUpdatePrefs={(p) => (onUpdateDesktopPrefs ? onUpdateDesktopPrefs(p) : Promise.resolve())}
                onApplyPreset={(p) => (onApplyWindowPreset ? onApplyWindowPreset(p) : Promise.resolve())}
                onOpenDataDir={handleOpenDataDir}
              />

              <DiagnosticsMetricsCard />
            </div>
          )}
        </div>
      </div>
    </section>
  );
};
