import React, { Suspense, useCallback, useEffect, useRef, useState } from 'react';
import { TopBar } from './components/TopBar';
import { shouldToggleDockOnKeydown } from './components/DockToggleBar';
import type { DockTabId } from './components/InsightDock';
import { LeftIconRail, type RailPageId } from './components/MossbeamLayout'; import { WindowResizeHandles } from './components/WindowResizeHandles';
import { LogsPage } from './components/LogsPage';
import { SmartProgressBar } from './components/SmartProgressBar';
import { AppErrorBanner } from './components/AppErrorBanner';
import { AppOverlays } from './components/AppOverlays';
import { MarketMainView } from './components/MarketMainView';
import type { AcquisitionTaskEventSnapshot, HealthState, SettingsTabId } from './types';
import {
  fetchAuthStatus, fetchHealth, fetchQuickCheck, fetchSystemLogs,
  listAcquisitionTasks, MIE_AUTH_REQUIRED_EVENT, subscribeAcquisitionTaskEvents,
} from './api';
import {
  useDelayedLoading, useDesktopWindow, useMarketWorkspace,
  usePredictionWorkbench, useTheme, useTopbarIndices, useUiPreferences, useWatchlist,
  type UseDesktopWindowResult,
} from './hooks';
import { useUnifiedJobs, type CloseReadinessState } from './hooks/useUnifiedJobs';
import { useI18n } from './i18n/I18nContext';
import { parseApiError, type FriendlyError } from './lib/errorMessages';

// Route-level code splitting (v0.10.4 A-6)
const PortfolioPage = React.lazy(() => import('./components/PortfolioPage').then((m) => ({ default: m.PortfolioPage })));
const NewsPage = React.lazy(() => import('./components/NewsPage').then((m) => ({ default: m.NewsPage })));
const SettingsPage = React.lazy(() => import('./components/SettingsPage').then((m) => ({ default: m.SettingsPage })));

const AppWorkspace: React.FC<{ desktop: UseDesktopWindowResult }> = ({ desktop }) => {
  const { locale, t } = useI18n();
  const { theme, toggleTheme } = useTheme();
  const {
    colorScheme, setColorScheme, fontScale, setFontScale,
    dockCollapsed, setDockCollapsed, toggleDockCollapsed, chartFocusMode, setChartFocusMode, toggleChartFocusMode, resetLayoutPreferences,
  } = useUiPreferences();

  const [health, setHealth] = useState<HealthState>('checking');
  const [updateOpen, setUpdateOpen] = useState(false);
  const [updatePrefill, setUpdatePrefill] = useState<string[] | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [trainingModalOpen, setTrainingModalOpen] = useState(false);
  const [activePage, setActivePage] = useState<RailPageId>('market');
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [settingsTab, setSettingsTab] = useState<SettingsTabId>('appearance');
  const [focusedNewsId, setFocusedNewsId] = useState<string | null>(null);
  const [dockTab, setDockTab] = useState<DockTabId>('breadth');
  const [unreadLogErrors, setUnreadLogErrors] = useState(0);
  const lastSeenErrorCountRef = useRef<number | null>(null);
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [activeTaskSnap, setActiveTaskSnap] = useState<AcquisitionTaskEventSnapshot | null>(null);
  const [runningTasks, setRunningTasks] = useState<AcquisitionTaskEventSnapshot[]>([]);
  const [bannerError, setBannerError] = useState<FriendlyError | null>(null);
  const [bannerHintOpen, setBannerHintOpen] = useState(false);
  const [copiedRequestId, setCopiedRequestId] = useState(false);
  const [retryCountdown, setRetryCountdown] = useState(0);
  const [quickCheckBusy, setQuickCheckBusy] = useState(false);
  const [quickCheckNotice, setQuickCheckNotice] = useState<string | null>(null);
  const [authModalOpen, setAuthModalOpen] = useState(false);
  const [closeConfirmOpen, setCloseConfirmOpen] = useState(false);
  const [closeStatus, setCloseStatus] = useState<CloseReadinessState>('idle');
  const [isCheckingClose, setIsCheckingClose] = useState(false);

  const handleSystemStatus = useCallback((payload: { status: string; version: string; error_count: number; unread_error_count?: number; ts: string }) => {
    setHealth(payload.status === 'live' ? 'live' : 'offline');
    if (activePage === 'logs') { lastSeenErrorCountRef.current = payload.error_count; setUnreadLogErrors(0); }
    else if (lastSeenErrorCountRef.current === null) lastSeenErrorCountRef.current = payload.error_count;
    else if (payload.error_count > lastSeenErrorCountRef.current) setUnreadLogErrors(payload.error_count - lastSeenErrorCountRef.current);
    else if (typeof payload.unread_error_count === 'number' && payload.unread_error_count > 0 && lastSeenErrorCountRef.current === 0) setUnreadLogErrors(payload.unread_error_count);
  }, [activePage]);
  const navigateToPage = useCallback((next: RailPageId): boolean => {
    if (next !== activePage && activePage === 'settings' && settingsDirty) {
      if (typeof window !== 'undefined' && !window.confirm(t('settings.leaveDirtyConfirm'))) return false;
      setSettingsDirty(false);
    }
    setActivePage(next);
    return true;
  }, [activePage, settingsDirty, t]);

  const market = useMarketWorkspace({
    locale, onError: setBannerError, streamActive: activePage === 'market', onSystemStatus: handleSystemStatus,
  });
  const topbarIndices = useTopbarIndices({ securities: market.securities, onError: setBannerError });
  const wl = useWatchlist({ locale, onError: setBannerError });
  const pred = usePredictionWorkbench({
    selectedSymbol: market.selectedSymbol, timeframe: market.timeframe,
    barsForSymbol: market.barsForSymbol, locale, t,
  });
  const showGlobalTopProgress = useDelayedLoading(market.isLoading, 250, 280);

  const probeHealth = useCallback(async () => {
    setHealth((await fetchHealth()) ? 'live' : 'offline');
  }, []);

  useEffect(() => { void probeHealth(); }, [probeHealth]);

  useEffect(() => {
    const onAuthRequired = () => setAuthModalOpen(true);
    window.addEventListener(MIE_AUTH_REQUIRED_EVENT, onAuthRequired);
    fetchAuthStatus().then((st) => { if (st && st.auth_required && !st.authenticated && !desktop.isDesktop) setAuthModalOpen(true); }).catch(() => { /* ignore */ });
    return () => window.removeEventListener(MIE_AUTH_REQUIRED_EVENT, onAuthRequired);
  }, [desktop.isDesktop]);

  useEffect(() => {
    setBannerHintOpen(false); setCopiedRequestId(false);
    setRetryCountdown(
      bannerError?.actionKind === 'wait_retry' && (bannerError.retryAfterSeconds ?? 0) > 0
        ? Math.ceil(bannerError.retryAfterSeconds!) : 0,
    );
  }, [bannerError]);

  useEffect(() => {
    if (retryCountdown <= 0) return;
    const timer = window.setTimeout(() => setRetryCountdown((s) => Math.max(0, s - 1)), 1000);
    return () => window.clearTimeout(timer);
  }, [retryCountdown]);

  const discoverRunningTasks = useCallback(async () => {
    try {
      const res = await listAcquisitionTasks(10, 'RUNNING');
      const items: AcquisitionTaskEventSnapshot[] = (res.tasks ?? []).map((tk) => ({
        task_id: tk.task_id, status: tk.status,
        total_symbols: tk.total_symbols, completed_symbols: tk.completed_symbols,
        skipped_symbols: tk.skipped_symbols, failed_symbols: tk.failed_symbols,
        progress_percent: tk.progress_percent ?? (tk.total_symbols > 0
          ? ((tk.completed_symbols + tk.failed_symbols) / tk.total_symbols) * 100 : 0),
        elapsed_seconds: tk.elapsed_seconds ?? 0, eta_seconds: tk.eta_seconds ?? null,
        current_symbol: tk.current_symbol ?? null,
      }));
      setRunningTasks(items);
      if (items[0]) setActiveTaskId((prev) => prev ?? items[0].task_id);
    } catch { /* ignore background task discovery failure */ }
  }, []);

  useEffect(() => { void discoverRunningTasks(); }, [discoverRunningTasks, activeTaskSnap?.status]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => { if (shouldToggleDockOnKeydown(event, activePage)) { event.preventDefault(); toggleDockCollapsed(); } };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [activePage, toggleDockCollapsed]);

  const refreshAll = useCallback(() => {
    pred.invalidateAndReloadPrediction();
    market.refreshMarketSnapshot({ securitiesLimit: 20, includeBreadthAndSectors: activePage === 'market' && !dockCollapsed && dockTab === 'breadth' });
    void topbarIndices.loadIndices(); void probeHealth();
  }, [pred, market, topbarIndices, probeHealth, activePage, dockCollapsed, dockTab]);

  const onTaskCompleted = useCallback(() => {
    pred.invalidateAndReloadPrediction();
    market.refreshMarketSnapshot({ securitiesLimit: 20, includeBreadthAndSectors: activePage === 'market' && !dockCollapsed && dockTab === 'breadth' });
    void topbarIndices.loadIndices(); void wl.loadWatchlist(true);
  }, [pred, market, topbarIndices, wl, activePage, dockCollapsed, dockTab]);

  useEffect(() => {
    if (activePage !== 'market' || dockCollapsed || dockTab !== 'breadth') return;
    void market.loadDockData('breadth');
  }, [activePage, dockCollapsed, dockTab, market.loadDockData]);

  const onTaskCompletedRef = useRef(onTaskCompleted);
  onTaskCompletedRef.current = onTaskCompleted;

  useEffect(() => {
    if (!activeTaskId) { setActiveTaskSnap(null); return; }
    let finishedNotified = false;
    return subscribeAcquisitionTaskEvents(activeTaskId, (snap) => {
      setActiveTaskSnap(snap);
      if (!finishedNotified && (snap.status === 'SUCCESS' || (snap.status === 'PARTIAL_SUCCESS' && snap.completed_symbols > 0))) {
        finishedNotified = true;
        onTaskCompletedRef.current();
      }
    });
  }, [activeTaskId]);
  const realRunningCount = runningTasks.filter((tk) => tk.status === 'PENDING' || tk.status === 'RUNNING').length;
  const {
    unifiedJobsSnap, unifiedExtraActive, jobsStreamState, lastJobsConfirmedAt,
    activeTaskCount, activeCountAuthoritative, confirmActiveBeforeClose,
  } = useUnifiedJobs({
    activeTaskSnap, realRunningCount,
    onServerRestart: () => { lastSeenErrorCountRef.current = null; setUnreadLogErrors(0); },
  });

  useEffect(() => { if (activePage === 'logs') setUnreadLogErrors(0); }, [activePage]);

  const openUpdateForSymbols = useCallback((symbols?: string[]) => {
    setUpdatePrefill(symbols && symbols.length > 0 ? symbols : null); setUpdateOpen(true);
  }, []);

  const openSettings = useCallback((tab: SettingsTabId = 'appearance') => {
    if (activePage === 'settings' && settingsDirty && tab !== settingsTab) {
      if (typeof window !== 'undefined' && !window.confirm(t('settings.leaveDirtyConfirm'))) return;
      setSettingsDirty(false);
    }
    if (activePage !== 'settings' && !navigateToPage('settings')) return;
    setSettingsTab(tab); setUpdateOpen(false); setDrawerOpen(false); setTrainingModalOpen(false);
  }, [activePage, settingsDirty, settingsTab, t, navigateToPage]);
  const handleFriendlyAction = useCallback((friendly: FriendlyError) => {
    if (friendly.actionKind === 'open_provider_settings') { openSettings('providers'); return; }
    if (friendly.actionKind === 'open_update') { openUpdateForSymbols([market.selectedSymbol]); return; }
    if (friendly.actionKind === 'retry') { setBannerError(null); refreshAll(); return; }
    setBannerError(null);
  }, [openSettings, openUpdateForSymbols, refreshAll, market.selectedSymbol]);
  const handleOpenLogsPage = useCallback(() => {
    if (!navigateToPage('logs')) return;
    setUnreadLogErrors(0);
    void fetchSystemLogs({ level: 'ERROR', limit: 1, suppressAuthEvent: true })
      .then((res) => { lastSeenErrorCountRef.current = res.error_count; }).catch(() => { /* ignore */ });
  }, [navigateToPage]);
  const handleQuickCheck = useCallback(async () => {
    if (quickCheckBusy) return;
    setQuickCheckBusy(true); setQuickCheckNotice(null);
    try {
      const res = await fetchQuickCheck();
      if (res.status === 'ok') setQuickCheckNotice(t('app.quickCheckOk', { covered: res.coverage.covered_symbols, proxy: res.proxy.status }));
      else {
        const parts: string[] = [];
        if (res.providers.open_breakers.length > 0) parts.push(`breaker: ${res.providers.open_breakers.join(',')}`);
        if (res.providers.eastmoney_cooldown_active) parts.push(`eastmoney cooldown ${res.providers.eastmoney_cooldown_seconds}s`);
        if (res.proxy.status !== 'direct' && res.proxy.status !== 'reachable') parts.push(`proxy: ${res.proxy.status}`);
        setQuickCheckNotice(t('app.quickCheckDegraded', { detail: parts.join(' · ') || res.status }));
      }
    } catch (err) { setQuickCheckNotice(t('app.quickCheckFail', { message: parseApiError(err, locale).message })); }
    finally { setQuickCheckBusy(false); }
  }, [quickCheckBusy, locale, t]);
  const handleCopyRequestId = useCallback((reqId: string) => {
    if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
      void navigator.clipboard.writeText(reqId).then(() => { setCopiedRequestId(true); window.setTimeout(() => setCopiedRequestId(false), 1800); });
    }
  }, []);
  const handleCloseClick = useCallback(() => {
    if (settingsDirty || activeTaskCount > 0) { setCloseStatus(activeTaskCount > 0 ? 'busy' : 'idle'); setCloseConfirmOpen(true); return; }
    setIsCheckingClose(true);
    void confirmActiveBeforeClose().then((status) => {
      setIsCheckingClose(false); setCloseStatus(status);
      if (status === 'idle' && !settingsDirty) desktop.handleCloseWindow(false); else setCloseConfirmOpen(true);
    });
  }, [settingsDirty, activeTaskCount, confirmActiveBeforeClose, desktop]);
  useEffect(() => {
    if (typeof window === 'undefined') return;
    const win = window as unknown as { __MIE_NATIVE_CLOSE_HANDLER__?: () => void };
    win.__MIE_NATIVE_CLOSE_HANDLER__ = handleCloseClick;
    return () => { if (win.__MIE_NATIVE_CLOSE_HANDLER__ === handleCloseClick) delete win.__MIE_NATIVE_CLOSE_HANDLER__; };
  }, [handleCloseClick]);
  const lazyFallback = <div className="flex flex-1 items-center justify-center text-[var(--ink-muted)] text-[length:var(--text-sm)]">{t('app.loadingBars')}</div>;

  return (
    <div className={desktop.isMinimizing ? 'moss-shell moss-shell--minimizing' : 'moss-shell'}>
      <WindowResizeHandles enabled={desktop.isDesktop && desktop.resizable && !desktop.isWindowMaximized} onStartResize={desktop.handleStartWindowResize} />
      <LeftIconRail activePage={activePage} onSelectPage={navigateToPage} onOpenLogs={handleOpenLogsPage} unreadLogErrors={unreadLogErrors} />

      <div className="moss-main">
        <TopBar
          indices={topbarIndices.localizedIndices} indexCandidates={topbarIndices.candidates}
          isMutatingIndices={topbarIndices.isMutatingIndices}
          onAddIndex={topbarIndices.addIndex} onRemoveIndex={topbarIndices.removeIndex}
          onResetDefaultIndices={topbarIndices.resetDefaultIndices}
          securities={market.securities} catalogTotal={market.catalogTotal}
          selectedSymbol={market.selectedSymbol} onSelectSymbol={(sym) => { if (!navigateToPage('market')) return false; market.setSelectedSymbol(sym); return true; }}
          colorScheme={colorScheme} onColorSchemeChange={setColorScheme}
          isRefreshing={market.isLoading} onRefresh={refreshAll} activeTask={activeTaskSnap}
          activeTasks={runningTasks} unifiedExtraActive={unifiedExtraActive} totalActiveCount={activeTaskCount} activeCountAuthoritative={activeCountAuthoritative} onSelectTaskId={setActiveTaskId}
          onSelectPage={navigateToPage} onToggleTheme={toggleTheme}
          onRunArena={() => setTrainingModalOpen(true)} onQuickCheck={() => void handleQuickCheck()}
          onOpenMonitor={() => setDrawerOpen(true)} onOpenUpdate={() => openUpdateForSymbols()}
          watchlistSymbols={wl.watchlistSymbols} watchlistItems={wl.watchlist} watchlistBusy={wl.watchlistBusy}
          onOpenWatchlistPopover={() => void wl.loadWatchlist(true)}
          onSelectWatchlistSymbol={(sym) => { if (!navigateToPage('market')) return false; market.setSelectedSymbol(sym); return true; }}
          onRemoveWatchlistItem={(sym) => void wl.handleRemoveWatchlist(sym)}
          onUpdateWatchlistBatch={() => openUpdateForSymbols(wl.watchlistSymbols)}
          onReorderWatchlist={(items) => void wl.handleReorderWatchlist(items)}
          onUpdateWatchlistMeta={(sym, patch) => void wl.handleUpdateWatchlistMeta(sym, patch)}
          onSecurityRegistered={market.registerSecurity}
          isDesktop={desktop.isDesktop} isWindowBlurred={desktop.isWindowBlurred}
          isWindowMaximized={desktop.isWindowMaximized} onCloseWindow={handleCloseClick}
          onMinimizeWindow={desktop.handleMinimizeWindow} onToggleMaximize={desktop.handleToggleMaximize}
          onStartWindowDrag={desktop.handleStartWindowDrag}
        />
        <div className="smart-progress-anchor">
          <SmartProgressBar active={showGlobalTopProgress} variant="top" label={t('app.loadingBars')} testId="global-top-progress" />
        </div>
        <AppErrorBanner
          bannerError={bannerError} bannerHintOpen={bannerHintOpen}
          onToggleHint={() => setBannerHintOpen((v) => !v)} copiedRequestId={copiedRequestId}
          onCopyRequestId={handleCopyRequestId} quickCheckBusy={quickCheckBusy}
          quickCheckNotice={quickCheckNotice} onQuickCheck={() => void handleQuickCheck()}
          retryCountdown={retryCountdown} onFriendlyAction={handleFriendlyAction}
          onDismiss={() => { setBannerError(null); setQuickCheckNotice(null); }}
        />

        {activePage === 'logs' && (
          <div key="page-logs" className="page-enter flex flex-1 min-h-0 flex-col">
            <LogsPage onBackToMarket={() => navigateToPage('market')} />
          </div>
        )}
        {activePage === 'settings' && (
          <div key="page-settings" className="page-enter flex flex-1 min-h-0 flex-col">
            <Suspense fallback={lazyFallback}>
              <SettingsPage
                activeTab={settingsTab} onTabChange={setSettingsTab} onBackToMarket={() => navigateToPage('market')}
                theme={theme} onToggleTheme={toggleTheme} colorScheme={colorScheme} onColorSchemeChange={setColorScheme}
                fontScale={fontScale} onFontScaleChange={setFontScale} dockCollapsed={dockCollapsed}
                onDockCollapsedChange={setDockCollapsed} chartFocusMode={chartFocusMode} onChartFocusModeChange={setChartFocusMode} onResetLayout={resetLayoutPreferences} health={health} onHealthUpdate={setHealth}
                isDesktop={desktop.isDesktop} onResetDefaultIndices={topbarIndices.resetDefaultIndices}
                closeToTray={desktop.closeToTray} resizable={desktop.resizable} sizePreset={desktop.sizePreset}
                onUpdateDesktopPrefs={desktop.updateDesktopPreferences} onApplyWindowPreset={desktop.applyWindowPreset}
                onOpenDataDir={desktop.openDataDir} onUnsavedChangesChange={setSettingsDirty}
              />
            </Suspense>
          </div>
        )}
        {activePage === 'portfolio' && (
          <div key="page-portfolio" className="page-enter flex flex-1 min-h-0 flex-col">
            <Suspense fallback={lazyFallback}>
              <PortfolioPage
                colorScheme={colorScheme} securities={market.securities}
                onSelectMarketSymbol={(sym) => { if (navigateToPage('market')) market.setSelectedSymbol(sym); }}
                onOpenSettings={openSettings}
              />
            </Suspense>
          </div>
        )}
        {activePage === 'news' && (
          <div key="page-news" className="page-enter flex flex-1 min-h-0 flex-col">
            <Suspense fallback={lazyFallback}>
              <NewsPage
                onBackToMarket={() => navigateToPage('market')}
                onSelectMarketSymbol={(sym) => { if (navigateToPage('market')) market.setSelectedSymbol(sym); }}
                onOpenSettings={openSettings} watchlistSymbols={wl.watchlistSymbols}
                selectedMarketSymbol={market.selectedSymbol} focusedNewsId={focusedNewsId}
                onConsumeFocusedNewsId={() => setFocusedNewsId(null)}
              />
            </Suspense>
          </div>
        )}
        <MarketMainView
          visible={activePage === 'market'} market={market} pred={pred}
          colorScheme={colorScheme} theme={theme}
          isWatchlisted={wl.isWatchlisted(market.selectedSymbol)} watchlistBusy={wl.watchlistBusy}
          onToggleWatchlist={(sym) => void wl.handleToggleWatchlist(sym)}
          onColorSchemeChange={setColorScheme} onOpenSettings={openSettings}
          onOpenUpdateForSymbols={openUpdateForSymbols} onRefreshAll={refreshAll}
          onQuickCheck={() => void handleQuickCheck()}
          onOpenNewsEvent={(newsId) => { if (navigateToPage('news')) setFocusedNewsId(newsId); }}
          onFriendlyAction={handleFriendlyAction} onOpenTrainingModal={() => setTrainingModalOpen(true)}
          dockCollapsed={dockCollapsed} dockTab={dockTab} onDockTabChange={setDockTab}
          onToggleDock={toggleDockCollapsed} chartFocusMode={chartFocusMode} onToggleFocusMode={toggleChartFocusMode}
        />
      </div>

      <AppOverlays
        updateOpen={updateOpen} onCloseUpdate={() => { setUpdateOpen(false); setUpdatePrefill(null); }}
        selectedSymbol={market.selectedSymbol} updatePrefill={updatePrefill}
        securities={market.securities} watchlist={wl.watchlist}
        onTaskCreated={(taskId) => { setActiveTaskId(taskId); setDrawerOpen(true); }}
        onOpenProviders={() => openSettings('providers')}
        onOpenMonitor={() => setDrawerOpen(true)} activeTaskCount={activeTaskCount}
        drawerOpen={drawerOpen} onCloseDrawer={() => setDrawerOpen(false)}
        activeTaskId={activeTaskId} activeTaskSnap={activeTaskSnap} unifiedJobsSnap={unifiedJobsSnap}
        jobsStreamState={jobsStreamState} lastJobsConfirmedAt={lastJobsConfirmedAt}
        onSelectTaskId={setActiveTaskId} onTaskCompleted={onTaskCompleted}
        trainingModalOpen={trainingModalOpen} onCloseTraining={() => setTrainingModalOpen(false)}
        totalBars={market.bars.length} onModelsUpdated={pred.invalidateAndReloadPrediction}
        onArenaCompleted={pred.refreshArenaLeaderboard}
        authModalOpen={authModalOpen} onCloseAuth={() => setAuthModalOpen(false)}
        onAuthenticated={() => { setAuthModalOpen(false); refreshAll(); void wl.loadWatchlist(true); }}
        closeConfirmOpen={closeConfirmOpen} closeStatus={closeStatus} isCheckingClose={isCheckingClose} hasUnsavedChanges={settingsDirty} trayAvailable={desktop.trayAvailable}
        onCancelClose={() => setCloseConfirmOpen(false)} onRetryCloseCheck={handleCloseClick} onForceExit={() => { setCloseConfirmOpen(false); desktop.handleCloseWindow(true); }}
        onMinimizeToTray={() => { setCloseConfirmOpen(false); desktop.handleMinimizeToTray(); }}
      />
    </div>
  );
};

export const App: React.FC = () => {
  const desktop = useDesktopWindow();
  return desktop.contextReady ? <AppWorkspace desktop={desktop} /> : null;
};

export default App;
