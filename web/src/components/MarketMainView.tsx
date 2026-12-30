import React, { useEffect, useRef, useState } from 'react';
import { ChartWorkspace, isIntradayTimeframe } from './ChartWorkspace';
import { DockToggleBar } from './DockToggleBar';
import { InsightDock, type DockTabId } from './InsightDock';
import { DEMO_STARTER_SYMBOLS } from './OnboardingEmptyState';
import { PredictionPanelCard } from './PredictionPanelCard';
import { exportArenaReport } from '../api';
import type { ColorScheme, SettingsTabId, ThemeMode } from '../types';
import type { UseMarketWorkspaceResult, UsePredictionWorkbenchResult } from '../hooks';
import { computeEffectiveMarketLayout, type MarketLayoutColumns } from '../hooks/useUiPreferences';
import { useI18n } from '../i18n/I18nContext';
import type { FriendlyError } from '../lib/errorMessages';

export interface MarketMainViewProps {
  visible: boolean;
  market: UseMarketWorkspaceResult;
  pred: UsePredictionWorkbenchResult;
  colorScheme: ColorScheme;
  theme: ThemeMode;
  isWatchlisted: boolean;
  watchlistBusy: boolean;
  onToggleWatchlist: (sym: string) => void;
  onColorSchemeChange: (cs: ColorScheme) => void;
  onOpenSettings: (tab?: SettingsTabId) => void;
  onOpenUpdateForSymbols: (symbols?: string[]) => void;
  onRefreshAll: () => void;
  onQuickCheck: () => void;
  onOpenNewsEvent: (newsId: string) => void;
  onFriendlyAction: (friendly: FriendlyError) => void;
  onOpenTrainingModal: () => void;
  dockCollapsed: boolean;
  dockTab: DockTabId;
  onDockTabChange: (tab: DockTabId) => void;
  onToggleDock: () => void;
  chartFocusMode?: boolean;
  onToggleFocusMode?: () => void;
}

export const MarketMainView: React.FC<MarketMainViewProps> = ({
  visible,
  market,
  pred,
  colorScheme,
  theme,
  isWatchlisted,
  watchlistBusy,
  onToggleWatchlist,
  onColorSchemeChange,
  onOpenSettings,
  onOpenUpdateForSymbols,
  onRefreshAll,
  onQuickCheck,
  onOpenNewsEvent,
  onFriendlyAction,
  onOpenTrainingModal,
  dockCollapsed,
  dockTab,
  onDockTabChange,
  onToggleDock,
  chartFocusMode = false,
  onToggleFocusMode,
}) => {
  const { t } = useI18n();
  const [viewport, setViewport] = useState<{ width: number; height: number }>(() =>
    typeof window !== 'undefined'
      ? { width: window.innerWidth, height: window.innerHeight }
      : { width: 1440, height: 900 },
  );
  const prevColsRef = useRef<MarketLayoutColumns | undefined>(undefined);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    const onResize = () => setViewport({ width: window.innerWidth, height: window.innerHeight });
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  const effLayout = computeEffectiveMarketLayout({
    viewportWidth: viewport.width,
    viewportHeight: viewport.height,
    userFocusMode: chartFocusMode,
    userDockCollapsed: dockCollapsed,
    prevColumns: prevColsRef.current,
  });
  prevColsRef.current = effLayout.columns;

  return (
  <main
    key="page-market"
    className="moss-canvas moss-canvas--market page-enter"
    style={visible ? undefined : { display: 'none' }}
    aria-hidden={!visible}
    data-layout-cols={effLayout.columns}
  >
    <div
      className="moss-bento-top"
      data-focus-mode={chartFocusMode ? 'true' : 'false'}
      data-layout-cols={effLayout.columns}
    >
      <ChartWorkspace
        bars={market.bars} timeframe={market.timeframe} adjType={market.adjType}
        colorScheme={colorScheme} theme={theme} symbol={market.selectedSymbol}
        qualityStatus={market.qualityStatus} isLoading={market.isLoading} viewKey={market.viewKey}
        visible={visible}
        hasLocalMarketData={market.hasLocalMarketData || market.bars.length > 0}
        isWatchlisted={isWatchlisted} watchlistBusy={watchlistBusy}
        onToggleWatchlist={onToggleWatchlist}
        prediction={pred.prediction} quote={market.quote} security={market.security}
        fxRates={market.fxRates} isCached={market.isCached} dataOrigin={market.dataOrigin}
        sourceInterface={market.sourceInterface} lastLoadedAt={market.lastLoadedAt}
        onTimeframeChange={market.setTimeframe} onAdjTypeChange={market.setAdjType}
        onColorSchemeChange={onColorSchemeChange} onOpenProviders={() => onOpenSettings('providers')}
        onQuickDemoPull={() => onOpenUpdateForSymbols(DEMO_STARTER_SYMBOLS)}
        onCustomPull={() => onOpenUpdateForSymbols([market.selectedSymbol])}
        onOpenUpdate={() => onOpenUpdateForSymbols()}
        onRetryConnection={onRefreshAll}
        onQuickCheck={onQuickCheck}
        exchangeTz={market.exchangeTz} intradayRetentionDays={market.intradayRetentionDays}
        isFetchingIntraday={market.isFetchingIntraday} onFetchIntraday={() => void market.handleFetchIntraday()}
        onOpenNewsEvent={onOpenNewsEvent}
      />
      <PredictionPanelCard
        activeSymbol={market.selectedSymbol} totalBars={market.bars.length} quote={market.quote}
        prediction={pred.prediction} walkForward={pred.walkForward} evaluationRun={pred.evaluationRun}
        evalHorizon={pred.evalHorizon} evalModel={pred.evalModel} isComparingModels={pred.isComparingModels}
        onEvalHorizonChange={pred.setEvalHorizon} onEvalModelChange={pred.setEvalModel}
        onRunCompare={() => void pred.runFairComparison()}
        predRunMode={pred.predRunMode} predDevicePref={pred.predDevicePref} predForceRetrain={pred.predForceRetrain}
        isRunningPrediction={pred.isRunningPrediction} predCooldownSeconds={pred.predCooldownSeconds}
        predRunTask={pred.predRunTask} predRunResult={pred.predRunResult} predRunError={pred.predRunError}
        onPredRunModeChange={pred.setPredRunMode} onPredDevicePrefChange={pred.setPredDevicePref}
        onPredForceRetrainChange={pred.setPredForceRetrain}
        onRunOneClickPrediction={() => void pred.handleRunOneClickPrediction()}
        onCancelOneClickPrediction={() => void pred.handleCancelOneClickPrediction()}
        onHandlePredictionErrorAction={(friendly) =>
          friendly.actionKind === 'retry'
            ? void pred.handleRunOneClickPrediction()
            : onFriendlyAction(friendly)
        }
        onOpenUpdate={() => onOpenUpdateForSymbols([market.selectedSymbol])}
        colorScheme={colorScheme} isIntradayMode={isIntradayTimeframe(market.timeframe)}
        onOpenTrainingModal={onOpenTrainingModal}
        arenaRun={pred.arenaRun} isRunningArena={pred.isRunningArena} selectedModelId={pred.selectedArenaModelId}
        onRunArena={() => void pred.handleRunArena()}
        onSelectArenaModel={(mid, fam) => void pred.handleSelectArenaModel(mid, fam)}
        onExportArena={(fmt) => void exportArenaReport(market.selectedSymbol, pred.evalHorizon, fmt)}
      />
    </div>

    <div
      id="moss-insight-drawer"
      className="moss-dock-drawer"
      data-testid="moss-dock-drawer"
      data-collapsed={effLayout.effectiveDockCollapsed ? 'true' : 'false'}
      data-auto-collapsed={effLayout.autoCollapsedDock ? 'true' : 'false'}
      aria-hidden={effLayout.effectiveDockCollapsed}
    >
      <div className="moss-bento-bottom">
        <div className="moss-card moss-dock-card">
          <InsightDock
            quote={market.quote} security={market.security} breadth={market.breadth}
            sectors={market.sectors} relative={market.relative} latestIndicator={market.latestIndicator}
            colorScheme={colorScheme} qualityStatus={market.qualityStatus} isCached={market.isCached}
            dataOrigin={market.dataOrigin} sourceInterface={market.sourceInterface}
            totalBars={market.bars.length} activeTab={dockTab} onTabChange={onDockTabChange}
            isLoadingDockData={market.isLoadingDockData}
            onRefreshDockData={() => void market.loadDockData('breadth', { force: true })}
            onOpenSettings={onOpenSettings}
          />
        </div>
      </div>
    </div>
    <div className="flex flex-none items-center justify-center gap-2">
      <DockToggleBar
        collapsed={effLayout.effectiveDockCollapsed}
        activeTab={dockTab}
        autoCollapsed={effLayout.autoCollapsedDock && !dockCollapsed}
        onToggle={() => {
          if (chartFocusMode && onToggleFocusMode) onToggleFocusMode();
          onToggleDock();
        }}
      />
      {onToggleFocusMode && (
        <button
          type="button"
          className="moss-dock-toggle-pill"
          data-testid="market-focus-mode-toggle"
          data-active={chartFocusMode ? 'true' : 'false'}
          aria-pressed={chartFocusMode}
          onClick={onToggleFocusMode}
        >
          {chartFocusMode ? t('chart.focusModeOff') : t('chart.focusModeOn')}
        </button>
      )}
    </div>
  </main>
  );
};
