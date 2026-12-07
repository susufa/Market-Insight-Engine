import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  Play,
  RefreshCw,
  ShieldCheck,
  Square,
  Star,
  Trash2,
  TriangleAlert,
  Trophy,
  X,
} from 'lucide-react';
import {
  cancelMlTask,
  deleteMlModel,
  fetchCustomPlugins,
  fetchMlModels,
  fetchMlStatus,
  fetchMlTask,
  runMlArena,
  scanCustomPlugins,
  setDefaultMlModel,
  trainMlModels,
} from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type {
  BuiltinModelSpec,
  CustomPluginRecord,
  CustomPluginScanResponse,
  MlModelFamily,
  MlModelRecord,
  MlStatusResponse,
  MlTrainingTaskRecord,
} from '../types';

interface ModelTrainingModalProps {
  isOpen: boolean;
  onClose: () => void;
  symbol: string;
  totalBars: number;
  onModelsUpdated?: () => void;
  onArenaCompleted?: () => void;
}

export const HORIZON_OPTIONS = [1, 5, 10, 20] as const;

const FALLBACK_BUILTIN_SPECS: BuiltinModelSpec[] = [
  { family: 'lightgbm', category: 'tree', native_available: true, fallback_family: null, serialization: 'lgbm_text_v1', statistical_baseline: false },
  { family: 'xgboost', category: 'tree', native_available: true, fallback_family: null, serialization: 'xgb_json_v1', statistical_baseline: false },
  { family: 'hist_gbm', category: 'tree', native_available: true, fallback_family: null, serialization: 'hist_gbm_json_v1', statistical_baseline: false },
  { family: 'catboost', category: 'tree', native_available: false, fallback_family: 'hist_gbm', serialization: 'hist_gbm_json_v1', statistical_baseline: false },
  { family: 'ridge', category: 'linear', native_available: true, fallback_family: null, serialization: 'json_params_v1', statistical_baseline: false },
  { family: 'elasticnet_vol', category: 'linear', native_available: true, fallback_family: null, serialization: 'json_params_v1', statistical_baseline: false },
  { family: 'ets_arima', category: 'statistical', native_available: true, fallback_family: null, serialization: 'json_params_v1', statistical_baseline: true },
  { family: 'ensemble_quant_model', category: 'ensemble', native_available: true, fallback_family: null, serialization: 'ensemble_json_v1', statistical_baseline: false },
];

const FAMILY_DISPLAY: Record<string, string> = {
  lightgbm: 'LightGBM',
  lgbm: 'LightGBM',
  xgboost: 'XGBoost',
  hist_gbm: 'HistGBM',
  catboost: 'CatBoost',
  ridge: 'Ridge',
  elasticnet_vol: 'ElasticNet-Vol',
  ets_arima: 'ETS/ARIMA',
  ensemble_quant_model: 'Ensemble',
};

const DEFAULT_ARENA_PICK: MlModelFamily[] = [
  'lightgbm',
  'xgboost',
  'hist_gbm',
  'ridge',
  'elasticnet_vol',
  'ets_arima',
  'ensemble_quant_model',
];

const TRAIN_STAGE_DEFS: Array<{ id: string; labelKey: TranslationKey }> = [
  { id: 'feature_build', labelKey: 'train.stageFeatureBuild' },
  { id: 'walk_forward_split', labelKey: 'train.stageWalkForward' },
  { id: 'model_fit', labelKey: 'train.stageModelFit' },
  { id: 'oos_calibration', labelKey: 'train.stageCalibration' },
  { id: 'persist_and_register', labelKey: 'train.stageRegister' },
];

function extractNumMetric(metrics: MlModelRecord['metrics_json'], key: string): number | null {
  if (!metrics || typeof metrics !== 'object') return null;
  const val = (metrics as Record<string, unknown>)[key];
  return typeof val === 'number' && Number.isFinite(val) ? val : null;
}

function resolveStageStatus(
  activeStage: string | null | undefined,
  taskStatus: MlTrainingTaskRecord['status'] | undefined,
  idx: number,
): 'pending' | 'active' | 'done' {
  if (taskStatus === 'completed') return 'done';
  if (!activeStage) return 'pending';
  if (activeStage.startsWith('arena:')) {
    return idx <= 2 ? (idx < 2 ? 'done' : 'active') : 'pending';
  }
  const activeIdx = TRAIN_STAGE_DEFS.findIndex((s) => s.id === activeStage);
  if (activeIdx < 0) return idx === 0 && taskStatus === 'running' ? 'active' : 'pending';
  if (idx < activeIdx) return 'done';
  if (idx === activeIdx) return 'active';
  return 'pending';
}

export const ModelTrainingModal: React.FC<ModelTrainingModalProps> = ({
  isOpen,
  onClose,
  symbol,
  totalBars,
  onModelsUpdated,
  onArenaCompleted,
}) => {
  const { locale, t } = useI18n();
  useModalBehavior(isOpen, onClose);

  const [mode, setMode] = useState<'single' | 'arena'>('single');
  const [mlStatus, setMlStatus] = useState<MlStatusResponse | null>(null);
  const [models, setModels] = useState<MlModelRecord[]>([]);
  const [showAllSymbols, setShowAllSymbols] = useState(false);
  const [loading, setLoading] = useState(false);
  const [modelFamily, setModelFamily] = useState<MlModelFamily>('lightgbm');
  const [selectedHorizons, setSelectedHorizons] = useState<number[]>([1, 5, 20]);
  const [arenaFamilies, setArenaFamilies] = useState<MlModelFamily[]>(DEFAULT_ARENA_PICK);
  const [arenaHorizon, setArenaHorizon] = useState<number>(5);
  const [pluginScan, setPluginScan] = useState<CustomPluginScanResponse | null>(null);
  const [scanningPlugins, setScanningPlugins] = useState(false);
  const [activeTask, setActiveTask] = useState<MlTrainingTaskRecord | null>(null);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<FriendlyError | null>(null);

  const pollTimerRef = useRef<number | null>(null);
  const mountedRef = useRef(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (pollTimerRef.current !== null) {
        window.clearTimeout(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, []);

  const builtinSpecs = useMemo(
    () =>
      mlStatus?.builtin_models && mlStatus.builtin_models.length > 0
        ? mlStatus.builtin_models
        : FALLBACK_BUILTIN_SPECS,
    [mlStatus],
  );

  const loadData = useCallback(async () => {
    setLoading(true);
    try {
      const [statusRes, listRes, pluginRes] = await Promise.all([
        fetchMlStatus(),
        fetchMlModels(showAllSymbols ? undefined : { symbol }),
        fetchCustomPlugins().catch(() => null),
      ]);
      if (!mountedRef.current) return;
      if (statusRes) setMlStatus(statusRes);
      setModels(listRes);
      if (pluginRes) setPluginScan(pluginRes);
    } catch (err) {
      if (!mountedRef.current) return;
      setError(parseApiError(err, locale));
    } finally {
      if (mountedRef.current) setLoading(false);
    }
  }, [locale, showAllSymbols, symbol]);

  const handleScanPlugins = async () => {
    if (scanningPlugins) return;
    setScanningPlugins(true);
    setError(null);
    try {
      const scanRes = await scanCustomPlugins();
      if (mountedRef.current) setPluginScan(scanRes);
    } catch (err) {
      if (mountedRef.current) setError(parseApiError(err, locale));
    } finally {
      if (mountedRef.current) setScanningPlugins(false);
    }
  };

  useEffect(() => {
    if (!isOpen) {
      setConfirmDeleteId(null);
      setNotice(null);
      setError(null);
      return;
    }
    void loadData();
  }, [isOpen, loadData]);

  const pollTask = useCallback(
    async (taskId: string) => {
      try {
        const snap = await fetchMlTask(taskId);
        if (!mountedRef.current) return;
        setActiveTask(snap);
        if (snap.status === 'queued' || snap.status === 'running') {
          pollTimerRef.current = window.setTimeout(() => {
            void pollTask(taskId);
          }, 350);
          return;
        }
        if (snap.status === 'completed') {
          if (snap.model_family === 'arena') {
            setNotice(
              t('train.arenaCompletedNotice', {
                symbol: snap.symbol,
                horizon: snap.horizons[0] ?? 5,
              }),
            );
            await loadData();
            onModelsUpdated?.();
            onArenaCompleted?.();
          } else {
            setNotice(t('train.completedNotice', { symbol: snap.symbol }));
            await loadData();
            onModelsUpdated?.();
          }
        } else if (snap.status === 'cancelled') {
          setNotice(t('train.cancelledNotice'));
        } else if (snap.status === 'failed') {
          setError(parseApiError(new Error(snap.error || 'Training failed'), locale));
        }
      } catch (err) {
        if (!mountedRef.current) return;
        setError(parseApiError(err, locale));
      }
    },
    [loadData, locale, onArenaCompleted, onModelsUpdated, t],
  );

  const isTaskRunning =
    activeTask?.status === 'queued' || activeTask?.status === 'running';
  const insufficientBars = totalBars < 95;
  const hasExistingForSymbol = useMemo(
    () => models.some((m) => (m.symbol || '').toUpperCase() === symbol.toUpperCase()),
    [models, symbol],
  );

  const toggleHorizon = (h: number) => {
    setSelectedHorizons((prev) => {
      if (prev.includes(h)) {
        return prev.length > 1 ? prev.filter((x) => x !== h) : prev;
      }
      return [...prev, h].sort((a, b) => a - b);
    });
  };

  const toggleArenaFamily = (fam: MlModelFamily) => {
    setArenaFamilies((prev) => {
      if (prev.includes(fam)) {
        return prev.length > 2 ? prev.filter((x) => x !== fam) : prev;
      }
      return [...prev, fam];
    });
  };

  const handleStart = async () => {
    if (insufficientBars || isTaskRunning) return;
    setError(null);
    setNotice(null);
    try {
      const task =
        mode === 'arena'
          ? await runMlArena({
              symbol,
              horizon: arenaHorizon,
              families: arenaFamilies,
              set_champion_default: true,
            })
          : await trainMlModels({
              symbol,
              horizons: selectedHorizons,
              model_family: modelFamily,
              set_as_default: true,
            });
      setActiveTask(task);
      pollTimerRef.current = window.setTimeout(() => {
        void pollTask(task.task_id);
      }, 300);
    } catch (err) {
      setError(parseApiError(err, locale));
    }
  };

  const handleCancelTraining = async () => {
    if (!activeTask || !isTaskRunning) return;
    setBusyActionId(activeTask.task_id);
    try {
      const cancelled = await cancelMlTask(activeTask.task_id);
      setActiveTask(cancelled);
      setNotice(t('train.cancelledNotice'));
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyActionId(null);
    }
  };

  const handleSetDefault = async (modelId: string) => {
    setBusyActionId(modelId);
    setError(null);
    setNotice(null);
    try {
      await setDefaultMlModel(modelId);
      setNotice(t('train.defaultUpdatedNotice'));
      await loadData();
      onModelsUpdated?.();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyActionId(null);
    }
  };

  const handleDeleteModel = async (modelId: string) => {
    setBusyActionId(modelId);
    setError(null);
    setNotice(null);
    try {
      await deleteMlModel(modelId);
      setConfirmDeleteId(null);
      setNotice(t('train.deletedNotice'));
      await loadData();
      onModelsUpdated?.();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyActionId(null);
    }
  };

  if (!isOpen) return null;

  return (
    <div
      className="scrim"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="dialog max-w-[820px]"
        role="dialog"
        aria-modal="true"
        aria-labelledby="model-training-modal-title"
        data-testid="model-training-modal"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="dialog__head">
          <div className="flex flex-col gap-1">
            <span className="eyebrow">{t('train.eyebrow')}</span>
            <h2
              id="model-training-modal-title"
              className="display text-[1.05rem] text-warm-900"
            >
              {t('train.title', { symbol })}
            </h2>
          </div>
          <div className="flex items-center gap-2">
            <div className="seg seg--compact">
              <button
                type="button"
                data-testid="modal-mode-single"
                className="seg__item"
                data-active={mode === 'single'}
                onClick={() => setMode('single')}
                disabled={isTaskRunning}
              >
                {t('train.modeSingle')}
              </button>
              <button
                type="button"
                data-testid="modal-mode-arena"
                className="seg__item"
                data-active={mode === 'arena'}
                onClick={() => setMode('arena')}
                disabled={isTaskRunning}
              >
                {t('train.modeArena')}
              </button>
            </div>
            <button
              type="button"
              className="btn btn--ghost h-8 px-2.5 text-[0.72rem]"
              onClick={() => void loadData()}
              disabled={loading}
              aria-label={t('train.refreshBtn')}
            >
              <RefreshCw size={12} className={loading ? 'spin' : undefined} />
              <span>{t('train.refreshBtn')}</span>
            </button>
            <button
              type="button"
              className="icon-btn"
              onClick={onClose}
              aria-label={t('train.closeAria')}
            >
              <X size={15} />
            </button>
          </div>
        </div>

        <div className="dialog__body flex flex-col gap-3.5">
          {/* Schema & Data Readiness Summary Strip */}
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--hairline)] bg-[var(--surface-soft)] px-3 py-2 text-[0.74rem]">
            <div className="flex flex-wrap items-center gap-2">
              <span className="chip chip--ok">
                <ShieldCheck size={11} />
                {t('train.schemaBadge', {
                  count: mlStatus?.feature_count ?? 29,
                  version: mlStatus?.feature_schema_version ?? '0.6.5.v1',
                })}
              </span>
              <span className="chip chip--quiet num">
                {t('train.barsCountLabel', { count: totalBars })}
              </span>
            </div>
            <span className="text-[0.7rem] text-[var(--ink-muted)] num">
              {t('train.registryCountLabel', {
                count: mlStatus?.registered_models ?? models.length,
              })}
            </span>
          </div>

          {insufficientBars && (
            <div className="note" data-testid="train-insufficient-bars">
              <TriangleAlert size={14} className="shrink-0 text-market-red" />
              <span>{t('train.insufficientBarsHint', { count: totalBars })}</span>
            </div>
          )}

          {error && (
            <div
              className="rounded-lg border border-market-red/40 bg-market-red/10 px-3 py-2 text-[0.74rem] text-[var(--ink)]"
              role="alert"
            >
              <strong>{error.title}: </strong>
              <span>{error.message}</span>
            </div>
          )}

          {notice && (
            <div className="rounded-lg border border-market-green/40 bg-market-green/10 px-3 py-2 text-[0.74rem] text-[var(--ink)]">
              <span className="inline-flex items-center gap-1.5">
                <CheckCircle2 size={13} className="text-market-green" />
                {notice}
              </span>
            </div>
          )}

          {/* Launch Controls */}
          <div className="grid grid-cols-1 gap-3 rounded-lg border border-[var(--hairline)] bg-[var(--surface)] p-3 md:grid-cols-12">
            <div className="flex flex-col gap-1.5 md:col-span-6">
              <span className="eyebrow">
                {mode === 'arena' ? t('train.arenaFamiliesLabel') : t('train.familyLabel')}
              </span>
              <div className="flex flex-wrap gap-1.5">
                {builtinSpecs.map((spec) => {
                  const fam = spec.family as MlModelFamily;
                  const active =
                    mode === 'arena' ? arenaFamilies.includes(fam) : modelFamily === fam;
                  const label = FAMILY_DISPLAY[spec.family] ?? spec.family;
                  return (
                    <button
                      key={spec.family}
                      type="button"
                      data-testid={`train-family-${spec.family}`}
                      className="mode-chip h-7 px-2 text-[0.68rem]"
                      data-active={active}
                      onClick={() =>
                        mode === 'arena' ? toggleArenaFamily(fam) : setModelFamily(fam)
                      }
                      disabled={isTaskRunning}
                      title={
                        spec.fallback_family
                          ? `${label} (${t('train.fallbackTag', { target: spec.fallback_family })})`
                          : label
                      }
                    >
                      <span>{label}</span>
                      {spec.statistical_baseline && (
                        <span className="ml-1 text-[0.58rem] opacity-70">STAT</span>
                      )}
                      {!spec.native_available && spec.fallback_family && (
                        <span className="ml-1 text-[0.56rem] opacity-65">HGB</span>
                      )}
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="flex flex-col gap-1.5 md:col-span-3">
              <span className="eyebrow">{t('train.horizonsLabel')}</span>
              <div className="grid grid-cols-4 gap-1.5">
                {HORIZON_OPTIONS.map((h) => {
                  const active =
                    mode === 'arena' ? arenaHorizon === h : selectedHorizons.includes(h);
                  return (
                    <button
                      key={h}
                      type="button"
                      data-testid={`train-horizon-${h}`}
                      className="mode-chip h-8 justify-center num text-[0.72rem]"
                      data-active={active}
                      onClick={() => (mode === 'arena' ? setArenaHorizon(h) : toggleHorizon(h))}
                      disabled={isTaskRunning}
                    >
                      {h}D
                    </button>
                  );
                })}
              </div>
            </div>

            <div className="flex items-end justify-end gap-2 md:col-span-3">
              {isTaskRunning ? (
                <button
                  type="button"
                  data-testid="cancel-training-btn"
                  className="btn btn--ghost h-8 w-full justify-center border-market-red/50 text-[0.74rem] text-market-red"
                  onClick={() => void handleCancelTraining()}
                  disabled={busyActionId === activeTask?.task_id}
                >
                  <Square size={11} />
                  <span>{t('train.cancelBtn')}</span>
                </button>
              ) : (
                <button
                  type="button"
                  data-testid="start-training-btn"
                  className="btn btn--primary h-8 w-full justify-center text-[0.74rem]"
                  onClick={() => void handleStart()}
                  disabled={insufficientBars}
                >
                  {mode === 'arena' ? <Trophy size={11} /> : <Play size={11} />}
                  <span>
                    {mode === 'arena'
                      ? t('train.startArenaBtn')
                      : hasExistingForSymbol
                        ? t('train.retrainBtn')
                        : t('train.startBtn')}
                  </span>
                </button>
              )}
            </div>
          </div>

          {/* Live Progress Strip */}
          {activeTask && (
            <div
              className="flex flex-col gap-2 rounded-lg border border-[var(--hairline)] bg-[var(--surface-soft)] p-3"
              data-testid="training-progress-card"
            >
              <div className="flex items-center justify-between text-[0.72rem]">
                <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ink)]">
                  <Cpu size={12} className={isTaskRunning ? 'spin' : undefined} />
                  <span>
                    {activeTask.model_family.toUpperCase()} ·{' '}
                    {activeTask.horizons.map((h) => `${h}D`).join('/')} ·{' '}
                    {activeTask.stage} · {activeTask.status.toUpperCase()}
                  </span>
                </span>
                <span className="num font-semibold text-[var(--ink)]">
                  {activeTask.progress_pct}%
                </span>
              </div>

              <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--hairline)]">
                <div
                  className="h-full transition-all duration-200"
                  style={{
                    width: `${Math.max(4, activeTask.progress_pct)}%`,
                    backgroundColor:
                      activeTask.status === 'failed' || activeTask.status === 'cancelled'
                        ? 'var(--market-red, #ef4444)'
                        : 'var(--ink)',
                  }}
                />
              </div>

              <div className="flex flex-wrap items-center gap-1.5">
                {TRAIN_STAGE_DEFS.map((st, idx) => {
                  const stState = resolveStageStatus(activeTask.stage, activeTask.status, idx);
                  const timing = activeTask.stage_timings?.[st.id];
                  return (
                    <span
                      key={st.id}
                      className={`chip text-[0.66rem] ${
                        stState === 'done'
                          ? 'chip--ok'
                          : stState === 'active'
                            ? 'border-[var(--ink)] text-[var(--ink)]'
                            : 'chip--quiet'
                      }`}
                    >
                      {t(st.labelKey)}
                      {typeof timing === 'number' ? ` (${timing.toFixed(0)}ms)` : ''}
                    </span>
                  );
                })}
              </div>
            </div>
          )}

          {/* Custom Model Plugins (Python SDK + ONNX) */}
          <div
            className="flex flex-col gap-2 rounded-lg border border-[var(--hairline)] bg-[var(--surface)] p-3"
            data-testid="custom-plugins-section"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <span className="eyebrow">
                  {t('train.pluginsHeader', { count: pluginScan?.total_count ?? 0 })}
                </span>
                {pluginScan && pluginScan.verified_count > 0 && (
                  <span className="chip chip--ok text-[0.62rem]">
                    <ShieldCheck size={10} />
                    {pluginScan.verified_count} {t('train.pluginStatusVerified')}
                  </span>
                )}
              </div>
              <button
                type="button"
                data-testid="scan-plugins-btn"
                className="btn btn--ghost h-7 px-2.5 text-[0.68rem]"
                onClick={() => void handleScanPlugins()}
                disabled={scanningPlugins}
              >
                <RefreshCw size={11} className={scanningPlugins ? 'spin' : undefined} />
                <span>
                  {scanningPlugins ? t('train.scanningPluginsBtn') : t('train.scanPluginsBtn')}
                </span>
              </button>
            </div>

            {!pluginScan || pluginScan.plugins.length === 0 ? (
              <div className="text-[0.68rem] text-[var(--ink-muted)]">{t('train.pluginsEmpty')}</div>
            ) : (
              <div className="flex max-h-[140px] flex-col gap-1.5 overflow-auto">
                {pluginScan.plugins.map((plg: CustomPluginRecord) => {
                  const famId = `custom:${plg.plugin_id}` as MlModelFamily;
                  const isVerified = plg.audit_status === 'verified';
                  const isInArena = arenaFamilies.includes(famId);
                  const isSingleSelected = modelFamily === famId;
                  return (
                    <div
                      key={`${plg.plugin_type}-${plg.plugin_id}`}
                      data-testid={`custom-plugin-row-${plg.plugin_id}`}
                      className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--hairline)] bg-[var(--surface-soft)] px-2.5 py-1.5 text-[0.68rem]"
                    >
                      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium text-[var(--ink)]">
                            {plg.display_name}
                          </span>
                          <span className="chip chip--quiet px-1.5 py-0 text-[0.58rem]">
                            {plg.plugin_type === 'onnx_runtime'
                              ? t('train.pluginTypeOnnx')
                              : t('train.pluginTypePython')}
                          </span>
                          <span
                            data-testid={`custom-plugin-status-${plg.plugin_id}`}
                            className={
                              'chip px-1.5 py-0 text-[0.58rem] ' +
                              (isVerified
                                ? 'chip--ok'
                                : plg.audit_status === 'runtime_unavailable'
                                  ? 'chip--warn'
                                  : 'border-market-red/50 text-market-red')
                            }
                          >
                            {isVerified
                              ? t('train.pluginStatusVerified')
                              : plg.audit_status === 'runtime_unavailable'
                                ? t('train.pluginStatusRuntimeUnavailable')
                                : t('train.pluginStatusRejected')}
                          </span>
                        </div>
                        {plg.rejection_reason && (
                          <span
                            data-testid={`custom-plugin-reason-${plg.plugin_id}`}
                            className="truncate text-[0.62rem] text-market-red"
                            title={plg.rejection_reason}
                          >
                            {plg.rejection_reason}
                          </span>
                        )}
                      </div>

                      {isVerified && (
                        <div className="flex items-center gap-1">
                          <button
                            type="button"
                            data-testid={`plugin-use-single-${plg.plugin_id}`}
                            className="mode-chip h-6 px-2 text-[0.62rem]"
                            data-active={mode === 'single' && isSingleSelected}
                            onClick={() => {
                              setMode('single');
                              setModelFamily(famId);
                            }}
                            disabled={isTaskRunning}
                          >
                            {t('train.pluginUseSingleBtn')}
                          </button>
                          <button
                            type="button"
                            data-testid={`plugin-use-arena-${plg.plugin_id}`}
                            className="mode-chip h-6 px-2 text-[0.62rem]"
                            data-active={isInArena}
                            onClick={() => {
                              setMode('arena');
                              toggleArenaFamily(famId);
                            }}
                            disabled={isTaskRunning}
                          >
                            {isInArena ? t('train.pluginInArenaBtn') : t('train.pluginUseArenaBtn')}
                          </button>
                        </div>
                      )}
                    </div>
                  );
                })}
              </div>
            )}
          </div>

          {/* Model Registry Table */}
          <div className="flex flex-col gap-2">
            <div className="flex items-center justify-between">
              <span className="eyebrow">{t('train.inventoryHeader')}</span>
              <label className="flex cursor-pointer items-center gap-1.5 text-[0.7rem] text-[var(--ink-soft)]">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={showAllSymbols}
                  onChange={(e) => setShowAllSymbols(e.target.checked)}
                />
                <span>{t('train.showAllSymbols')}</span>
              </label>
            </div>

            {models.length === 0 ? (
              <div className="rounded-lg border border-dashed border-[var(--hairline)] px-4 py-6 text-center text-[0.74rem] text-[var(--ink-muted)]">
                {t('train.emptyRegistry')}
              </div>
            ) : (
              <div className="max-h-[240px] overflow-auto rounded-lg border border-[var(--hairline)]">
                <table className="w-full border-collapse text-left text-[0.72rem]">
                  <thead className="sticky top-0 bg-[var(--surface-soft)] text-[0.66rem] uppercase tracking-wide text-[var(--ink-muted)]">
                    <tr>
                      <th className="px-2.5 py-2">{t('train.colModel')}</th>
                      <th className="px-2 py-2">{t('train.colHorizon')}</th>
                      <th className="px-2 py-2">{t('train.colOos')}</th>
                      <th className="px-2 py-2">{t('train.colSha')}</th>
                      <th className="px-2.5 py-2 text-right">{t('train.colActions')}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--hairline)]">
                    {models.map((mdl) => {
                      const dirAcc = extractNumMetric(mdl.metrics_json, 'dir_acc');
                      const mae = extractNumMetric(mdl.metrics_json, 'mae');
                      const picp80 = extractNumMetric(mdl.metrics_json, 'picp_80');
                      const isConfirming = confirmDeleteId === mdl.model_id;
                      const isBusy = busyActionId === mdl.model_id;
                      return (
                        <tr
                          key={mdl.model_id}
                          data-testid={`model-row-${mdl.model_id}`}
                          className="hover:bg-[var(--surface-soft)]"
                        >
                          <td className="px-2.5 py-2">
                            <div className="flex items-center gap-1.5">
                              <span className="font-medium text-[var(--ink)]">
                                {FAMILY_DISPLAY[mdl.model_family] ?? mdl.model_family.toUpperCase()}
                              </span>
                              {showAllSymbols && mdl.symbol && (
                                <span className="chip chip--quiet num">{mdl.symbol}</span>
                              )}
                              {mdl.is_default && (
                                <span className="chip chip--ok text-[0.64rem]">
                                  <Star size={9} />
                                  {t('train.defaultBadge')}
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="px-2 py-2 num font-medium">{mdl.horizon}D</td>
                          <td className="px-2 py-2 num text-[var(--ink-soft)]">
                            {dirAcc !== null ? `Dir ${(dirAcc * 100).toFixed(1)}%` : '—'}
                            {mae !== null ? ` · MAE ${mae.toFixed(4)}` : ''}
                            {picp80 !== null ? ` · P80 ${(picp80 * 100).toFixed(0)}%` : ''}
                          </td>
                          <td className="px-2 py-2 font-mono text-[0.66rem] text-[var(--ink-muted)]">
                            {mdl.sha256 ? mdl.sha256.slice(0, 10) : '—'}
                          </td>
                          <td className="px-2.5 py-2 text-right">
                            <div className="inline-flex items-center justify-end gap-1.5">
                              {!mdl.is_default && (
                                <button
                                  type="button"
                                  data-testid={`set-default-${mdl.model_id}`}
                                  className="btn btn--ghost h-6 px-2 text-[0.66rem]"
                                  onClick={() => void handleSetDefault(mdl.model_id)}
                                  disabled={isBusy}
                                >
                                  {t('train.setDefaultBtn')}
                                </button>
                              )}
                              {isConfirming ? (
                                <>
                                  <button
                                    type="button"
                                    data-testid={`confirm-delete-${mdl.model_id}`}
                                    className="btn btn--ghost h-6 border-market-red/50 px-2 text-[0.66rem] text-market-red"
                                    onClick={() => void handleDeleteModel(mdl.model_id)}
                                    disabled={isBusy}
                                  >
                                    {t('train.confirmDeleteBtn')}
                                  </button>
                                  <button
                                    type="button"
                                    className="btn btn--ghost h-6 px-2 text-[0.66rem]"
                                    onClick={() => setConfirmDeleteId(null)}
                                    disabled={isBusy}
                                  >
                                    {t('train.cancelDeleteBtn')}
                                  </button>
                                </>
                              ) : (
                                <button
                                  type="button"
                                  data-testid={`delete-model-${mdl.model_id}`}
                                  className="btn btn--ghost h-6 px-2 text-[0.66rem] text-[var(--ink-muted)] hover:text-market-red"
                                  onClick={() => setConfirmDeleteId(mdl.model_id)}
                                  disabled={isBusy}
                                  aria-label={t('train.deleteBtn')}
                                >
                                  <Trash2 size={11} />
                                  <span>{t('train.deleteBtn')}</span>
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
            )}
          </div>
        </div>

        <div className="dialog__foot">
          <button type="button" className="btn btn--primary" onClick={onClose}>
            {t('train.doneBtn')}
          </button>
        </div>
      </div>
    </div>
  );
};
