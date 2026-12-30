import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  RefreshCw,
  ShieldCheck,
  X,
} from 'lucide-react';
import {
  cancelMlTask,
  deleteMlModel,
  fetchCustomPlugins,
  fetchMlModels,
  fetchMlStatus,
  pruneMlModels,
  runMlArena,
  scanCustomPlugins,
  setDefaultMlModel,
  subscribeMlTaskEvents,
  trainMlModels,
} from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { PluginSandboxList } from './PluginSandboxList';
import { ModelTrainingControls } from './ModelTrainingControls';
import { ModelTrainingRegistrySection } from './ModelTrainingRegistrySection';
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

function resolveStageStatus(
  activeStage: string | null | undefined,
  taskStatus: string | null | undefined,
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
  const { showToast } = useToast();
  const modalRef = useRef<HTMLDivElement | null>(null);

  const [mode, setMode] = useState<'single' | 'arena'>('single');
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [shakeDirty, setShakeDirty] = useState(false);
  const [initialConfigSnap, setInitialConfigSnap] = useState('');
  const [mlStatus, setMlStatus] = useState<MlStatusResponse | null>(null);
  const [models, setModels] = useState<MlModelRecord[]>([]);
  const [showAllSymbols, setShowAllSymbols] = useState(false);
  const [loading, setLoading] = useState(false);
  const [selectedFamilies, setSelectedFamilies] = useState<MlModelFamily[]>(['lightgbm']);
  const [selectedHorizons, setSelectedHorizons] = useState<number[]>([1, 5, 20]);
  const [arenaFamilies, setArenaFamilies] = useState<MlModelFamily[]>(DEFAULT_ARENA_PICK);
  const [arenaHorizon, setArenaHorizon] = useState<number>(5);
  const [pluginScan, setPluginScan] = useState<CustomPluginScanResponse | null>(null);
  const [scanningPlugins, setScanningPlugins] = useState(false);
  const [activeTask, setActiveTask] = useState<MlTrainingTaskRecord | null>(null);
  const [batchProgress, setBatchProgress] = useState<{ done: number; total: number } | null>(null);
  const [busyActionId, setBusyActionId] = useState<string | null>(null);
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [error, setError] = useState<FriendlyError | null>(null);

  const sseUnsubRef = useRef<(() => void) | null>(null);
  const mountedRef = useRef(false);
  const dirtyRef = useRef(false);

  useModalBehavior(isOpen, onClose, {
    containerRef: modalRef,
    onBeforeEscape: () => {
      if (!dirtyRef.current) return false;
      setConfirmDiscard(true);
      return true;
    },
  });

  const stopStream = useCallback(() => {
    if (sseUnsubRef.current) {
      sseUnsubRef.current();
      sseUnsubRef.current = null;
    }
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopStream();
    };
  }, [stopStream]);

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
      setConfirmDiscard(false);
      setShakeDirty(false);
      setNotice(null);
      setError(null);
      return;
    }
    setConfirmDiscard(false);
    setShakeDirty(false);
    setInitialConfigSnap(
      JSON.stringify([mode, selectedFamilies, selectedHorizons, arenaFamilies, arenaHorizon]),
    );
    void loadData();
    // Capture snapshot only when modal transitions to open
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isOpen]);

  // Refetch registered models whenever the user toggles "show all symbols" (WEB-09).
  const prevShowAllRef = useRef(showAllSymbols);
  useEffect(() => {
    if (prevShowAllRef.current === showAllSymbols) return;
    prevShowAllRef.current = showAllSymbols;
    if (isOpen) {
      void loadData();
    }
  }, [isOpen, showAllSymbols, loadData]);

  const subscribeTask = useCallback(
    (taskId: string) => {
      stopStream();
      sseUnsubRef.current = subscribeMlTaskEvents(
        taskId,
        (snap) => {
          if (!mountedRef.current) return;
          setActiveTask(snap);
          if (snap.status === 'queued' || snap.status === 'running' || snap.status === 'cancelling') {
            if (snap.batch_total && snap.batch_total > 1) {
              setBatchProgress({ done: snap.batch_index ?? 1, total: snap.batch_total });
            }
            return;
          }
          stopStream();
          if (snap.status === 'completed') {
            if (snap.model_family === 'arena') {
              setBatchProgress(null);
              setNotice(
                t('train.arenaCompletedNotice', {
                  symbol: snap.symbol,
                  horizon: snap.horizons[0] ?? 5,
                }),
              );
              void loadData();
              onModelsUpdated?.();
              onArenaCompleted?.();
            } else {
              setBatchProgress(null);
              setNotice(t('train.completedNotice', { symbol: snap.symbol }));
              void loadData();
              onModelsUpdated?.();
            }
          } else if (snap.status === 'cancelled') {
            setBatchProgress(null);
            setNotice(t('train.cancelledNotice'));
          } else if (snap.status === 'failed') {
            setBatchProgress(null);
            setError(parseApiError(new Error(snap.error || 'Training failed'), locale));
          }
        },
        (err) => {
          if (!mountedRef.current) return;
          stopStream();
          setBatchProgress(null);
          setError(parseApiError(err, locale));
        },
      );
    },
    [loadData, locale, onArenaCompleted, onModelsUpdated, stopStream, t],
  );

  const isTaskRunning =
    activeTask?.status === 'queued' ||
    activeTask?.status === 'running' ||
    activeTask?.status === 'cancelling';
  const insufficientBars = totalBars < 95;
  const hasExistingForSymbol = useMemo(
    () => models.some((m) => (m.symbol || '').toUpperCase() === symbol.toUpperCase()),
    [models, symbol],
  );

  const toggleTrainFamily = (fam: MlModelFamily) => {
    setSelectedFamilies((prev) =>
      prev.includes(fam) ? prev.filter((x) => x !== fam) : [...prev, fam],
    );
  };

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
    if (mode === 'single' && selectedFamilies.length === 0) return;
    setError(null);
    setNotice(null);
    setBatchProgress(null);
    try {
      let task: MlTrainingTaskRecord;
      if (mode === 'arena') {
        task = await runMlArena({
          symbol,
          horizon: arenaHorizon,
          families: arenaFamilies,
          set_champion_default: true,
        });
      } else {
        if (selectedFamilies.length > 1) {
          setBatchProgress({ done: 1, total: selectedFamilies.length });
        }
        task = await trainMlModels({
          symbol,
          horizons: selectedHorizons,
          model_family: selectedFamilies[0],
          model_families: selectedFamilies,
          set_as_default: true,
        });
      }
      setActiveTask(task);
      subscribeTask(task.task_id);
    } catch (err) {
      setBatchProgress(null);
      setError(parseApiError(err, locale));
    }
  };

  const handleCancelTraining = async () => {
    if (!activeTask || !isTaskRunning) return;
    setBusyActionId(activeTask.task_id);
    setBatchProgress(null);
    try {
      const cancelled = await cancelMlTask(activeTask.task_id);
      setActiveTask(cancelled);
      setNotice(
        cancelled.status === 'cancelling'
          ? t('jobs.cancelling')
          : t('train.cancelledNotice'),
      );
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
      showToast({ message: t('train.defaultUpdatedNotice'), variant: 'success' });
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
      showToast({ message: t('train.deletedNotice'), variant: 'info' });
      await loadData();
      onModelsUpdated?.();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyActionId(null);
    }
  };

  const handlePruneModels = async () => {
    setBusyActionId('__prune__');
    setError(null);
    setNotice(null);
    try {
      const res = await pruneMlModels({
        symbol: showAllSymbols ? undefined : symbol,
        keep_latest: 3,
      });
      const freedMb = (Math.max(0, res.freed_bytes) / (1024 * 1024)).toFixed(2);
      const pruneMsg = t('train.pruneDoneNotice', { count: res.pruned_count, mb: freedMb });
      setNotice(pruneMsg);
      showToast({ message: pruneMsg, variant: 'success' });
      await loadData();
      onModelsUpdated?.();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setBusyActionId(null);
    }
  };

  const currentConfigSnap = JSON.stringify([
    mode,
    selectedFamilies,
    selectedHorizons,
    arenaFamilies,
    arenaHorizon,
  ]);
  const isDirty = Boolean(
    isOpen &&
      (isTaskRunning || (initialConfigSnap && currentConfigSnap !== initialConfigSnap)),
  );
  dirtyRef.current = isDirty;

  if (!isOpen) return null;

  const triggerDirtyShake = () => {
    setShakeDirty(true);
    window.setTimeout(() => setShakeDirty(false), 320);
  };

  return (
    <div
      className="scrim"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target !== event.currentTarget) return;
        if (isDirty) {
          triggerDirtyShake();
          return;
        }
        onClose();
      }}
    >
      <div
        ref={modalRef}
        className={`dialog dialog--wide${shakeDirty ? ' dialog--shake' : ''}`}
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
              className="btn btn--ghost h-8 px-2.5 text-[length:var(--text-xs)]"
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
              onClick={() => (isDirty ? setConfirmDiscard(true) : onClose())}
              aria-label={t('train.closeAria')}
            >
              <X size={15} />
            </button>
          </div>
        </div>

        <div className="dialog__body flex flex-col gap-3.5">
          <ModelTrainingControls
            mode={mode}
            mlStatus={mlStatus}
            totalBars={totalBars}
            modelsCount={models.length}
            insufficientBars={insufficientBars}
            error={error}
            notice={notice}
            builtinSpecs={builtinSpecs}
            familyDisplay={FAMILY_DISPLAY}
            horizonOptions={HORIZON_OPTIONS}
            stageDefs={TRAIN_STAGE_DEFS}
            selectedFamilies={selectedFamilies}
            arenaFamilies={arenaFamilies}
            selectedHorizons={selectedHorizons}
            arenaHorizon={arenaHorizon}
            isTaskRunning={isTaskRunning}
            hasExistingForSymbol={hasExistingForSymbol}
            busyActionId={busyActionId}
            activeTask={activeTask}
            batchProgress={batchProgress}
            resolveStageStatus={resolveStageStatus}
            onToggleTrainFamily={toggleTrainFamily}
            onToggleArenaFamily={toggleArenaFamily}
            onToggleHorizon={toggleHorizon}
            onSetArenaHorizon={setArenaHorizon}
            onStart={() => void handleStart()}
            onCancel={() => void handleCancelTraining()}
          />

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
                  <span className="chip chip--ok text-[0.75rem]">
                    <ShieldCheck size={10} />
                    {pluginScan.verified_count} {t('train.pluginStatusVerified')}
                  </span>
                )}
              </div>
              <button
                type="button"
                data-testid="scan-plugins-btn"
                className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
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
              <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">{t('train.pluginsEmpty')}</div>
            ) : (
              <div className="flex max-h-[140px] flex-col gap-1.5 overflow-auto">
                {pluginScan.plugins.map((plg: CustomPluginRecord) => {
                  const famId = `custom:${plg.plugin_id}` as MlModelFamily;
                  const isVerified = plg.audit_status === 'verified';
                  const isInArena = arenaFamilies.includes(famId);
                  const isSingleSelected = selectedFamilies.includes(famId);
                  return (
                    <div
                      key={`${plg.plugin_type}-${plg.plugin_id}`}
                      data-testid={`custom-plugin-row-${plg.plugin_id}`}
                      className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--hairline)] bg-[var(--surface-soft)] px-2.5 py-1.5 font-sans text-[length:var(--text-xs)]"
                    >
                      <div className="flex min-w-0 flex-1 flex-col gap-0.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium text-[var(--ink)]">
                            {plg.display_name}
                          </span>
                          <span className="chip chip--quiet px-1.5 py-0 text-[0.75rem]">
                            {plg.plugin_type === 'onnx_runtime'
                              ? t('train.pluginTypeOnnx')
                              : t('train.pluginTypePython')}
                          </span>
                          <span
                            data-testid={`custom-plugin-status-${plg.plugin_id}`}
                            className={
                              'chip px-1.5 py-0 text-[0.75rem] ' +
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
                            className="truncate text-[0.75rem] text-market-red"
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
                            className="mode-chip h-6 px-2 text-[0.75rem]"
                            data-active={mode === 'single' && isSingleSelected}
                            onClick={() => {
                              setMode('single');
                              toggleTrainFamily(famId);
                            }}
                            disabled={isTaskRunning}
                          >
                            {t('train.pluginUseSingleBtn')}
                          </button>
                          <button
                            type="button"
                            data-testid={`plugin-use-arena-${plg.plugin_id}`}
                            className="mode-chip h-6 px-2 text-[0.75rem]"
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
            {pluginScan && pluginScan.plugins.length > 0 && (
              <PluginSandboxList
                plugins={pluginScan.plugins}
                onRefresh={async () => {
                  const scanRes = await fetchCustomPlugins().catch(() => null);
                  if (scanRes && mountedRef.current) setPluginScan(scanRes);
                }}
              />
            )}
          </div>

          <ModelTrainingRegistrySection
            models={models}
            familyDisplay={FAMILY_DISPLAY}
            showAllSymbols={showAllSymbols}
            onToggleShowAllSymbols={setShowAllSymbols}
            busyActionId={busyActionId}
            confirmDeleteId={confirmDeleteId}
            isTaskRunning={isTaskRunning}
            onPruneModels={() => void handlePruneModels()}
            onSetDefault={(id) => void handleSetDefault(id)}
            onDeleteModel={(id) => void handleDeleteModel(id)}
            onConfirmDeleteChange={setConfirmDeleteId}
          />
        </div>

        {confirmDiscard && (
          <div
            className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--warn-ink)] bg-[var(--surface-elevated)] px-4 py-2 text-[length:var(--text-xs)]"
            data-testid="train-dirty-confirm"
            role="alert"
          >
            <span className="font-medium text-[var(--warn-ink)]">{t('modal.dirtyConfirmTitle')}</span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                onClick={() => setConfirmDiscard(false)}
              >
                {t('modal.dirtyKeepBtn')}
              </button>
              <button
                type="button"
                className="btn h-7 border-[var(--warn-ink)] px-2.5 text-[length:var(--text-xs)] text-[var(--warn-ink)]"
                onClick={onClose}
                data-testid="train-dirty-discard-btn"
              >
                {t('modal.dirtyDiscardBtn')}
              </button>
            </div>
          </div>
        )}

        <div className="dialog__foot">
          <button
            type="button"
            className={`btn btn--primary${shakeDirty ? ' btn--dirty-highlight' : ''}`}
            data-testid="train-done-btn"
            onClick={() => (isDirty ? setConfirmDiscard(true) : onClose())}
          >
            {t('train.doneBtn')}
          </button>
        </div>
      </div>
    </div>
  );
};
