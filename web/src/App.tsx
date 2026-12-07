import React, { useCallback, useEffect, useRef, useState } from 'react';
import { TopBar } from './components/TopBar';
import { ChartWorkspace, isIntradayTimeframe } from './components/ChartWorkspace';
import { InsightDock, type DockTabId } from './components/InsightDock';
import {
  LeftIconRail,
  WatchlistSignalCard,
  type RailPageId,
} from './components/MossbeamLayout';
import { PredictionPanelCard } from './components/PredictionPanelCard';
import { PortfolioPage } from './components/PortfolioPage';
import { NewsPage } from './components/NewsPage';
import { LogsPage } from './components/LogsPage';
import { DataUpdateDialog } from './components/DataUpdateDialog';
import { TaskDrawer } from './components/TaskDrawer';
import { ProviderSettingsDialog } from './components/ProviderSettingsDialog';
import { SystemStatusModal } from './components/SystemStatusModal';
import { ModelTrainingModal } from './components/ModelTrainingModal';
import { DEMO_STARTER_SYMBOLS } from './components/OnboardingEmptyState';
import { SmartProgressBar } from './components/SmartProgressBar';
import type {
  AcquisitionTaskEventSnapshot,
  AdjustType,
  BreadthReport,
  ArenaRunRecord,
  ColorScheme,
  EvaluationRunRecord,
  FxRatesResponse,
  HealthState,
  IndexQuote,
  IndicatorRow,
  ModelEvaluationSummary,
  PredictionDevicePreference,
  PredictionExecutionMode,
  PredictionResult,
  PredictionRunResultPayload,
  PredictionTaskInfo,
  QuoteResponse,
  RelativePerformance,
  SectorSummary,
  Security,
  Timeframe,
  WatchlistItem,
} from './types';
import {
  addWatchlistItem,
  cancelPredictionTask,
  compareModelsEvaluation,
  fetchBars,
  fetchForecast,
  fetchFxRates,
  fetchHealth,
  fetchIndicators,
  fetchIndicesSummary,
  fetchIntradayBars,
  fetchMarketBreadth,
  fetchPredictionTask,
  fetchQuote,
  fetchRelativePerformance,
  fetchSectors,
  fetchSecurities,
  fetchSystemLogs,
  fetchSystemOverview,
  fetchWatchlist,
  invalidatePredictionCache,
  listAcquisitionTasks,
  removeWatchlistItem,
  runPrediction,
  subscribeAcquisitionTaskEvents,
  runMlArena,
  fetchMlTask,
  fetchArenaLeaderboard,
  exportArenaReport,
} from './api';
import { useDisplayProfile } from './hooks/useDisplay';
import { useDelayedLoading } from './hooks/useDelayedLoading';
import { useTheme } from './hooks/useTheme';
import { useI18n } from './i18n/I18nContext';
import type { TranslationKey } from './i18n/types';
import { parseApiError, type FriendlyError } from './lib/errorMessages';
import { fmtClock } from './lib/format';

const DEFAULT_INDEX_SYMBOLS = [
  '000001.SH',
  '399001.SZ',
  'HSI.HK',
  'SPX.US',
  'NDX.US',
  'DJI.US',
];

const INDEX_LABEL_KEYS: Record<string, TranslationKey> = {
  '000001.SH': 'idx.sh',
  '399001.SZ': 'idx.sz',
  '000300.SH': 'idx.hs300',
  '399006.SZ': 'idx.cyb',
  'HSI.HK': 'idx.hsi',
  'HSTECH.HK': 'idx.hstech',
  'SPX.US': 'idx.spx',
  'NDX.US': 'idx.ndx',
  'DJI.US': 'idx.dji',
  'IXIC.US': 'idx.ixic',
  'TWII.TW': 'idx.twii',
  'N225.JP': 'idx.n225',
  'KS11.KR': 'idx.ks11',
};

const COLOR_KEY = 'mie.colorScheme';

function readColorScheme(): ColorScheme {
  try {
    return localStorage.getItem(COLOR_KEY) === 'INTL' ? 'INTL' : 'CN';
  } catch {
    return 'CN';
  }
}

export const App: React.FC = () => {
  const { locale, t } = useI18n();
  const [selectedSymbol, setSelectedSymbol] = useState('600519.SH');
  const [timeframe, setTimeframe] = useState<Timeframe>('1d');
  const [adjType, setAdjType] = useState<AdjustType>('none');
  const [colorScheme, setColorScheme] = useState<ColorScheme>(readColorScheme);

  const [securities, setSecurities] = useState<Security[]>([]);
  const [fxRates, setFxRates] = useState<FxRatesResponse | null>(null);
  const [quote, setQuote] = useState<QuoteResponse | null>(null);
  const [bars, setBars] = useState<IndicatorRow[]>([]);
  const [breadth, setBreadth] = useState<BreadthReport | null>(null);
  const [sectors, setSectors] = useState<SectorSummary[]>([]);
  const [relative, setRelative] = useState<RelativePerformance | null>(null);
  const [prediction, setPrediction] = useState<PredictionResult | null>(null);
  const [walkForward, setWalkForward] = useState<ModelEvaluationSummary | null>(null);
  const [evaluationRun, setEvaluationRun] = useState<EvaluationRunRecord | null>(null);
  const [arenaRun, setArenaRun] = useState<ArenaRunRecord | null>(null);
  const [isRunningArena, setIsRunningArena] = useState<boolean>(false);
  const [selectedArenaModelId, setSelectedArenaModelId] = useState<string | null>(null);
  const [evalHorizon, setEvalHorizon] = useState<number>(5);
  const [evalModel, setEvalModel] = useState<string>('lightgbm_quant_model');
  const [isComparingModels, setIsComparingModels] = useState<boolean>(false);
  const [predRunMode, setPredRunMode] = useState<PredictionExecutionMode>('recommended');
  const [predDevicePref, setPredDevicePref] = useState<PredictionDevicePreference>('auto');
  const [predForceRetrain, setPredForceRetrain] = useState<boolean>(false);
  const [isRunningPrediction, setIsRunningPrediction] = useState<boolean>(false);
  const [predRunTask, setPredRunTask] = useState<PredictionTaskInfo | null>(null);
  const [predRunResult, setPredRunResult] = useState<PredictionRunResultPayload | null>(null);
  const [predRunError, setPredRunError] = useState<FriendlyError | null>(null);
  const [predCooldownSeconds, setPredCooldownSeconds] = useState<number>(0);
  const predTaskRunIdRef = useRef(0);

  const [qualityStatus, setQualityStatus] = useState('NO_DATA');
  const [isCached, setIsCached] = useState(false);
  const [dataOrigin, setDataOrigin] = useState('unknown');
  const [sourceInterface, setSourceInterface] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [isFetchingIntraday, setIsFetchingIntraday] = useState(false);
  const [exchangeTz, setExchangeTz] = useState<string>('Asia/Shanghai');
  const [intradayRetentionDays, setIntradayRetentionDays] = useState<number>(30);
  const [lastLoadedAt, setLastLoadedAt] = useState<string | null>(null);

  const [indices, setIndices] = useState<
    Array<{
      symbol: string;
      price: number | null;
      pct: number | null;
      asOf?: string | null;
      currency?: string;
      lastTradeDate?: string | null;
      qualityStatus?: string;
    }>
  >(DEFAULT_INDEX_SYMBOLS.map((sym) => ({ symbol: sym, price: null, pct: null })));
  const [health, setHealth] = useState<HealthState>('checking');

  const [updateOpen, setUpdateOpen] = useState(false);
  const [updatePrefill, setUpdatePrefill] = useState<string[] | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [providersOpen, setProvidersOpen] = useState(false);
  const [statusModalOpen, setStatusModalOpen] = useState(false);
  const [trainingModalOpen, setTrainingModalOpen] = useState(false);
  const [activePage, setActivePage] = useState<RailPageId>('market');
  const [focusedNewsId, setFocusedNewsId] = useState<string | null>(null);
  const [dockTab, setDockTab] = useState<DockTabId>('breadth');
  const [hasLocalMarketData, setHasLocalMarketData] = useState(false);
  const [unreadLogErrors, setUnreadLogErrors] = useState(0);
  const lastSeenErrorCountRef = useRef<number | null>(null);
  const [activeTaskId, setActiveTaskId] = useState<string | null>(null);
  const [activeTaskSnap, setActiveTaskSnap] = useState<AcquisitionTaskEventSnapshot | null>(null);
  const [watchlist, setWatchlist] = useState<WatchlistItem[]>([]);
  const [watchlistBusy, setWatchlistBusy] = useState(false);
  const [bannerError, setBannerError] = useState<FriendlyError | null>(null);
  const [isDesktop] = useState(() => {
    if (typeof window === 'undefined') return false;
    return Boolean(window.pywebview || new URLSearchParams(window.location.search).get('desktop') === '1');
  });
  const [isWindowBlurred, setIsWindowBlurred] = useState(false);
  const [isWindowMaximized, setIsWindowMaximized] = useState(false);
  const [isMinimizing, setIsMinimizing] = useState(false);
  const minimizeTimerRef = useRef<number | null>(null);
  const [barsForSymbol, setBarsForSymbol] = useState<{
    symbol: string;
    count: number;
    ready: boolean;
  }>({ symbol: '', count: 0, ready: false });
  const forcePredRefreshRef = useRef(false);

  const [pageRatio, setPageRatio] = useState(1);
  const display = useDisplayProfile();
  const { theme, toggleTheme } = useTheme();
  const showGlobalTopProgress = useDelayedLoading(isLoading, 250, 280);
  const requestId = useRef(0);
  const predictionRequestId = useRef(0);

  const security = securities.find((s) => s.symbol === selectedSymbol);
  const latestIndicator = bars.length > 0 ? bars[bars.length - 1] : null;
  const viewKey = selectedSymbol + ':' + timeframe + ':' + adjType;

  /* ---- colour scheme persistence -------------------------------------- */
  useEffect(() => {
    try {
      localStorage.setItem(COLOR_KEY, colorScheme);
    } catch {
      /* private mode */
    }
  }, [colorScheme]);

  /* ---- one-off catalogue & macro -------------------------------------- */
  useEffect(() => {
    let alive = true;
    fetchSecurities(undefined, undefined, 10000).then((res) => {
      if (alive) setSecurities(res.items ?? []);
    });
    fetchFxRates().then((fx) => {
      if (alive && fx) setFxRates(fx);
    });
    fetchMarketBreadth('CN_A').then((data) => {
      if (alive) setBreadth(data);
    });
    fetchSectors('000001.SH').then((data) => {
      if (alive) setSectors(data);
    });
    fetchWatchlist()
      .then((res) => {
        if (alive) setWatchlist(res.items ?? []);
      })
      .catch(() => {
        /* ignore offline watchlist bootstrap */
      });
    fetchSystemOverview()
      .then((ov) => {
        if (alive && ov) setHasLocalMarketData((ov.covered_symbols_count ?? 0) > 0);
      })
      .catch(() => {
        /* ignore offline overview bootstrap */
      });
    return () => {
      alive = false;
    };
  }, []);

  const loadWatchlist = useCallback(async () => {
    try {
      const res = await fetchWatchlist();
      setWatchlist(res.items ?? []);
    } catch {
      /* ignore silent reload error */
    }
  }, []);

  // Re-attach running background task indicator on load
  useEffect(() => {
    if (activeTaskId) return;
    let alive = true;
    listAcquisitionTasks(5, 'RUNNING')
      .then((res) => {
        if (!alive) return;
        const first = res.tasks?.[0];
        if (first) {
          setActiveTaskId(first.task_id);
        }
      })
      .catch(() => {
        /* ignore background task discovery failure */
      });
    return () => {
      alive = false;
    };
  }, [activeTaskId]);

  /* ---- health probe ---------------------------------------------------- */
  const probeHealth = useCallback(async () => {
    const res = await fetchHealth();
    setHealth(res ? 'live' : 'offline');
  }, []);

  useEffect(() => {
    void probeHealth();
    const timer = window.setInterval(() => {
      void probeHealth();
    }, 30000);
    return () => window.clearInterval(timer);
  }, [probeHealth]);

  /* ---- index strip ----------------------------------------------------- */
  const loadIndices = useCallback(async () => {
    const summary = await fetchIndicesSummary();
    if (summary && summary.items && summary.items.length > 0) {
      setIndices(
        summary.items.slice(0, 6).map((item) => ({
          symbol: item.symbol,
          price: item.has_data ? (item.last_price ?? null) : null,
          pct: item.has_data ? (item.pct_change ?? null) : null,
          asOf: item.ts ?? null,
          currency: item.currency,
          lastTradeDate: item.last_trade_date ?? null,
          qualityStatus: item.data_quality_status,
        })),
      );
      return;
    }
    const results = await Promise.allSettled(
      DEFAULT_INDEX_SYMBOLS.map((sym) => fetchQuote(sym)),
    );
    setIndices(
      DEFAULT_INDEX_SYMBOLS.map((sym, i) => {
        const result = results[i];
        const q = result.status === 'fulfilled' ? result.value : null;
        return {
          symbol: sym,
          price: q?.last_price ?? null,
          pct: q?.pct_change ?? null,
          asOf: q?.ts ?? null,
          currency: q?.currency,
          lastTradeDate: q?.last_trade_date ?? null,
        };
      }),
    );
  }, []);

  useEffect(() => {
    void loadIndices();
  }, [loadIndices]);

  /* ---- instrument market data (chart view & indicators) --------------- */
  const loadMarket = useCallback(async () => {
    const ticket = ++requestId.current;
    setIsLoading(true);
    setBarsForSymbol({ symbol: selectedSymbol, count: 0, ready: false });
    try {
      const [quoteRes, indRes, perfRes] = await Promise.all([
        fetchQuote(selectedSymbol),
        fetchIndicators(selectedSymbol, timeframe, adjType),
        fetchRelativePerformance(selectedSymbol, '000001.SH'),
      ]);

      if (ticket !== requestId.current) return;

      setQuote(quoteRes);
      if (quoteRes?.exchange_tz) setExchangeTz(quoteRes.exchange_tz);
      setDataOrigin(quoteRes?.data_origin ?? 'unknown');
      setSourceInterface(quoteRes?.source_interface ?? '');

      if (indRes && indRes.rows.length > 0) {
        setBars(indRes.rows);
        setIsCached(indRes.is_cached);
        setQualityStatus('PASS');
        setHasLocalMarketData(true);
        if (isIntradayTimeframe(timeframe)) {
          setIntradayRetentionDays(timeframe === '1m' ? 5 : 30);
        }
        setBarsForSymbol({ symbol: selectedSymbol, count: indRes.rows.length, ready: true });
      } else {
        const fallback = await fetchBars(selectedSymbol, timeframe, adjType);
        if (ticket !== requestId.current) return;
        setBars(fallback.bars as IndicatorRow[]);
        setIsCached(fallback.is_cached);
        setQualityStatus(fallback.data_quality_status);
        if (fallback.exchange_tz) setExchangeTz(fallback.exchange_tz);
        if (fallback.intraday_retention_days) {
          setIntradayRetentionDays(fallback.intraday_retention_days);
        }
        if (fallback.bars.length > 0) setHasLocalMarketData(true);
        if (fallback.data_origin) setDataOrigin(fallback.data_origin);
        if (fallback.source_interface) setSourceInterface(fallback.source_interface);
        setBarsForSymbol({ symbol: selectedSymbol, count: fallback.bars.length, ready: true });
      }

      setRelative(perfRes);
      setLastLoadedAt(new Date().toISOString());
    } catch (err) {
      console.warn('market data load failed', err);
      if (ticket === requestId.current) {
        setBarsForSymbol({ symbol: selectedSymbol, count: 0, ready: true });
      }
    } finally {
      if (ticket === requestId.current) setIsLoading(false);
    }
  }, [selectedSymbol, timeframe, adjType]);

  useEffect(() => {
    void loadMarket();
  }, [loadMarket]);

  /* ---- point-in-time prediction (single-flight; <95 bars skipped; 1s cooldown) - */
  const loadPrediction = useCallback(
    async (forceRefresh: boolean = false, signal?: AbortSignal) => {
      if (isIntradayTimeframe(timeframe)) {
        // Daily forecast stays anchored to daily OHLCV; clear only if from another symbol.
        setPrediction((prev) =>
          prev && prev.symbol.toUpperCase() !== selectedSymbol.toUpperCase() ? null : prev,
        );
        return;
      }
      if (!barsForSymbol.ready || barsForSymbol.symbol !== selectedSymbol) {
        return;
      }
      if (barsForSymbol.count < 95) {
        ++predictionRequestId.current;
        setPrediction(null);
        setWalkForward(null);
        return;
      }
      const ticket = ++predictionRequestId.current;
      const predRes = await fetchForecast(selectedSymbol, evalHorizon, evalModel, false, {
        forceRefresh,
        signal,
        timeframe: '1d',
        scope: 'per_symbol',
        thresholdMode: 'horizon_scaled',
      });
      if (signal?.aborted || ticket !== predictionRequestId.current) return;
      setPrediction(predRes);
      setWalkForward(null);
    },
    [selectedSymbol, evalHorizon, evalModel, barsForSymbol, timeframe],
  );

  const handleFetchIntraday = useCallback(async () => {
    if (!isIntradayTimeframe(timeframe) || isFetchingIntraday) return;
    setIsFetchingIntraday(true);
    setBannerError(null);
    try {
      const res = await fetchIntradayBars({
        symbol: selectedSymbol,
        timeframe,
        force_refresh: true,
      });
      if (res.exchange_tz) setExchangeTz(res.exchange_tz);
      if (res.retention_days) setIntradayRetentionDays(res.retention_days);
      await loadMarket();
    } catch (err) {
      setBannerError(parseApiError(err, locale));
    } finally {
      setIsFetchingIntraday(false);
    }
  }, [timeframe, isFetchingIntraday, selectedSymbol, loadMarket, locale]);

  useEffect(() => {
    if (predCooldownSeconds <= 0) return;
    const timer = window.setTimeout(() => {
      setPredCooldownSeconds((prev) => {
        const next = Math.max(0, prev - 1);
        if (next === 0) {
          setPredRunError((cur) => (cur?.code === 'RATE_LIMIT_EXCEEDED' ? null : cur));
        }
        return next;
      });
    }, 1000);
    return () => window.clearTimeout(timer);
  }, [predCooldownSeconds]);

  const runFairComparison = useCallback(async () => {
    if (predCooldownSeconds > 0) {
      setPredRunError({
        code: 'RATE_LIMIT_EXCEEDED',
        title: t('app.errCooldownTitle'),
        message: t('app.errCooldownMsg', { seconds: predCooldownSeconds }),
        hint: t('app.errCooldownCompareHint'),
        actionKind: 'wait_retry',
        actionLabel: t('app.errCooldownAction'),
        retryAfterSeconds: predCooldownSeconds,
      });
      return;
    }
    setIsComparingModels(true);
    try {
      setPredCooldownSeconds(1);
      const res = await compareModelsEvaluation(
        selectedSymbol,
        evalHorizon,
        ['naive_drift_baseline', 'ridge_linear_baseline', 'lightgbm_quant_model'],
        false,
        {
          forceRefresh: true,
          timeframe: '1d',
          scope: 'per_symbol',
          thresholdMode: 'horizon_scaled',
        },
      );
      setEvaluationRun(res);
    } finally {
      setIsComparingModels(false);
    }
  }, [selectedSymbol, evalHorizon, predCooldownSeconds, t]);

  useEffect(() => {
    setEvaluationRun(null);
    setSelectedArenaModelId(null);
    setPredRunResult(null);
    setPredRunError(null);
    let cancelled = false;
    void fetchArenaLeaderboard(selectedSymbol, evalHorizon)
      .then((res) => {
        if (!cancelled) setArenaRun(res);
      })
      .catch(() => {
        if (!cancelled) setArenaRun(null);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedSymbol, evalHorizon]);

  const handleRunArena = useCallback(async () => {
    if (isRunningArena || barsForSymbol.count < 95) return;
    setIsRunningArena(true);
    setPredRunError(null);
    try {
      const task = await runMlArena({
        symbol: selectedSymbol,
        horizon: evalHorizon,
        set_champion_default: true,
      });
      for (let i = 0; i < 160; i++) {
        await new Promise((r) => window.setTimeout(r, 350));
        const cur = await fetchMlTask(task.task_id);
        if (cur.status === 'completed') {
          const lb = await fetchArenaLeaderboard(selectedSymbol, evalHorizon);
          setArenaRun(lb);
          if (lb?.champion_model_id) {
            setSelectedArenaModelId(lb.champion_model_id);
          }
          invalidatePredictionCache(selectedSymbol);
          forcePredRefreshRef.current = true;
          void loadPrediction(true);
          break;
        }
        if (cur.status === 'failed' || cur.status === 'cancelled') {
          if (cur.error) setPredRunError(parseApiError(new Error(cur.error), locale));
          break;
        }
      }
    } catch (err) {
      setPredRunError(parseApiError(err, locale));
    } finally {
      setIsRunningArena(false);
    }
  }, [barsForSymbol.count, evalHorizon, isRunningArena, loadPrediction, locale, selectedSymbol]);

  const handleSelectArenaModel = useCallback(
    async (modelId: string, family: string) => {
      setSelectedArenaModelId(modelId);
      try {
        const pred = await fetchForecast(selectedSymbol, evalHorizon, evalModel, false, {
          forceRefresh: true,
          timeframe: '1d',
          scope: 'per_symbol',
          thresholdMode: 'horizon_scaled',
          modelId,
          modelFamily: family,
        });
        if (pred) {
          setPrediction(pred);
        }
      } catch (err) {
        setPredRunError(parseApiError(err, locale));
      }
    },
    [evalHorizon, evalModel, locale, selectedSymbol],
  );

  const handleCancelOneClickPrediction = useCallback(async () => {
    const taskId = predRunTask?.task_id;
    if (!taskId) return;
    try {
      const updated = await cancelPredictionTask(taskId);
      setPredRunTask(updated);
      setIsRunningPrediction(false);
    } catch (err) {
      setPredRunError(parseApiError(err, locale));
    }
  }, [predRunTask?.task_id, locale]);

  const handleRunOneClickPrediction = useCallback(async () => {
    if (predCooldownSeconds > 0) {
      setPredRunError({
        code: 'RATE_LIMIT_EXCEEDED',
        title: t('app.errCooldownTitle'),
        message: t('app.errCooldownMsg', { seconds: predCooldownSeconds }),
        hint: t('app.errCooldownSharedHint'),
        actionKind: 'wait_retry',
        actionLabel: t('app.errCooldownAction'),
        retryAfterSeconds: predCooldownSeconds,
      });
      return;
    }

    if (barsForSymbol.ready && barsForSymbol.symbol === selectedSymbol && barsForSymbol.count < 95) {
      setPredRunError({
        code: 'INSUFFICIENT_DATA',
        title: t('app.errInsufficientTitle'),
        message: t('app.errInsufficientMsg', { symbol: selectedSymbol, count: barsForSymbol.count }),
        hint: t('app.errInsufficientHint'),
        actionKind: 'open_update',
        actionLabel: t('app.errInsufficientAction'),
      });
      return;
    }

    const runTicket = ++predTaskRunIdRef.current;
    setIsRunningPrediction(true);
    setPredRunError(null);
    setPredRunTask(null);

    try {
      const res = await runPrediction({
        symbol: selectedSymbol,
        timeframe: '1d',
        horizon: evalHorizon,
        mode: predRunMode,
        model_name: evalModel,
        force_retrain: predForceRetrain,
        device_preference: predDevicePref,
        allow_synthetic: false,
      });
      if (runTicket !== predTaskRunIdRef.current) return;

      if (res.execution_path === 'fast_inference' && res.primary_prediction) {
        const fastPayload: PredictionRunResultPayload = {
          execution_path: res.execution_path,
          symbol: res.symbol,
          timeframe: res.timeframe,
          horizon: res.horizon,
          mode: res.mode,
          device_used: res.device_used,
          device_notice: res.device_notice,
          weights_trained_as_of: res.weights_trained_as_of,
          primary_prediction: res.primary_prediction,
          model_predictions: res.model_predictions ?? [res.primary_prediction],
          consensus: res.consensus ?? {
            total_models: 1,
            bullish_count: res.primary_prediction.point_estimate > 0 ? 1 : 0,
            bearish_count: res.primary_prediction.point_estimate < 0 ? 1 : 0,
            neutral_count: res.primary_prediction.point_estimate === 0 ? 1 : 0,
            agreement_level: 'strong',
            consensus_direction:
              res.primary_prediction.point_estimate > 0
                ? 'bullish'
                : res.primary_prediction.point_estimate < 0
                  ? 'bearish'
                  : 'neutral',
            consensus_return_low: res.primary_prediction.lower_bound,
            consensus_return_high: res.primary_prediction.upper_bound,
            summary_text: t('app.fastInferenceDone'),
          },
          baseline_check: res.baseline_check ?? { reliability_status: 'NOT_VERIFIED' },
        };
        setPredRunResult(fastPayload);
        setPrediction(fastPayload.primary_prediction);
        setPredCooldownSeconds(1);
        setIsRunningPrediction(false);
        return;
      }

      if (res.task) {
        setPredRunTask(res.task);
        const targetTaskId = res.task.task_id;
        while (runTicket === predTaskRunIdRef.current) {
          await new Promise((resolve) => window.setTimeout(resolve, 650));
          if (runTicket !== predTaskRunIdRef.current) return;
          const info = await fetchPredictionTask(targetTaskId);
          if (runTicket !== predTaskRunIdRef.current) return;
          setPredRunTask(info);

          if (info.status === 'completed' && info.result) {
            const donePayload: PredictionRunResultPayload = {
              ...info.result,
              device_notice: info.result.device_notice ?? res.device_notice,
            };
            setPredRunResult(donePayload);
            setPrediction(donePayload.primary_prediction);
            invalidatePredictionCache(selectedSymbol);
            setPredCooldownSeconds(1);
            setIsRunningPrediction(false);
            return;
          }
          if (info.status === 'failed' || info.status === 'timeout') {
            setPredRunError(
              parseApiError(
                new Error(
                  info.error ||
                    (info.status === 'timeout' ? 'PREDICTION_TIMEOUT' : t('app.predTaskFailed')),
                ),
                locale,
              ),
            );
            setIsRunningPrediction(false);
            return;
          }
          if (info.status === 'cancel_requested') {
            setIsRunningPrediction(false);
            return;
          }
        }
      } else {
        setIsRunningPrediction(false);
      }
    } catch (err) {
      if (runTicket !== predTaskRunIdRef.current) return;
      const friendly = parseApiError(err, locale);
      if (friendly.code === 'RATE_LIMIT_EXCEEDED') {
        const waitSec = friendly.retryAfterSeconds ?? 1;
        setPredCooldownSeconds(waitSec);
        setPredRunError({
          ...friendly,
          message: t('app.errCooldownMsg', { seconds: waitSec }),
        });
      } else {
        setPredRunError(friendly);
      }
      setIsRunningPrediction(false);
    }
  }, [
    selectedSymbol,
    evalHorizon,
    predRunMode,
    evalModel,
    predForceRetrain,
    predDevicePref,
    predCooldownSeconds,
    barsForSymbol,
    locale,
    t,
  ]);

  useEffect(() => {
    const controller = new AbortController();
    const force = forcePredRefreshRef.current;
    forcePredRefreshRef.current = false;
    void loadPrediction(force, controller.signal);
    return () => {
      controller.abort();
    };
  }, [loadPrediction]);

  const refreshAll = useCallback(() => {
    invalidatePredictionCache(selectedSymbol);
    forcePredRefreshRef.current = true;
    void fetchSecurities(undefined, undefined, 500).then((res) => setSecurities(res.items ?? []));
    void fetchSystemOverview()
      .then((ov) => {
        if (ov) setHasLocalMarketData((ov.covered_symbols_count ?? 0) > 0);
      })
      .catch(() => {});
    void loadMarket();
    void loadIndices();
    void probeHealth();
    void fetchMarketBreadth('CN_A').then(setBreadth);
    void fetchSectors('000001.SH').then(setSectors);
  }, [selectedSymbol, loadMarket, loadIndices, probeHealth]);

  // Desktop mode (0.5.5): sync PyWebView maximize state, window focus/blur, and restore reset
  useEffect(() => {
    if (!isDesktop) return;
    let alive = true;
    const syncDesktopBridge = async () => {
      const ctxFn = window.pywebview?.api?.get_desktop_context;
      if (typeof ctxFn !== 'function') return;
      try {
        const ctx = await ctxFn();
        if (!alive || !ctx) return;
        setIsWindowMaximized(Boolean(ctx.is_maximized));
      } catch {
        /* ignore transient bridge init delay */
      }
    };

    const onReady = () => {
      void syncDesktopBridge();
    };
    const onBlur = () => setIsWindowBlurred(true);
    const onFocus = () => {
      setIsWindowBlurred(false);
      setIsMinimizing(false);
    };
    const onVisibilityChange = () => {
      if (!document.hidden) {
        setIsMinimizing(false);
      }
    };

    void syncDesktopBridge();
    window.addEventListener('pywebviewready', onReady);
    window.addEventListener('blur', onBlur);
    window.addEventListener('focus', onFocus);
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      alive = false;
      window.removeEventListener('pywebviewready', onReady);
      window.removeEventListener('blur', onBlur);
      window.removeEventListener('focus', onFocus);
      document.removeEventListener('visibilitychange', onVisibilityChange);
      if (minimizeTimerRef.current !== null) {
        window.clearTimeout(minimizeTimerRef.current);
      }
    };
  }, [isDesktop]);

  /* ---- honest page-height gauge (target ≤ 1.5 screens) ---------------- */
  useEffect(() => {
    const measure = () => {
      const doc = document.documentElement;
      const ratio = doc.scrollHeight / Math.max(1, window.innerHeight);
      setPageRatio(Math.round(Math.min(9.99, ratio) * 100) / 100);
    };
    measure();
    const timer = window.setTimeout(measure, 240);
    window.addEventListener('resize', measure);
    return () => {
      window.clearTimeout(timer);
      window.removeEventListener('resize', measure);
    };
  }, [isLoading, drawerOpen, updateOpen, activePage]);

  const onTaskCompleted = useCallback(() => {
    invalidatePredictionCache(selectedSymbol);
    forcePredRefreshRef.current = true;
    void fetchSecurities(undefined, undefined, 10000).then((res) => setSecurities(res.items ?? []));
    void fetchSystemOverview()
      .then((ov) => {
        if (ov) setHasLocalMarketData((ov.covered_symbols_count ?? 0) > 0);
      })
      .catch(() => {});
    void loadMarket();
    void loadIndices();
    void loadWatchlist();
  }, [selectedSymbol, loadMarket, loadIndices, loadWatchlist]);

  // Keep TopBar mini progress capsule updated via fetch SSE even when drawer is closed
  useEffect(() => {
    if (!activeTaskId) {
      setActiveTaskSnap(null);
      return;
    }
    let finishedNotified = false;
    const unsubscribe = subscribeAcquisitionTaskEvents(activeTaskId, (snap) => {
      setActiveTaskSnap(snap);
      if (
        !finishedNotified &&
        (snap.status === 'SUCCESS' || (snap.status === 'PARTIAL_SUCCESS' && snap.completed_symbols > 0))
      ) {
        finishedNotified = true;
        onTaskCompleted();
      }
    });
    return unsubscribe;
  }, [activeTaskId, onTaskCompleted]);

  const openUpdateForSymbols = useCallback((symbols?: string[]) => {
    setUpdatePrefill(symbols && symbols.length > 0 ? symbols : null);
    setUpdateOpen(true);
  }, []);

  const handleFriendlyAction = useCallback(
    (friendly: FriendlyError) => {
      if (friendly.actionKind === 'open_provider_settings') {
        setProvidersOpen(true);
        return;
      }
      if (friendly.actionKind === 'open_update') {
        openUpdateForSymbols([selectedSymbol]);
        return;
      }
      if (friendly.actionKind === 'retry') {
        setBannerError(null);
        refreshAll();
        return;
      }
      setBannerError(null);
    },
    [openUpdateForSymbols, refreshAll, selectedSymbol],
  );

  const handleToggleWatchlist = useCallback(
    async (symbol: string) => {
      const clean = symbol.trim().toUpperCase();
      if (!clean || clean === '—') return;
      const exists = watchlist.some((item) => item.symbol === clean);
      setWatchlistBusy(true);
      setBannerError(null);
      try {
        if (exists) {
          await removeWatchlistItem(clean);
        } else {
          await addWatchlistItem(clean);
        }
        await loadWatchlist();
      } catch (err) {
        setBannerError(parseApiError(err, locale));
      } finally {
        setWatchlistBusy(false);
      }
    },
    [watchlist, loadWatchlist, locale],
  );

  const handleRemoveWatchlist = useCallback(
    async (symbol: string) => {
      setWatchlistBusy(true);
      setBannerError(null);
      try {
        await removeWatchlistItem(symbol);
        await loadWatchlist();
      } catch (err) {
        setBannerError(parseApiError(err, locale));
      } finally {
        setWatchlistBusy(false);
      }
    },
    [loadWatchlist, locale],
  );

  const activeTaskCount =
    activeTaskSnap && (activeTaskSnap.status === 'PENDING' || activeTaskSnap.status === 'RUNNING')
      ? 1
      : drawerOpen
        ? 1
        : 0;

  // Lightweight background poll for new ERROR log indicator while viewing market Bento
  useEffect(() => {
    if (activePage === 'logs') {
      setUnreadLogErrors(0);
      return;
    }
    let alive = true;
    const probeErrors = async () => {
      try {
        const res = await fetchSystemLogs({ level: 'ERROR', limit: 1, suppressAuthEvent: true });
        if (!alive) return;
        if (lastSeenErrorCountRef.current === null) {
          lastSeenErrorCountRef.current = res.error_count;
        } else if (res.error_count > lastSeenErrorCountRef.current) {
          setUnreadLogErrors(res.error_count - lastSeenErrorCountRef.current);
        }
      } catch {
        /* ignore background probe failures */
      }
    };
    void probeErrors();
    const timer = window.setInterval(() => {
      void probeErrors();
    }, 10000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
  }, [activePage]);

  const handleOpenLogsPage = () => {
    setActivePage('logs');
    setUnreadLogErrors(0);
    void fetchSystemLogs({ level: 'ERROR', limit: 1, suppressAuthEvent: true })
      .then((res) => {
        lastSeenErrorCountRef.current = res.error_count;
      })
      .catch(() => {
        /* ignore */
      });
  };

  const handleMinimizeWindow = useCallback(() => {
    const reduced =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduced) {
      void window.pywebview?.api?.minimize_window?.();
      return;
    }
    setIsMinimizing(true);
    if (minimizeTimerRef.current !== null) {
      window.clearTimeout(minimizeTimerRef.current);
    }
    minimizeTimerRef.current = window.setTimeout(() => {
      minimizeTimerRef.current = null;
      void window.pywebview?.api?.minimize_window?.();
      if (!window.pywebview) {
        window.setTimeout(() => setIsMinimizing(false), 320);
      }
    }, 120);
  }, []);

  const localizedIndices: IndexQuote[] = indices.slice(0, 6).map((q) => {
    const labelKey = INDEX_LABEL_KEYS[q.symbol];
    const secMatch = securities.find((s) => s.symbol === q.symbol);
    const label = labelKey
      ? t(labelKey)
      : (locale === 'en-US' ? secMatch?.en_name : secMatch?.name) || q.symbol;
    return {
      symbol: q.symbol,
      label,
      price: q.price ?? null,
      pct: q.pct ?? null,
      asOf: q.asOf ?? null,
      currency: q.currency,
      lastTradeDate: q.lastTradeDate ?? null,
      qualityStatus: q.qualityStatus,
    };
  });

  return (
    <div className={isMinimizing ? 'moss-shell moss-shell--minimizing' : 'moss-shell'}>
      <LeftIconRail
        activePage={activePage}
        onSelectPage={(page) => setActivePage(page)}
        onOpenLogs={handleOpenLogsPage}
        unreadLogErrors={unreadLogErrors}
        health={health}
        theme={theme}
        onToggleTheme={toggleTheme}
        onOpenSystemStatus={() => setStatusModalOpen(true)}
      />

      <div className="moss-main">
        <TopBar
          indices={localizedIndices}
          securities={securities}
          selectedSymbol={selectedSymbol}
          onSelectSymbol={setSelectedSymbol}
          colorScheme={colorScheme}
          onColorSchemeChange={setColorScheme}
          isRefreshing={isLoading}
          onRefresh={refreshAll}
          activeTask={activeTaskSnap}
          onOpenMonitor={() => setDrawerOpen(true)}
          onOpenUpdate={() => openUpdateForSymbols()}
          watchlistSymbols={watchlist.map((w) => w.symbol)}
          onSecurityRegistered={(sec) =>
            setSecurities((prev) =>
              prev.some((item) => item.symbol === sec.symbol) ? prev : [...prev, sec],
            )
          }
          isDesktop={isDesktop}
          isWindowBlurred={isWindowBlurred}
          isWindowMaximized={isWindowMaximized}
          onCloseWindow={() => void window.pywebview?.api?.close_window?.()}
          onMinimizeWindow={handleMinimizeWindow}
          onToggleMaximize={() => {
            const toggleFn = window.pywebview?.api?.toggle_maximize;
            if (typeof toggleFn === 'function') {
              void toggleFn().then((res) => {
                if (typeof res?.is_maximized === 'boolean') {
                  setIsWindowMaximized(res.is_maximized);
                }
              });
            }
          }}
        />
        <div className="smart-progress-anchor">
          <SmartProgressBar
            active={showGlobalTopProgress}
            variant="top"
            label={t('app.loadingBars')}
            testId="global-top-progress"
          />
        </div>

        {bannerError && (
          <div className="toast-banner" role="alert">
            <div className="flex items-center justify-between gap-3 px-5">
              <div className="flex min-w-0 items-center gap-2">
                <span className="font-semibold">{bannerError.title}</span>
                <span className="truncate text-[var(--ink-soft)]">{bannerError.message}</span>
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                {bannerError.actionKind !== 'none' && bannerError.actionLabel && (
                  <button
                    type="button"
                    className="btn btn--primary h-6 px-2 text-[0.64rem]"
                    onClick={() => handleFriendlyAction(bannerError)}
                  >
                    {bannerError.actionLabel}
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn--quiet h-6 px-2 text-[0.64rem]"
                  onClick={() => setBannerError(null)}
                >
                  {t('app.dismiss')}
                </button>
              </div>
            </div>
          </div>
        )}

        {activePage === 'logs' ? (
          <div key="page-logs" className="page-enter flex flex-1 min-h-0 flex-col">
            <LogsPage
              onBackToMarket={() => setActivePage('market')}
            />
          </div>
        ) : activePage === 'portfolio' ? (
          <div key="page-portfolio" className="page-enter flex flex-1 min-h-0 flex-col">
            <PortfolioPage
              colorScheme={colorScheme}
              securities={securities}
              onSelectMarketSymbol={(sym) => {
                setSelectedSymbol(sym);
                setActivePage('market');
              }}
            />
          </div>
        ) : activePage === 'news' ? (
          <div key="page-news" className="page-enter flex flex-1 min-h-0 flex-col">
            <NewsPage
              onBackToMarket={() => setActivePage('market')}
              onSelectMarketSymbol={(sym) => {
                setSelectedSymbol(sym);
                setActivePage('market');
              }}
              watchlistSymbols={watchlist.map((item) => item.symbol)}
              selectedMarketSymbol={selectedSymbol}
              focusedNewsId={focusedNewsId}
              onConsumeFocusedNewsId={() => setFocusedNewsId(null)}
            />
          </div>
        ) : (
        <main key="page-market" className="moss-canvas page-enter">
          <div className="moss-bento-top">
            <ChartWorkspace
              bars={bars}
              timeframe={timeframe}
              adjType={adjType}
              colorScheme={colorScheme}
              theme={theme}
              symbol={selectedSymbol}
              qualityStatus={qualityStatus}
              isLoading={isLoading}
              viewKey={viewKey}
              hasLocalMarketData={hasLocalMarketData || bars.length > 0}
              isWatchlisted={watchlist.some((item) => item.symbol === selectedSymbol)}
              watchlistBusy={watchlistBusy}
              onToggleWatchlist={(sym) => void handleToggleWatchlist(sym)}
              prediction={prediction}
              quote={quote}
              security={security}
              fxRates={fxRates}
              isCached={isCached}
              dataOrigin={dataOrigin}
              onTimeframeChange={setTimeframe}
              onAdjTypeChange={setAdjType}
              onColorSchemeChange={setColorScheme}
              onOpenProviders={() => setProvidersOpen(true)}
              onQuickDemoPull={() => openUpdateForSymbols(DEMO_STARTER_SYMBOLS)}
              onCustomPull={() => openUpdateForSymbols([selectedSymbol])}
              onOpenUpdate={() => openUpdateForSymbols()}
              exchangeTz={exchangeTz}
              intradayRetentionDays={intradayRetentionDays}
              isFetchingIntraday={isFetchingIntraday}
              onFetchIntraday={() => void handleFetchIntraday()}
              onOpenNewsEvent={(newsId) => {
                setFocusedNewsId(newsId);
                setActivePage('news');
              }}
            />

            <PredictionPanelCard
              activeSymbol={selectedSymbol}
              totalBars={bars.length}
              quote={quote}
              prediction={prediction}
              walkForward={walkForward}
              evaluationRun={evaluationRun}
              evalHorizon={evalHorizon}
              evalModel={evalModel}
              isComparingModels={isComparingModels}
              onEvalHorizonChange={setEvalHorizon}
              onEvalModelChange={setEvalModel}
              onRunCompare={() => void runFairComparison()}
              predRunMode={predRunMode}
              predDevicePref={predDevicePref}
              predForceRetrain={predForceRetrain}
              isRunningPrediction={isRunningPrediction}
              predCooldownSeconds={predCooldownSeconds}
              predRunTask={predRunTask}
              predRunResult={predRunResult}
              predRunError={predRunError}
              onPredRunModeChange={setPredRunMode}
              onPredDevicePrefChange={setPredDevicePref}
              onPredForceRetrainChange={setPredForceRetrain}
              onRunOneClickPrediction={() => void handleRunOneClickPrediction()}
              onCancelOneClickPrediction={() => void handleCancelOneClickPrediction()}
              onHandlePredictionErrorAction={(friendly) => {
                if (friendly.actionKind === 'retry') {
                  void handleRunOneClickPrediction();
                } else {
                  handleFriendlyAction(friendly);
                }
              }}
              onOpenUpdate={() => openUpdateForSymbols([selectedSymbol])}
              colorScheme={colorScheme}
              isIntradayMode={isIntradayTimeframe(timeframe)}
              onOpenTrainingModal={() => setTrainingModalOpen(true)}
              arenaRun={arenaRun}
              isRunningArena={isRunningArena}
              selectedModelId={selectedArenaModelId}
              onRunArena={() => void handleRunArena()}
              onSelectArenaModel={(mid, fam) => void handleSelectArenaModel(mid, fam)}
              onExportArena={(fmt) => void exportArenaReport(selectedSymbol, evalHorizon, fmt)}
            />
          </div>

          <div className="moss-bento-bottom">
            <WatchlistSignalCard
              selectedSymbol={selectedSymbol}
              watchlistItems={watchlist}
              securities={securities}
              quote={quote}
              latestIndicator={latestIndicator}
              colorScheme={colorScheme}
              onSelectSymbol={setSelectedSymbol}
              onRemoveWatchlistItem={(sym) => void handleRemoveWatchlist(sym)}
              onUpdateWatchlistBatch={() =>
                openUpdateForSymbols(watchlist.map((item) => item.symbol))
              }
            />

            <div className="moss-card moss-dock-card">
              <InsightDock
                quote={quote}
                security={security}
                breadth={breadth}
                sectors={sectors}
                relative={relative}
                latestIndicator={latestIndicator}
                colorScheme={colorScheme}
                qualityStatus={qualityStatus}
                isCached={isCached}
                dataOrigin={dataOrigin}
                sourceInterface={sourceInterface}
                totalBars={bars.length}
                activeTab={dockTab}
                onTabChange={setDockTab}
              />
            </div>
          </div>
        </main>
        )}

        <footer className="statusbar">
          <div className="statusbar__group ml-auto">
            <span className="hidden md:inline">
              {t('app.syncLabel', { time: lastLoadedAt ? fmtClock(lastLoadedAt) : '—' })}
            </span>
            <span className="statusbar__sep hidden md:inline" />
            <span>
              {display.width}×{display.height}
            </span>
            <span className="statusbar__sep" />
            <span>DPR {display.dpr.toFixed(2)}</span>
            <span className="statusbar__sep" />
            <span className={pageRatio > 1.5 ? 'text-market-red' : undefined}>
              {t('app.pageViewportRatio', { ratio: pageRatio.toFixed(2) })}
            </span>
          </div>
        </footer>
      </div>

      <DataUpdateDialog
        isOpen={updateOpen}
        onClose={() => {
          setUpdateOpen(false);
          setUpdatePrefill(null);
        }}
        currentSymbol={selectedSymbol}
        initialSymbols={updatePrefill}
        securities={securities}
        watchlist={watchlist}
        onTaskCreated={(taskId) => {
          setActiveTaskId(taskId);
          setDrawerOpen(true);
        }}
        onCatalogUpdated={setSecurities}
        onOpenProviders={() => setProvidersOpen(true)}
        onOpenMonitor={() => setDrawerOpen(true)}
        activeTaskCount={activeTaskCount}
      />

      <TaskDrawer
        isOpen={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        activeTaskId={activeTaskId}
        onSelectTaskId={setActiveTaskId}
        onTaskCompleted={onTaskCompleted}
      />

      <ProviderSettingsDialog
        isOpen={providersOpen}
        onClose={() => setProvidersOpen(false)}
      />

      <SystemStatusModal
        isOpen={statusModalOpen}
        onClose={() => setStatusModalOpen(false)}
        health={health}
        onHealthUpdate={setHealth}
        onOpenProviders={() => setProvidersOpen(true)}
        onOpenUpdate={() => openUpdateForSymbols()}
        onIndicesConfigChanged={() => void loadIndices()}
      />

      <ModelTrainingModal
        isOpen={trainingModalOpen}
        onClose={() => setTrainingModalOpen(false)}
        symbol={selectedSymbol}
        totalBars={bars.length}
        onModelsUpdated={() => {
          invalidatePredictionCache(selectedSymbol);
          forcePredRefreshRef.current = true;
          void loadPrediction(true);
        }}
        onArenaCompleted={() => {
          void fetchArenaLeaderboard(selectedSymbol, evalHorizon).then((res) => {
            if (res) {
              setArenaRun(res);
              setSelectedArenaModelId(res.champion_model_id);
            }
          });
        }}
      />
    </div>
  );
};

export default App;
