import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  cancelPredictionTask,
  compareModelsEvaluation,
  fetchArenaLeaderboard,
  fetchForecast,
  fetchPredictionTask,
  invalidatePredictionCache,
  runMlArena,
  runPrediction,
  subscribeMlTaskEvents,
  subscribePredictionTaskEvents,
} from '../api';
import { isIntradayTimeframe } from '../components/ChartWorkspace';
import type { Locale, TranslationKey } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { isPredictionValidForView } from '../lib/predictionGuard';
import { createRequestGuard } from '../lib/requestGuard';
import type {
  ArenaRunRecord,
  EvaluationRunRecord,
  ModelEvaluationSummary,
  PredictionDevicePreference,
  PredictionExecutionMode,
  PredictionResult,
  PredictionRunResultPayload,
  PredictionTaskInfo,
  Timeframe,
} from '../types';
import type { BarsForSymbolState } from './useMarketWorkspace';

export interface UsePredictionWorkbenchOptions {
  selectedSymbol: string;
  timeframe: Timeframe;
  barsForSymbol: BarsForSymbolState;
  locale: Locale;
  t: (key: TranslationKey, vars?: Record<string, string | number>) => string;
}

export interface UsePredictionWorkbenchResult {
  prediction: PredictionResult | null;
  walkForward: ModelEvaluationSummary | null;
  evaluationRun: EvaluationRunRecord | null;
  arenaRun: ArenaRunRecord | null;
  isRunningArena: boolean;
  selectedArenaModelId: string | null;
  evalHorizon: number;
  setEvalHorizon: (horizon: number) => void;
  evalModel: string;
  setEvalModel: (model: string) => void;
  isComparingModels: boolean;
  predRunMode: PredictionExecutionMode;
  setPredRunMode: (mode: PredictionExecutionMode) => void;
  predDevicePref: PredictionDevicePreference;
  setPredDevicePref: (pref: PredictionDevicePreference) => void;
  predForceRetrain: boolean;
  setPredForceRetrain: (force: boolean) => void;
  isRunningPrediction: boolean;
  predRunTask: PredictionTaskInfo | null;
  predRunResult: PredictionRunResultPayload | null;
  predRunError: FriendlyError | null;
  predCooldownSeconds: number;
  loadPrediction: (forceRefresh?: boolean, signal?: AbortSignal) => Promise<void>;
  invalidateAndReloadPrediction: () => void;
  refreshArenaLeaderboard: () => void;
  runFairComparison: () => Promise<void>;
  handleRunArena: () => Promise<void>;
  handleSelectArenaModel: (modelId: string, family: string) => Promise<void>;
  handleRunOneClickPrediction: () => Promise<void>;
  handleCancelOneClickPrediction: () => Promise<void>;
}

/**
 * Manages forecast loading, fair model comparison, Walk-Forward Arena polling,
 * one-click prediction state machine, cooldown timer, and full timer cleanup.
 */
export function usePredictionWorkbench({
  selectedSymbol,
  timeframe,
  barsForSymbol,
  locale,
  t,
}: UsePredictionWorkbenchOptions): UsePredictionWorkbenchResult {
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

  const mountedRef = useRef(true);
  const predTaskRunIdRef = useRef(0);
  const arenaRunIdRef = useRef(0);
  const forecastGuardRef = useRef(createRequestGuard());
  const arenaFetchGuardRef = useRef(createRequestGuard());
  const compareGuardRef = useRef(createRequestGuard());
  const forcePredRefreshRef = useRef(false);
  const activeTimersRef = useRef<Set<number>>(new Set());
  const arenaUnsubRef = useRef<(() => void) | null>(null);
  const predUnsubsBySymbolRef = useRef<Map<string, () => void>>(new Map());
  const predTasksBySymbolRef = useRef<Map<string, PredictionTaskInfo>>(new Map());
  const selectedSymbolRef = useRef(selectedSymbol);
  selectedSymbolRef.current = selectedSymbol;
  const evalHorizonRef = useRef(evalHorizon);
  evalHorizonRef.current = evalHorizon;
  const evalModelRef = useRef(evalModel);
  evalModelRef.current = evalModel;

  const clearTrackedTimers = useCallback(() => {
    for (const timerId of activeTimersRef.current) {
      window.clearTimeout(timerId);
    }
    activeTimersRef.current.clear();
    if (arenaUnsubRef.current) {
      arenaUnsubRef.current();
      arenaUnsubRef.current = null;
    }
  }, []);

  const sleepTracked = useCallback((ms: number): Promise<void> => {
    return new Promise((resolve) => {
      const timerId = window.setTimeout(() => {
        activeTimersRef.current.delete(timerId);
        resolve();
      }, ms);
      activeTimersRef.current.add(timerId);
    });
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      predTaskRunIdRef.current += 1;
      arenaRunIdRef.current += 1;
      forecastGuardRef.current.abort();
      arenaFetchGuardRef.current.abort();
      compareGuardRef.current.abort();
      clearTrackedTimers();
      for (const unsub of predUnsubsBySymbolRef.current.values()) unsub();
      predUnsubsBySymbolRef.current.clear();
    };
  }, [clearTrackedTimers]);

  const loadPrediction = useCallback(
    async (forceRefresh: boolean = false, signal?: AbortSignal) => {
      const reqSymbol = selectedSymbol;
      const reqHorizon = evalHorizon;
      const reqModel = evalModel;
      const reqKey = `${reqSymbol}:${reqHorizon}:${reqModel}`;
      if (isIntradayTimeframe(timeframe)) {
        // Daily forecast stays anchored to daily OHLCV; clear only if from another symbol/horizon.
        forecastGuardRef.current.abort();
        setPrediction((prev) =>
          prev &&
          (prev.symbol.toUpperCase() !== reqSymbol.toUpperCase() || prev.horizon !== reqHorizon)
            ? null
            : prev,
        );
        return;
      }
      if (!barsForSymbol.ready || barsForSymbol.symbol !== reqSymbol) {
        forecastGuardRef.current.abort();
        setPrediction((prev) =>
          prev && prev.symbol.toUpperCase() !== reqSymbol.toUpperCase() ? null : prev,
        );
        return;
      }
      if (barsForSymbol.count < 95) {
        forecastGuardRef.current.abort();
        setPrediction(null);
        setWalkForward(null);
        return;
      }
      const ticket = forecastGuardRef.current.next(reqKey);
      const isStillCurrent = () =>
        mountedRef.current &&
        !signal?.aborted &&
        forecastGuardRef.current.isCurrent(ticket.token, reqKey) &&
        selectedSymbolRef.current === reqSymbol &&
        evalHorizonRef.current === reqHorizon;

      const onExternalAbort = () => ticket.signal.aborted || forecastGuardRef.current.abort();
      if (signal) {
        if (signal.aborted) {
          forecastGuardRef.current.abort();
          return;
        }
        signal.addEventListener('abort', onExternalAbort, { once: true });
      }
      try {
        const predRes = await fetchForecast(reqSymbol, reqHorizon, reqModel, false, {
          forceRefresh,
          signal: ticket.signal,
          timeframe: '1d',
          scope: 'per_symbol',
          thresholdMode: 'horizon_scaled',
        });
        if (!isStillCurrent()) return;
        if (
          predRes &&
          !isPredictionValidForView(predRes, { symbol: reqSymbol, horizon: reqHorizon })
        ) {
          setPrediction(null);
          return;
        }
        setPrediction(predRes);
        setWalkForward(null);
      } catch (err) {
        if ((err as { name?: string } | null)?.name === 'AbortError' || signal?.aborted) return;
        if (!isStillCurrent()) return;
        setPredRunError(parseApiError(err, locale));
        setPrediction(null);
      } finally {
        if (signal) {
          signal.removeEventListener('abort', onExternalAbort);
        }
      }
    },
    [selectedSymbol, evalHorizon, evalModel, barsForSymbol, timeframe, locale],
  );

  useEffect(() => {
    const controller = new AbortController();
    const force = forcePredRefreshRef.current;
    forcePredRefreshRef.current = false;
    void loadPrediction(force, controller.signal);
    return () => {
      controller.abort();
    };
  }, [loadPrediction]);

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

  useEffect(() => {
    arenaRunIdRef.current += 1;
    forecastGuardRef.current.abort();
    compareGuardRef.current.abort();
    clearTrackedTimers();
    setIsRunningArena(false);
    setEvaluationRun(null);
    setSelectedArenaModelId(null);
    setPredRunResult(null);
    setPredRunError(null);
    setPrediction((prev) =>
      prev &&
      (prev.symbol.toUpperCase() !== selectedSymbol.toUpperCase() || prev.horizon !== evalHorizon)
        ? null
        : prev,
    );
    // Keep background prediction task tracking alive across symbol switches (B-1)
    const activeSymTask = predTasksBySymbolRef.current.get(selectedSymbol.toUpperCase()) ?? null;
    setPredRunTask(activeSymTask);
    setIsRunningPrediction(
      Boolean(
        activeSymTask &&
          (activeSymTask.status === 'pending' ||
            activeSymTask.status === 'running' ||
            activeSymTask.worker_active),
      ),
    );

    const lbKey = `${selectedSymbol}:${evalHorizon}`;
    const lbTicket = arenaFetchGuardRef.current.next(lbKey);
    void fetchArenaLeaderboard(selectedSymbol, evalHorizon, lbTicket.signal)
      .then((res) => {
        if (mountedRef.current && arenaFetchGuardRef.current.isCurrent(lbTicket.token, lbKey)) {
          setArenaRun(res);
        }
      })
      .catch((err) => {
        if ((err as { name?: string } | null)?.name === 'AbortError') return;
        if (mountedRef.current && arenaFetchGuardRef.current.isCurrent(lbTicket.token, lbKey)) {
          setArenaRun(null);
        }
      });
    return () => {
      arenaFetchGuardRef.current.abort();
    };
  }, [selectedSymbol, evalHorizon, clearTrackedTimers]);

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
    const reqKey = `${selectedSymbol}:${evalHorizon}`;
    const ticket = compareGuardRef.current.next(reqKey);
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
      if (mountedRef.current && compareGuardRef.current.isCurrent(ticket.token, reqKey)) {
        setEvaluationRun(res);
      }
    } finally {
      if (mountedRef.current && compareGuardRef.current.isCurrent(ticket.token, reqKey)) {
        setIsComparingModels(false);
      }
    }
  }, [selectedSymbol, evalHorizon, predCooldownSeconds, t]);

  const handleRunArena = useCallback(async () => {
    if (isRunningArena || barsForSymbol.count < 95) return;
    if (arenaUnsubRef.current) {
      arenaUnsubRef.current();
      arenaUnsubRef.current = null;
    }
    const arenaTicket = ++arenaRunIdRef.current;
    setIsRunningArena(true);
    setPredRunError(null);
    try {
      const task = await runMlArena({
        symbol: selectedSymbol,
        horizon: evalHorizon,
        set_champion_default: true,
      });
      if (!mountedRef.current || arenaTicket !== arenaRunIdRef.current) return;

      arenaUnsubRef.current = subscribeMlTaskEvents(
        task.task_id,
        (cur) => {
          if (!mountedRef.current || arenaTicket !== arenaRunIdRef.current) return;
          if (cur.status === 'completed') {
            arenaUnsubRef.current?.();
            arenaUnsubRef.current = null;
            void fetchArenaLeaderboard(selectedSymbol, evalHorizon)
              .then((lb) => {
                if (!mountedRef.current || arenaTicket !== arenaRunIdRef.current) return;
                setArenaRun(lb);
                if (lb?.champion_model_id) {
                  setSelectedArenaModelId(lb.champion_model_id);
                }
                invalidatePredictionCache(selectedSymbol);
                forcePredRefreshRef.current = true;
                void loadPrediction(true);
              })
              .catch((err) => {
                if (mountedRef.current && arenaTicket === arenaRunIdRef.current) {
                  setPredRunError(parseApiError(err, locale));
                }
              })
              .finally(() => {
                if (mountedRef.current && arenaTicket === arenaRunIdRef.current) {
                  setIsRunningArena(false);
                }
              });
          } else if (cur.status === 'failed' || cur.status === 'cancelled') {
            arenaUnsubRef.current?.();
            arenaUnsubRef.current = null;
            if (cur.error) setPredRunError(parseApiError(new Error(cur.error), locale));
            setIsRunningArena(false);
          }
        },
        (err) => {
          if (!mountedRef.current || arenaTicket !== arenaRunIdRef.current) return;
          arenaUnsubRef.current?.();
          arenaUnsubRef.current = null;
          setPredRunError(parseApiError(err, locale));
          setIsRunningArena(false);
        },
      );
    } catch (err) {
      if (mountedRef.current && arenaTicket === arenaRunIdRef.current) {
        setPredRunError(parseApiError(err, locale));
        setIsRunningArena(false);
      }
    }
  }, [
    barsForSymbol.count,
    evalHorizon,
    isRunningArena,
    loadPrediction,
    locale,
    selectedSymbol,
  ]);

  const handleSelectArenaModel = useCallback(
    async (modelId: string, family: string) => {
      const reqSymbol = selectedSymbol;
      const reqHorizon = evalHorizon;
      const reqModel = evalModel;
      const reqKey = `${reqSymbol}:${reqHorizon}:arena:${modelId}`;
      const ticket = forecastGuardRef.current.next(reqKey);
      const isStillCurrent = () =>
        mountedRef.current &&
        forecastGuardRef.current.isCurrent(ticket.token, reqKey) &&
        selectedSymbolRef.current === reqSymbol &&
        evalHorizonRef.current === reqHorizon;

      setSelectedArenaModelId(modelId);
      setPredRunError(null);
      try {
        const pred = await fetchForecast(reqSymbol, reqHorizon, reqModel, false, {
          forceRefresh: true,
          signal: ticket.signal,
          timeframe: '1d',
          scope: 'per_symbol',
          thresholdMode: 'horizon_scaled',
          modelId,
          modelFamily: family,
        });
        if (!isStillCurrent()) return;
        if (
          pred &&
          pred.symbol.toUpperCase() === reqSymbol.toUpperCase() &&
          pred.horizon === reqHorizon
        ) {
          setPrediction(pred);
          if (pred.fallback_used && pred.active_model_id) {
            setSelectedArenaModelId(pred.active_model_id);
          }
        }
      } catch (err) {
        if ((err as { name?: string } | null)?.name === 'AbortError') return;
        if (isStillCurrent()) {
          setPredRunError(parseApiError(err, locale));
        }
      }
    },
    [evalHorizon, evalModel, locale, selectedSymbol],
  );

  const handleCancelOneClickPrediction = useCallback(async () => {
    const taskId = predRunTask?.task_id;
    if (!taskId) return;
    predTaskRunIdRef.current += 1;
    try {
      const updated = await cancelPredictionTask(taskId);
      if (mountedRef.current) {
        setPredRunTask(updated);
        setIsRunningPrediction(false);
      }
    } catch (err) {
      if (mountedRef.current) {
        setPredRunError(parseApiError(err, locale));
      }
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
    const targetSym = selectedSymbol.toUpperCase();
    const targetHorizon = evalHorizon;
    setIsRunningPrediction(true);
    setPredRunError(null);
    setPredRunTask(null);

    try {
      const res = await runPrediction({
        symbol: selectedSymbol,
        timeframe: '1d',
        horizon: targetHorizon,
        mode: predRunMode,
        model_name: evalModel,
        force_retrain: predForceRetrain,
        device_preference: predDevicePref,
        allow_synthetic: false,
      });
      if (!mountedRef.current || runTicket !== predTaskRunIdRef.current) return;

      if (res.execution_path === 'fast_inference' && res.primary_prediction) {
        const isCurrentContext =
          selectedSymbolRef.current.toUpperCase() === targetSym &&
          evalHorizonRef.current === targetHorizon;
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
        if (isCurrentContext) {
          forecastGuardRef.current.abort();
          setPredRunResult(fastPayload);
          setPrediction(fastPayload.primary_prediction);
          setPredCooldownSeconds(1);
          setIsRunningPrediction(false);
        }
        return;
      }

      if (res.task) {
        const targetTaskId = res.task.task_id;
        predTasksBySymbolRef.current.set(targetSym, res.task);
        setPredRunTask(res.task);
        predUnsubsBySymbolRef.current.get(targetSym)?.();

        const handlePredSnap = (info: PredictionTaskInfo) => {
          if (!mountedRef.current) return;
          const isCurrent =
            selectedSymbolRef.current.toUpperCase() === targetSym &&
            evalHorizonRef.current === targetHorizon;
          if (info.status === 'completed' && info.result) {
            predTasksBySymbolRef.current.delete(targetSym);
            predUnsubsBySymbolRef.current.get(targetSym)?.();
            predUnsubsBySymbolRef.current.delete(targetSym);
            invalidatePredictionCache(targetSym);
            if (isCurrent && info.result.primary_prediction?.horizon === targetHorizon) {
              forecastGuardRef.current.abort();
              const donePayload: PredictionRunResultPayload = {
                ...info.result,
                device_notice: info.result.device_notice ?? res.device_notice,
              };
              setPredRunTask(info);
              setPredRunResult(donePayload);
              setPrediction(donePayload.primary_prediction);
              setPredCooldownSeconds(1);
              setIsRunningPrediction(false);
            }
            return;
          }
          if (info.status === 'failed' || info.status === 'timeout') {
            predTasksBySymbolRef.current.delete(targetSym);
            predUnsubsBySymbolRef.current.get(targetSym)?.();
            predUnsubsBySymbolRef.current.delete(targetSym);
            if (isCurrent) {
              setPredRunTask(info);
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
            }
            return;
          }
          if (info.status === 'cancel_requested' && !info.worker_active) {
            predTasksBySymbolRef.current.delete(targetSym);
            predUnsubsBySymbolRef.current.get(targetSym)?.();
            predUnsubsBySymbolRef.current.delete(targetSym);
            if (isCurrent) {
              setPredRunTask(info);
              setIsRunningPrediction(false);
            }
            return;
          }
          predTasksBySymbolRef.current.set(targetSym, info);
          if (isCurrent) setPredRunTask(info);
        };

        const unsub = subscribePredictionTaskEvents(targetTaskId, handlePredSnap, () => {
          void fetchPredictionTask(targetTaskId)
            .then(handlePredSnap)
            .catch(() => {
              predUnsubsBySymbolRef.current.delete(targetSym);
              if (mountedRef.current && selectedSymbolRef.current.toUpperCase() === targetSym) {
                setIsRunningPrediction(false);
              }
            });
        });
        predUnsubsBySymbolRef.current.set(targetSym, unsub);
      } else {
        setIsRunningPrediction(false);
      }
    } catch (err) {
      if (!mountedRef.current || runTicket !== predTaskRunIdRef.current) return;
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
    sleepTracked,
  ]);

  const invalidateAndReloadPrediction = useCallback(() => {
    invalidatePredictionCache(selectedSymbol);
    forcePredRefreshRef.current = true;
    void loadPrediction(true);
  }, [selectedSymbol, loadPrediction]);

  const refreshArenaLeaderboard = useCallback(() => {
    const lbKey = `${selectedSymbol}:${evalHorizon}`;
    const lbTicket = arenaFetchGuardRef.current.next(lbKey);
    void fetchArenaLeaderboard(selectedSymbol, evalHorizon, lbTicket.signal)
      .then((res) => {
        if (
          mountedRef.current &&
          arenaFetchGuardRef.current.isCurrent(lbTicket.token, lbKey) &&
          res
        ) {
          setArenaRun(res);
          setSelectedArenaModelId(res.champion_model_id);
        }
      })
      .catch(() => {
        /* ignore silent leaderboard refresh failure */
      });
  }, [selectedSymbol, evalHorizon]);

  return useMemo(
    () => ({
      prediction,
      walkForward,
      evaluationRun,
      arenaRun,
      isRunningArena,
      selectedArenaModelId,
      evalHorizon,
      setEvalHorizon,
      evalModel,
      setEvalModel,
      isComparingModels,
      predRunMode,
      setPredRunMode,
      predDevicePref,
      setPredDevicePref,
      predForceRetrain,
      setPredForceRetrain,
      isRunningPrediction,
      predRunTask,
      predRunResult,
      predRunError,
      predCooldownSeconds,
      loadPrediction,
      invalidateAndReloadPrediction,
      refreshArenaLeaderboard,
      runFairComparison,
      handleRunArena,
      handleSelectArenaModel,
      handleRunOneClickPrediction,
      handleCancelOneClickPrediction,
    }),
    [
      prediction,
      walkForward,
      evaluationRun,
      arenaRun,
      isRunningArena,
      selectedArenaModelId,
      evalHorizon,
      evalModel,
      isComparingModels,
      predRunMode,
      predDevicePref,
      predForceRetrain,
      isRunningPrediction,
      predRunTask,
      predRunResult,
      predRunError,
      predCooldownSeconds,
      loadPrediction,
      invalidateAndReloadPrediction,
      refreshArenaLeaderboard,
      runFairComparison,
      handleRunArena,
      handleSelectArenaModel,
      handleRunOneClickPrediction,
      handleCancelOneClickPrediction,
    ],
  );
}
