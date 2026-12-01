import React, { useCallback, useEffect, useRef, useState } from 'react';
import { TopBar } from './components/TopBar';
import { ChartWorkspace } from './components/ChartWorkspace';
import { InsightDock } from './components/InsightDock';
import {
  LeftIconRail,
  DonutConsensusCard,
  TargetHistogramCard,
  WatchlistSignalCard,
  type DockTabId,
  type RailPageId,
} from './components/MossbeamLayout';
import { LogsPage } from './components/LogsPage';
import { DataUpdateDialog } from './components/DataUpdateDialog';
import { TaskDrawer } from './components/TaskDrawer';
import { ProviderSettingsDialog } from './components/ProviderSettingsDialog';
import { SystemStatusModal } from './components/SystemStatusModal';
import { DEMO_STARTER_SYMBOLS } from './components/OnboardingEmptyState';
import type {
  AcquisitionTaskEventSnapshot,
  AdjustType,
  BreadthReport,
  ColorScheme,
  EvaluationRunRecord,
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
  fetchHealth,
  fetchIndicators,
  fetchMarketBreadth,
  fetchPredictionTask,
  fetchQuote,
  fetchRelativePerformance,
  fetchSectors,
  fetchSecurities,
  fetchSystemLogs,
  fetchWatchlist,
  invalidatePredictionCache,
  listAcquisitionTasks,
  removeWatchlistItem,
  runPrediction,
  subscribeAcquisitionTaskEvents,
} from './api';
import { useDisplayProfile } from './hooks/useDisplay';
import { useTheme } from './hooks/useTheme';
import { parseApiError, type FriendlyError } from './lib/errorMessages';
import { fmtClock } from './lib/format';

const INDEX_DEFS: Array<{ symbol: string; label: string }> = [
  { symbol: '000001.SH', label: '上证指数' },
  { symbol: '399001.SZ', label: '深证成指' },
  { symbol: '399006.SZ', label: '创业板指' },
  { symbol: 'HSI.HK', label: '恒生指数' },
];

const COLOR_KEY = 'mie.colorScheme';

function readColorScheme(): ColorScheme {
  try {
    return localStorage.getItem(COLOR_KEY) === 'INTL' ? 'INTL' : 'CN';
  } catch {
    return 'CN';
  }
}

export const App: React.FC = () => {
  const [selectedSymbol, setSelectedSymbol] = useState('600519.SH');
  const [timeframe, setTimeframe] = useState<Timeframe>('1d');
  const [adjType, setAdjType] = useState<AdjustType>('none');
  const [colorScheme, setColorScheme] = useState<ColorScheme>(readColorScheme);

  const [securities, setSecurities] = useState<Security[]>([]);
  const [quote, setQuote] = useState<QuoteResponse | null>(null);
  const [bars, setBars] = useState<IndicatorRow[]>([]);
  const [breadth, setBreadth] = useState<BreadthReport | null>(null);
  const [sectors, setSectors] = useState<SectorSummary[]>([]);
  const [relative, setRelative] = useState<RelativePerformance | null>(null);
  const [prediction, setPrediction] = useState<PredictionResult | null>(null);
  const [walkForward, setWalkForward] = useState<ModelEvaluationSummary | null>(null);
  const [evaluationRun, setEvaluationRun] = useState<EvaluationRunRecord | null>(null);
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
  const [lastLoadedAt, setLastLoadedAt] = useState<string | null>(null);

  const [indices, setIndices] = useState<IndexQuote[]>(
    INDEX_DEFS.map((d) => ({ ...d, price: null, pct: null })),
  );
  const [health, setHealth] = useState<HealthState>('checking');

  const [updateOpen, setUpdateOpen] = useState(false);
  const [updatePrefill, setUpdatePrefill] = useState<string[] | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [providersOpen, setProvidersOpen] = useState(false);
  const [statusModalOpen, setStatusModalOpen] = useState(false);
  const [activePage, setActivePage] = useState<RailPageId>('market');
  const [dockTab, setDockTab] = useState<DockTabId>('forecast');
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

  const [pageRatio, setPageRatio] = useState(1);
  const display = useDisplayProfile();
  const { theme, toggleTheme } = useTheme();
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
    const results = await Promise.allSettled(INDEX_DEFS.map((d) => fetchQuote(d.symbol)));
    setIndices(
      INDEX_DEFS.map((def, i) => {
        const result = results[i];
        const q = result.status === 'fulfilled' ? result.value : null;
        return {
          ...def,
          price: q?.last_price ?? null,
          pct: q?.pct_change ?? null,
          asOf: q?.ts ?? null,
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
    try {
      const [quoteRes, indRes, perfRes] = await Promise.all([
        fetchQuote(selectedSymbol),
        fetchIndicators(selectedSymbol, timeframe, adjType),
        fetchRelativePerformance(selectedSymbol, '000001.SH'),
      ]);

      if (ticket !== requestId.current) return;

      setQuote(quoteRes);
      setDataOrigin(quoteRes?.data_origin ?? 'unknown');
      setSourceInterface(quoteRes?.source_interface ?? '');

      if (indRes && indRes.rows.length > 0) {
        setBars(indRes.rows);
        setIsCached(indRes.is_cached);
        setQualityStatus('PASS');
      } else {
        const fallback = await fetchBars(selectedSymbol, timeframe, adjType);
        if (ticket !== requestId.current) return;
        setBars(fallback.bars as IndicatorRow[]);
        setIsCached(fallback.is_cached);
        setQualityStatus(fallback.data_quality_status);
        if (fallback.data_origin) setDataOrigin(fallback.data_origin);
        if (fallback.source_interface) setSourceInterface(fallback.source_interface);
      }

      setRelative(perfRes);
      setLastLoadedAt(new Date().toISOString());
    } catch (err) {
      console.warn('market data load failed', err);
    } finally {
      if (ticket === requestId.current) setIsLoading(false);
    }
  }, [selectedSymbol, timeframe, adjType]);

  useEffect(() => {
    void loadMarket();
  }, [loadMarket]);

  /* ---- point-in-time prediction (single-flight; respects 3s cooldown) - */
  const loadPrediction = useCallback(
    async (forceRefresh: boolean = false, signal?: AbortSignal) => {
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
    [selectedSymbol, evalHorizon, evalModel],
  );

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
        title: '预测冷却中',
        message: `模型预测冷却中，请在 ${predCooldownSeconds} 秒后再试。`,
        hint: '预测与多模型评估共享 3 秒防连点冷却保护。',
        actionKind: 'wait_retry',
        actionLabel: '等待冷却',
        retryAfterSeconds: predCooldownSeconds,
      });
      return;
    }
    setIsComparingModels(true);
    try {
      setPredCooldownSeconds(3);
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
  }, [selectedSymbol, evalHorizon, predCooldownSeconds]);

  useEffect(() => {
    setEvaluationRun(null);
    setPredRunResult(null);
    setPredRunError(null);
  }, [selectedSymbol, evalHorizon]);

  const handleCancelOneClickPrediction = useCallback(async () => {
    const taskId = predRunTask?.task_id;
    if (!taskId) return;
    try {
      const updated = await cancelPredictionTask(taskId);
      setPredRunTask(updated);
      setIsRunningPrediction(false);
    } catch (err) {
      setPredRunError(parseApiError(err));
    }
  }, [predRunTask?.task_id]);

  const handleRunOneClickPrediction = useCallback(async () => {
    if (predCooldownSeconds > 0) {
      setPredRunError({
        code: 'RATE_LIMIT_EXCEEDED',
        title: '预测冷却中',
        message: `模型预测冷却中，请在 ${predCooldownSeconds} 秒后再试。`,
        hint: '所有预测计算接口共享 3 秒防连点冷却保护。',
        actionKind: 'wait_retry',
        actionLabel: '等待冷却',
        retryAfterSeconds: predCooldownSeconds,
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
            summary_text: '快速推理完成',
          },
          baseline_check: res.baseline_check ?? { reliability_status: 'NOT_VERIFIED' },
        };
        setPredRunResult(fastPayload);
        setPrediction(fastPayload.primary_prediction);
        setPredCooldownSeconds(3);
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
            setPredCooldownSeconds(3);
            setIsRunningPrediction(false);
            return;
          }
          if (info.status === 'failed' || info.status === 'timeout') {
            setPredRunError(
              parseApiError(
                new Error(
                  info.error ||
                    (info.status === 'timeout' ? 'PREDICTION_TIMEOUT' : '预测训练任务失败'),
                ),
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
      const friendly = parseApiError(err);
      if (friendly.code === 'RATE_LIMIT_EXCEEDED') {
        const waitSec = friendly.retryAfterSeconds ?? 3;
        setPredCooldownSeconds(waitSec);
        setPredRunError({
          ...friendly,
          message: `模型预测冷却中，请在 ${waitSec} 秒后再试。`,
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
  ]);

  useEffect(() => {
    const controller = new AbortController();
    void loadPrediction(false, controller.signal);
    return () => {
      controller.abort();
    };
  }, [loadPrediction]);

  const refreshAll = useCallback(() => {
    invalidatePredictionCache(selectedSymbol);
    void fetchSecurities(undefined, undefined, 500).then((res) => setSecurities(res.items ?? []));
    void loadMarket();
    void loadPrediction(true);
    void loadIndices();
    void probeHealth();
    void fetchMarketBreadth('CN_A').then(setBreadth);
    void fetchSectors('000001.SH').then(setSectors);
  }, [selectedSymbol, loadMarket, loadPrediction, loadIndices, probeHealth]);

  // Desktop mode (0.4.7): sync PyWebView maximize state & window focus/blur styling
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
    const onFocus = () => setIsWindowBlurred(false);

    void syncDesktopBridge();
    window.addEventListener('pywebviewready', onReady);
    window.addEventListener('blur', onBlur);
    window.addEventListener('focus', onFocus);
    return () => {
      alive = false;
      window.removeEventListener('pywebviewready', onReady);
      window.removeEventListener('blur', onBlur);
      window.removeEventListener('focus', onFocus);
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
  }, [isLoading, drawerOpen, updateOpen]);

  const onTaskCompleted = useCallback(() => {
    invalidatePredictionCache(selectedSymbol);
    void fetchSecurities(undefined, undefined, 10000).then((res) => setSecurities(res.items ?? []));
    void loadMarket();
    void loadPrediction(true);
    void loadIndices();
    void loadWatchlist();
  }, [selectedSymbol, loadMarket, loadPrediction, loadIndices, loadWatchlist]);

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
        setBannerError(parseApiError(err));
      } finally {
        setWatchlistBusy(false);
      }
    },
    [watchlist, loadWatchlist],
  );

  const handleRemoveWatchlist = useCallback(
    async (symbol: string) => {
      setWatchlistBusy(true);
      setBannerError(null);
      try {
        await removeWatchlistItem(symbol);
        await loadWatchlist();
      } catch (err) {
        setBannerError(parseApiError(err));
      } finally {
        setWatchlistBusy(false);
      }
    },
    [loadWatchlist],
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

  return (
    <div className="moss-shell">
      <LeftIconRail
        activePage={activePage}
        activeTab={dockTab}
        onSelectTab={(tab) => {
          setActivePage('market');
          setDockTab(tab);
        }}
        onOpenLogs={handleOpenLogsPage}
        unreadLogErrors={unreadLogErrors}
        health={health}
        theme={theme}
        activeTaskCount={activeTaskCount}
        onToggleTheme={toggleTheme}
        onOpenProviders={() => setProvidersOpen(true)}
        onOpenSystemStatus={() => setStatusModalOpen(true)}
        onOpenMonitor={() => setDrawerOpen(true)}
      />

      <div className="moss-main">
        <TopBar
          indices={indices}
          securities={securities}
          selectedSymbol={selectedSymbol}
          selectedSecurity={security}
          onSelectSymbol={setSelectedSymbol}
          timeframe={timeframe}
          onTimeframeChange={setTimeframe}
          adjType={adjType}
          onAdjTypeChange={setAdjType}
          colorScheme={colorScheme}
          onColorSchemeChange={setColorScheme}
          isWatchlisted={watchlist.some((item) => item.symbol === selectedSymbol)}
          watchlistBusy={watchlistBusy}
          onToggleWatchlist={(sym) => void handleToggleWatchlist(sym)}
          isRefreshing={isLoading}
          onRefresh={refreshAll}
          activeTask={activeTaskSnap}
          onOpenMonitor={() => setDrawerOpen(true)}
          onOpenUpdate={() => openUpdateForSymbols()}
          watchlistSymbols={watchlist.map((w) => w.symbol)}
          isDesktop={isDesktop}
          isWindowBlurred={isWindowBlurred}
          isWindowMaximized={isWindowMaximized}
          onCloseWindow={() => void window.pywebview?.api?.close_window?.()}
          onMinimizeWindow={() => void window.pywebview?.api?.minimize_window?.()}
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
                  关闭
                </button>
              </div>
            </div>
          </div>
        )}

        {activePage === 'logs' ? (
          <LogsPage
            onBackToMarket={() => setActivePage('market')}
          />
        ) : (
        <main className="moss-canvas">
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
              hasSecurities={securities.length > 0}
              prediction={prediction}
              quote={quote}
              security={security}
              isCached={isCached}
              dataOrigin={dataOrigin}
              onTimeframeChange={setTimeframe}
              onAdjTypeChange={setAdjType}
              onColorSchemeChange={setColorScheme}
              onOpenProviders={() => setProvidersOpen(true)}
              onQuickDemoPull={() => openUpdateForSymbols(DEMO_STARTER_SYMBOLS)}
              onCustomPull={() => openUpdateForSymbols([selectedSymbol])}
            />

            <div className="moss-kpi-stack">
              <DonutConsensusCard
                prediction={prediction}
                predRunResult={predRunResult}
                breadth={breadth}
                evalHorizon={evalHorizon}
                isRunningPrediction={isRunningPrediction}
                predCooldownSeconds={predCooldownSeconds}
                colorScheme={colorScheme}
                onRunOneClickPrediction={() => void handleRunOneClickPrediction()}
                onOpenForecastTab={() => setDockTab('forecast')}
              />

              <TargetHistogramCard
                quote={quote}
                prediction={prediction}
                bars={bars}
                latestIndicator={latestIndicator}
              />
            </div>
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
                prediction={prediction}
                walkForward={walkForward}
                evaluationRun={evaluationRun}
                evalHorizon={evalHorizon}
                evalModel={evalModel}
                isComparingModels={isComparingModels}
                onEvalHorizonChange={setEvalHorizon}
                onEvalModelChange={setEvalModel}
                onRunCompare={() => void runFairComparison()}
                activeSymbol={selectedSymbol}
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
          <div className="statusbar__group">
            <span className="flex items-center gap-1.5">
              <span className={'led ' + (health === 'live' ? 'led--live' : health === 'checking' ? 'led--warn' : 'led--off')} />
              MIE · v0.4.7
            </span>
            <span className="statusbar__sep" />
            <span className="hidden sm:inline">本地优先 · FastAPI / Polars / Parquet</span>
            <span className="statusbar__sep hidden sm:inline" />
            <span className="hidden lg:inline">
              {theme === 'dark' ? '视觉架构 · 静谧暗色 Bento' : '视觉架构 · 暖纸亮色终端'}
            </span>
          </div>

          <div className="statusbar__group">
            <span className="hidden md:inline">同步 {lastLoadedAt ? fmtClock(lastLoadedAt) : '—'}</span>
            <span className="statusbar__sep hidden md:inline" />
            <span>
              {display.width}×{display.height}
            </span>
            <span className="statusbar__sep" />
            <span>DPR {display.dpr.toFixed(2)}</span>
            <span className="statusbar__sep" />
            <span className={pageRatio > 1.5 ? 'text-market-red' : undefined}>
              页面 {pageRatio.toFixed(2)}× 视口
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
      />
    </div>
  );
};

export default App;
