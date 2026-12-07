import React, { useEffect, useMemo, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  Download,
  Play,
  RefreshCw,
  ShieldCheck,
  SlidersHorizontal,
  Square,
  TriangleAlert,
  Trophy,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import { formatEnsembleWeightShares, sortArenaLeaderboard } from '../lib/arenaUtils';
import { exportEvaluationToJson, exportEvaluationToMarkdown } from '../lib/exportUtils';
import type { FriendlyError } from '../lib/errorMessages';
import type {
  ArenaRunRecord,
  ColorScheme,
  EvaluationRunRecord,
  ModelEvaluationSummary,
  PredictionDevicePreference,
  PredictionExecutionMode,
  PredictionResult,
  PredictionRunResultPayload,
  PredictionTaskInfo,
  QuoteResponse,
} from '../types';
import { clamp, fmtDate, fmtPrice, fmtShare, pctFromRatio, tone } from '../lib/format';

interface PredictionPanelCardProps {
  activeSymbol: string;
  totalBars: number;
  quote: QuoteResponse | null;
  prediction: PredictionResult | null;
  walkForward: ModelEvaluationSummary | null;
  evaluationRun: EvaluationRunRecord | null;
  evalHorizon: number;
  evalModel: string;
  isComparingModels: boolean;
  onEvalHorizonChange: (h: number) => void;
  onEvalModelChange: (m: string) => void;
  onRunCompare: () => void;
  predRunMode: PredictionExecutionMode;
  predDevicePref: PredictionDevicePreference;
  predForceRetrain: boolean;
  isRunningPrediction: boolean;
  predCooldownSeconds: number;
  predRunTask: PredictionTaskInfo | null;
  predRunResult: PredictionRunResultPayload | null;
  predRunError: FriendlyError | null;
  onPredRunModeChange: (mode: PredictionExecutionMode) => void;
  onPredDevicePrefChange: (pref: PredictionDevicePreference) => void;
  onPredForceRetrainChange: (force: boolean) => void;
  onRunOneClickPrediction: () => void;
  onCancelOneClickPrediction: () => void;
  onHandlePredictionErrorAction: (err: FriendlyError) => void;
  onOpenUpdate: () => void;
  colorScheme: ColorScheme;
  isIntradayMode?: boolean;
  onOpenTrainingModal?: () => void;
  arenaRun?: ArenaRunRecord | null;
  isRunningArena?: boolean;
  selectedModelId?: string | null;
  onRunArena?: () => void;
  onSelectArenaModel?: (modelId: string, family: string) => void;
  onExportArena?: (format: 'json' | 'markdown') => void;
}

export const QUICK_HORIZONS = [1, 5, 10, 20] as const;
const MODEL_OPTIONS: Array<{ id: string; label: string }> = [
  { id: 'lightgbm_quant_model', label: 'LightGBM' },
  { id: 'ridge_linear_baseline', label: 'Ridge' },
  { id: 'naive_drift_baseline', label: 'Naive' },
];

const PRED_STAGES: Array<{ id: string; labelKey: TranslationKey }> = [
  { id: 'features', labelKey: 'pred.stageFeatures' },
  { id: 'training', labelKey: 'pred.stageTraining' },
  { id: 'calibration', labelKey: 'pred.stageCalibration' },
];

function stageState(currentStage: string | null | undefined, idx: number): 'done' | 'active' | 'idle' {
  const order = ['features', 'training', 'calibration', 'completed'];
  const curIdx = order.indexOf(currentStage || 'features');
  if (curIdx < 0) return idx === 0 ? 'active' : 'idle';
  if (curIdx > idx) return 'done';
  if (curIdx === idx) return 'active';
  return 'idle';
}

export const PredictionPanelCard: React.FC<PredictionPanelCardProps> = ({
  activeSymbol,
  totalBars,
  quote,
  prediction,
  walkForward,
  evaluationRun,
  evalHorizon,
  evalModel,
  isComparingModels,
  onEvalHorizonChange,
  onEvalModelChange,
  onRunCompare,
  predRunMode,
  predDevicePref,
  predForceRetrain,
  isRunningPrediction,
  predCooldownSeconds,
  predRunTask,
  predRunResult,
  predRunError,
  onPredRunModeChange,
  onPredDevicePrefChange,
  onPredForceRetrainChange,
  onRunOneClickPrediction,
  onCancelOneClickPrediction,
  onHandlePredictionErrorAction,
  onOpenUpdate,
  colorScheme,
  isIntradayMode = false,
  onOpenTrainingModal,
  arenaRun = null,
  isRunningArena = false,
  selectedModelId = null,
  onRunArena,
  onSelectArenaModel,
  onExportArena,
}) => {
  const { t } = useI18n();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [lowerView, setLowerView] = useState<'eval' | 'compare'>('eval');

  useEffect(() => {
    if (
      (arenaRun && arenaRun.leaderboard.length > 0) ||
      (evaluationRun && evaluationRun.leaderboard.length > 0)
    ) {
      setLowerView('compare');
    } else {
      setLowerView('eval');
    }
  }, [arenaRun, evaluationRun]);

  const upIsRed = colorScheme === 'CN';
  const toneCls = (val: number | null | undefined) => {
    const t = tone(val);
    if (t === 'flat') return 'flat';
    return (t === 'up') === upIsRed ? 'up' : 'down';
  };

  const ringRatio = useMemo(() => {
    if (prediction?.probabilities?.up != null) {
      return clamp(prediction.probabilities.up, 0, 1);
    }
    return 0;
  }, [prediction]);

  const pctInt = Math.round(ringRatio * 100);
  const radius = 34;
  const circumference = 2 * Math.PI * radius;
  const dashOffset = circumference * (1 - ringRatio);

  const lastPrice = quote?.last_price ?? null;
  const targetPrice =
    lastPrice !== null && prediction ? lastPrice * (1 + prediction.point_estimate) : null;
  const low80Price =
    lastPrice !== null && prediction ? lastPrice * (1 + prediction.lower_bound) : null;
  const high80Price =
    lastPrice !== null && prediction ? lastPrice * (1 + prediction.upper_bound) : null;
  const has95 =
    prediction?.lower_bound_95 !== undefined &&
    prediction?.lower_bound_95 !== null &&
    prediction?.upper_bound_95 !== undefined &&
    prediction?.upper_bound_95 !== null;
  const low95Price =
    lastPrice !== null && prediction && has95
      ? lastPrice * (1 + (prediction.lower_bound_95 ?? 0))
      : null;
  const high95Price =
    lastPrice !== null && prediction && has95
      ? lastPrice * (1 + (prediction.upper_bound_95 ?? 0))
      : null;

  const probUp = prediction?.probabilities?.up ?? null;
  const probDown = prediction?.probabilities?.down ?? null;
  const probFlat =
    prediction?.probabilities?.flat ??
    prediction?.probabilities?.neutral ??
    (probUp != null && probDown != null ? Math.max(0, 1 - probUp - probDown) : null);

  const features = useMemo(
    () =>
      prediction?.feature_importance
        ? Object.entries(prediction.feature_importance)
            .sort((a, b) => b[1] - a[1])
            .slice(0, 4)
        : [],
    [prediction],
  );
  const maxFeature = features.length > 0 ? Math.max(...features.map((f) => f[1])) || 1 : 1;

  const detail = walkForward?.evaluation_detail ?? null;
  const iv80 = detail?.pooled_interval_80 ?? null;
  const reg = detail?.pooled_regression ?? null;
  const dir = detail?.pooled_direction ?? null;

  const activeRunForSymbol =
    predRunResult && (!activeSymbol || predRunResult.symbol === activeSymbol) ? predRunResult : null;

  const arenaRows = arenaRun?.leaderboard ? sortArenaLeaderboard(arenaRun.leaderboard) : [];
  const hasArenaLeaderboard = arenaRows.length > 0;
  const hasCompareLeaderboard =
    hasArenaLeaderboard || Boolean(evaluationRun && evaluationRun.leaderboard.length > 0);
  const activeRegistryId = selectedModelId || prediction?.active_model_id || null;
  const isEnsembleActive = prediction?.model_family === 'ensemble_quant_model';
  const rawEnsembleWeights =
    prediction?.ensemble_weights && prediction.ensemble_weights.length > 0
      ? prediction.ensemble_weights
      : arenaRows.find(
          (r) =>
            r.model_family === 'ensemble_quant_model' &&
            (!activeRegistryId || r.model_id === activeRegistryId),
        )?.member_weights;
  const ensembleShares = useMemo(
    () => (isEnsembleActive ? formatEnsembleWeightShares(rawEnsembleWeights) : []),
    [isEnsembleActive, rawEnsembleWeights],
  );
  const ensembleVolReduction =
    prediction?.ensemble_meta?.vol_reduction_pct ??
    arenaRows.find((r) => r.model_family === 'ensemble_quant_model')?.vol_reduction_pct ??
    null;
  const ensembleNaiveFallback = Boolean(
    prediction?.ensemble_meta?.naive_fallback ?? prediction?.fallback_used,
  );
  const showEmptyGuide = !prediction && !walkForward;
  const insufficientBars = totalBars < 95;

  return (
    <section className="moss-card moss-pred-panel" aria-label={t('pred.aria')}>
      {/* 顶部控制条 */}
      <div className="moss-pred-panel__head">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <span className="eyebrow text-[var(--ink)]">{t('pred.headerEyebrow')}</span>
            {prediction?.is_synthetic ? (
              <span className="chip chip--warn">
                <TriangleAlert size={10} />
                {t('pred.badgeSynthetic')}
              </span>
            ) : prediction ? (
              <>
                <span className="chip chip--ok">
                  <ShieldCheck size={10} />
                  {t('pred.badgeReal')}
                </span>
                {prediction.active_model_id && (
                  <span
                    className="chip chip--quiet num"
                    data-testid="active-registered-model-badge"
                    title={prediction.active_model_id}
                  >
                    <Cpu size={9} />
                    {t('pred.activeRegisteredBadge', {
                      family: (prediction.model_family || 'ML').toUpperCase(),
                    })}
                  </span>
                )}
              </>
            ) : (
              <span className="chip chip--quiet num">{activeSymbol}</span>
            )}
          </div>

          <div className="pred-popover-wrap">
            {onOpenTrainingModal && (
              <button
                type="button"
                className="moss-pill"
                data-testid="open-training-modal-btn"
                onClick={onOpenTrainingModal}
                title={t('pred.trainingTitle')}
              >
                <Cpu size={10} />
                <span>{t('pred.trainingBtn')}</span>
              </button>
            )}

            <button
              type="button"
              className="moss-pill"
              onClick={() => setSettingsOpen((v) => !v)}
              aria-expanded={settingsOpen}
              title={t('pred.settingsTitle')}
            >
              <SlidersHorizontal size={10} />
              <span>{t('pred.settingsBtn')}</span>
            </button>

            <button
              type="button"
              className="btn btn--primary h-[1.68rem] px-3 text-[0.7rem]"
              disabled={isRunningPrediction || predCooldownSeconds > 0}
              onClick={onRunOneClickPrediction}
              title={t('pred.runBtnTitle', { symbol: activeSymbol })}
            >
              {isRunningPrediction ? <RefreshCw size={11} className="spin" /> : <Play size={11} />}
              <span>
                {isRunningPrediction
                  ? t('pred.runningBtn')
                  : predCooldownSeconds > 0
                    ? t('pred.cooldownBtn', { seconds: predCooldownSeconds })
                    : t('pred.runBtn')}
              </span>
            </button>

            {settingsOpen && (
              <div className="pred-popover" role="dialog" aria-label={t('pred.settingsAria')}>
                <div className="flex items-center justify-between">
                  <span className="eyebrow">{t('pred.settingsHeader')}</span>
                  <button
                    type="button"
                    className="text-[0.66rem] text-[var(--ink-muted)] hover:text-[var(--ink)]"
                    onClick={() => setSettingsOpen(false)}
                  >
                    {t('pred.settingsClose')}
                  </button>
                </div>

                <div className="field">
                  <span className="eyebrow">{t('pred.modeLabel')}</span>
                  <div className="grid grid-cols-2 gap-1">
                    <button
                      type="button"
                      className="mode-chip h-7 justify-center text-[0.68rem]"
                      data-active={predRunMode === 'recommended'}
                      onClick={() => onPredRunModeChange('recommended')}
                    >
                      {t('pred.modeRecommended')}
                    </button>
                    <button
                      type="button"
                      className="mode-chip h-7 justify-center text-[0.68rem]"
                      data-active={predRunMode === 'compare_all'}
                      onClick={() => onPredRunModeChange('compare_all')}
                    >
                      {t('pred.modeCompareAll')}
                    </button>
                  </div>
                </div>

                <div className="field">
                  <span className="eyebrow">{t('pred.deviceLabel')}</span>
                  <div className="grid grid-cols-3 gap-1">
                    {(
                      [
                        { id: 'auto', label: t('pred.deviceAuto') },
                        { id: 'cpu', label: t('pred.deviceCpu') },
                        { id: 'gpu', label: t('pred.deviceGpu') },
                      ] as const
                    ).map((opt) => (
                      <button
                        type="button"
                        key={opt.id}
                        className="mode-chip h-7 justify-center text-[0.66rem]"
                        data-active={predDevicePref === opt.id}
                        onClick={() => onPredDevicePrefChange(opt.id)}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>

                <label className="flex cursor-pointer items-center gap-2 pt-0.5 text-[0.68rem] text-[var(--ink-soft)]">
                  <input
                    type="checkbox"
                    className="checkbox"
                    checked={predForceRetrain}
                    onChange={(e) => onPredForceRetrainChange(e.target.checked)}
                  />
                  <span>{t('pred.forceRetrain')}</span>
                </label>
              </div>
            )}
          </div>
        </div>

        {/* 步长 + 模型快捷切换条 */}
        <div className="flex flex-wrap items-center justify-between gap-1">
          <div
            className="seg seg--compact shrink-0 whitespace-nowrap"
            role="group"
            aria-label={t('pred.horizonGroup')}
            data-testid="pred-horizon-group"
          >
            {QUICK_HORIZONS.map((h) => (
              <button
                type="button"
                key={h}
                data-testid={`pred-horizon-${h}`}
                className="seg__item whitespace-nowrap"
                data-active={evalHorizon === h}
                onClick={() => onEvalHorizonChange(h)}
              >
                {h}D
              </button>
            ))}
          </div>

          <div className="seg seg--compact shrink-0 whitespace-nowrap" role="group" aria-label={t('pred.modelGroup')}>
            {MODEL_OPTIONS.map((m) => (
              <button
                type="button"
                key={m.id}
                className="seg__item"
                data-active={evalModel === m.id}
                onClick={() => onEvalModelChange(m.id)}
              >
                {m.label}
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* 主体滚动区 */}
      <div className="moss-pred-panel__body">
        {isIntradayMode && (
          <div className="note" data-testid="pred-intraday-notice">
            <span>{t('pred.intradayNotice')}</span>
          </div>
        )}
        {isRunningPrediction && (
          <div className="stage-steps justify-between">
            <div className="flex flex-wrap items-center gap-1">
              {PRED_STAGES.map((st, idx) => {
                const state = stageState(predRunTask?.stage, idx);
                return (
                  <span key={st.id} className="stage-step" data-state={state}>
                    {state === 'active' && <RefreshCw size={10} className="spin" />}
                    {state === 'done' && <CheckCircle2 size={10} />}
                    <span>
                      {st.id === 'training'
                        ? `${t(st.labelKey)} (${(predRunTask?.device_used || 'CPU').toUpperCase()})`
                        : t(st.labelKey)}
                    </span>
                  </span>
                );
              })}
            </div>
            <button
              type="button"
              className="btn btn--ghost h-6 px-2 text-[0.64rem]"
              onClick={onCancelOneClickPrediction}
            >
              <Square size={9} />
              {t('pred.cancelBtn')}
            </button>
          </div>
        )}

        {predRunError && (
          <div className="note note--warn justify-between gap-2">
            <div className="flex items-start gap-1.5">
              <TriangleAlert size={12} className="mt-0.5 shrink-0" />
              <div className="flex flex-col gap-0.5">
                <span className="font-semibold">{predRunError.title}</span>
                <span>{predRunError.message}</span>
                {predRunError.hint && <span className="opacity-85">{predRunError.hint}</span>}
              </div>
            </div>
            {predRunError.actionKind !== 'none' && predRunError.actionLabel && (
              <button
                type="button"
                className="btn btn--primary h-6 shrink-0 px-2 text-[0.64rem]"
                onClick={() => onHandlePredictionErrorAction(predRunError)}
              >
                {predRunError.actionLabel}
              </button>
            )}
          </div>
        )}

        {activeRunForSymbol && (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="chip chip--ok">
              <Cpu size={10} />
              {activeRunForSymbol.execution_path === 'fast_inference'
                ? t('pred.fastInferenceBadge', {
                    device: activeRunForSymbol.device_used.toUpperCase(),
                  })
                : t('pred.retrainDoneBadge', {
                    device: activeRunForSymbol.device_used.toUpperCase(),
                  })}
            </span>
            <span
              className={
                'chip ' +
                (activeRunForSymbol.consensus.agreement_level === 'strong'
                  ? 'chip--ok'
                  : activeRunForSymbol.consensus.agreement_level === 'moderate'
                    ? 'chip--quiet'
                    : 'chip--warn')
              }
            >
              {t('pred.consensusLabel', { text: activeRunForSymbol.consensus.summary_text })}
            </span>
            {activeRunForSymbol.baseline_check.beats_naive_baseline === true && (
              <span className="chip chip--ok">
                <CheckCircle2 size={10} />
                {t('pred.beatsBaseline')}
              </span>
            )}
            {activeRunForSymbol.baseline_check.beats_naive_baseline === false && (
              <span className="chip chip--warn">
                <TriangleAlert size={10} />
                {t('pred.belowBaseline')}
              </span>
            )}
          </div>
        )}

        {showEmptyGuide ? (
          <div className="moss-pred-empty">
            <div className="flex items-center gap-2">
              <span className="eyebrow" style={{ color: 'var(--accent)' }}>
                {insufficientBars ? t('pred.emptyInsufficientTag') : t('pred.emptyReadyTag')}
              </span>
            </div>
            <div className="text-[0.88rem] font-semibold text-[var(--ink)]">
              {insufficientBars
                ? t('pred.emptyInsufficientTitle', { symbol: activeSymbol, count: totalBars })
                : t('pred.emptyReadyTitle', { symbol: activeSymbol, horizon: evalHorizon })}
            </div>
            <p className="text-[0.74rem] leading-relaxed text-[var(--ink-muted)]">
              {insufficientBars
                ? t('pred.emptyInsufficientDesc')
                : t('pred.emptyReadyDesc', { count: totalBars })}
            </p>
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <button
                type="button"
                className={insufficientBars ? 'btn btn--primary' : 'btn btn--ghost'}
                onClick={onOpenUpdate}
              >
                <Download size={12} />
                {t('pred.pullHistoryBtn')}
              </button>
              <button
                type="button"
                className={insufficientBars ? 'btn btn--ghost' : 'btn btn--primary'}
                disabled={isRunningPrediction || predCooldownSeconds > 0}
                onClick={onRunOneClickPrediction}
              >
                <Play size={12} />
                {isRunningPrediction ? t('pred.computingBtn') : t('pred.runNowBtn')}
              </button>
            </div>
          </div>
        ) : (
          <>
            {/* 核心预测读数区 */}
            <div className="moss-pred-hero">
              <div className="moss-donut" aria-label={t('pred.donutAria', { pct: pctInt })}>
                <svg viewBox="0 0 84 84" className="h-[82px] w-[82px] -rotate-90">
                  <circle
                    cx="42"
                    cy="42"
                    r={radius}
                    fill="none"
                    stroke="var(--line-strong)"
                    strokeWidth="6.5"
                  />
                  <circle
                    cx="42"
                    cy="42"
                    r={radius}
                    fill="none"
                    stroke="var(--accent)"
                    strokeWidth="6.5"
                    strokeLinecap="round"
                    strokeDasharray={circumference}
                    strokeDashoffset={dashOffset}
                    style={{ transition: 'stroke-dashoffset 0.5s var(--ease)' }}
                  />
                </svg>
                <span className="moss-donut__label num">{pctInt}%</span>
              </div>

              <div className="flex min-w-0 flex-1 flex-col gap-1">
                <div className="flex flex-wrap items-baseline gap-2.5">
                  <span
                    className={
                      'hero-num hero-num--md ' +
                      (prediction ? toneCls(prediction.point_estimate) : '')
                    }
                  >
                    {prediction ? pctFromRatio(prediction.point_estimate) : '—'}
                  </span>
                  {targetPrice !== null && (
                    <span className="hero-num text-[1.28rem] text-[var(--ink)]">
                      ¥{fmtPrice(targetPrice)}
                    </span>
                  )}
                  <span className="eyebrow">{prediction ? `${prediction.horizon}D` : `${evalHorizon}D`}</span>
                </div>

                <div className="num text-[0.72rem] text-[var(--ink-soft)]">
                  {prediction ? (
                    <>
                      {t('pred.interval80')}{' '}
                      {low80Price !== null && high80Price !== null
                        ? `¥${fmtPrice(low80Price)}–¥${fmtPrice(high80Price)} `
                        : ''}
                      [{pctFromRatio(prediction.lower_bound)}, {pctFromRatio(prediction.upper_bound)}]
                    </>
                  ) : (
                    t('pred.noPointEstimate')
                  )}
                </div>

                {prediction && has95 && (
                  <div className="num text-[0.66rem] text-[var(--ink-muted)]">
                    {t('pred.interval95')}{' '}
                    {low95Price !== null && high95Price !== null
                      ? `¥${fmtPrice(low95Price)}–¥${fmtPrice(high95Price)} `
                      : ''}
                    [{pctFromRatio(prediction.lower_bound_95)}, {pctFromRatio(prediction.upper_bound_95)}]
                  </div>
                )}
              </div>
            </div>

            {/* 看涨 / 震荡 / 看跌三态比例条 */}
            <div className="flex flex-col gap-1">
              <div className="ratio-bar" style={{ height: '0.32rem' }}>
                <div
                  className="ratio-bar__up"
                  style={{ width: `${(probUp ?? 0) * 100}%` }}
                  title={t('pred.probUpTitle')}
                />
                <div
                  className="ratio-bar__flat"
                  style={{ width: `${(probFlat ?? 0) * 100}%` }}
                  title={t('pred.probFlatTitle')}
                />
                <div
                  className="ratio-bar__down"
                  style={{ width: `${(probDown ?? 0) * 100}%` }}
                  title={t('pred.probDownTitle')}
                />
              </div>
              <div className="flex items-center justify-between text-[0.68rem] num text-[var(--ink-soft)]">
                <span>{t('pred.probUpLabel', { value: fmtShare(probUp) })}</span>
                <span>{t('pred.probFlatLabel', { value: fmtShare(probFlat) })}</span>
                <span>{t('pred.probDownLabel', { value: fmtShare(probDown) })}</span>
              </div>
            </div>

            {/* 动态集成子模型贡献权重条 */}
            {isEnsembleActive && ensembleShares.length > 0 && (
              <div
                className="flex flex-col gap-1 rounded border border-[var(--hairline)] bg-[var(--surface-soft)] px-2 py-1.5"
                data-testid="ensemble-weights-panel"
              >
                <div className="flex items-center justify-between gap-1 text-[0.6rem]">
                  <span className="eyebrow text-[var(--accent)]">
                    {t('pred.ensembleWeightsHeader')}
                  </span>
                  <div className="flex items-center gap-1 num text-[var(--ink-muted)]">
                    {ensembleNaiveFallback && (
                      <span className="chip chip--warn px-1 py-0 text-[0.54rem]">
                        {t('pred.ensembleNaiveFallback')}
                      </span>
                    )}
                    {typeof ensembleVolReduction === 'number' &&
                      Number.isFinite(ensembleVolReduction) && (
                        <span>
                          {t('pred.ensembleVolReduction', {
                            pct: ensembleVolReduction.toFixed(1),
                          })}
                        </span>
                      )}
                  </div>
                </div>
                <div className="flex flex-wrap items-center gap-1">
                  {ensembleShares.map((item) => (
                    <span
                      key={item.model_family}
                      data-testid={`ensemble-weight-chip-${item.model_family}`}
                      className="chip chip--quiet num px-1.5 py-0 text-[0.58rem]"
                    >
                      <span>{item.label}</span>
                      <span className="font-semibold text-[var(--accent)]">{item.pctText}</span>
                    </span>
                  ))}
                </div>
              </div>
            )}

            {/* 下半区：评估摘要与特征归因 / 公平对比榜 */}
            <div className="moss-pred-lower">
              <div className="flex items-center justify-between gap-2">
                <span className="eyebrow">
                  {lowerView === 'compare' && hasCompareLeaderboard
                    ? t('pred.fairBenchmarkHeader', {
                        horizon: evaluationRun?.horizon ?? evalHorizon,
                      })
                    : t('pred.walkForwardHeader')}
                </span>

                <div className="flex items-center gap-1.5">
                  {hasCompareLeaderboard && (
                    <div className="seg seg--compact">
                      <button
                        type="button"
                        className="seg__item"
                        data-active={lowerView === 'eval'}
                        onClick={() => setLowerView('eval')}
                      >
                        {t('pred.tabEval')}
                      </button>
                      <button
                        type="button"
                        className="seg__item"
                        data-active={lowerView === 'compare'}
                        data-testid="pred-tab-arena"
                        onClick={() => setLowerView('compare')}
                      >
                        {hasArenaLeaderboard
                          ? t('pred.arenaTab', { count: arenaRows.length })
                          : t('pred.tabCompare', { count: evaluationRun?.leaderboard.length ?? 0 })}
                      </button>
                    </div>
                  )}

                  {lowerView === 'eval' && walkForward && (
                    <span
                      className={
                        'chip ' +
                        ((walkForward.failed_folds ?? 0) > 0
                          ? 'chip--warn'
                          : walkForward.outperformed_baseline
                            ? 'chip--ok'
                            : 'chip--warn')
                      }
                    >
                      {(walkForward.failed_folds ?? 0) > 0
                        ? t('pred.failedFolds', { count: walkForward.failed_folds ?? 0 })
                        : walkForward.outperformed_baseline
                          ? t('pred.outperformed')
                          : t('pred.underperformed')}
                    </span>
                  )}
                </div>
              </div>

              {lowerView === 'compare' && hasArenaLeaderboard && arenaRun ? (
                <div className="flex flex-col gap-1.5" data-testid="arena-leaderboard-panel">
                  <div className="flex items-center justify-between text-[0.62rem] num text-[var(--ink-muted)]">
                    <span>
                      {t('pred.arenaFairHash', {
                        count: arenaRun.oos_sample_count,
                        hash: arenaRun.oos_dates_hash,
                      })}
                    </span>
                    <span className="truncate">{t('pred.arenaSwitchHint')}</span>
                  </div>
                  <div className="moss-bar-list max-h-[155px] overflow-auto pr-0.5">
                    {arenaRows.map((row, idx) => {
                      const isChampion = idx === 0;
                      const isActive = activeRegistryId === row.model_id;
                      const scorePct = Math.max(12, Math.min(100, row.composite_score));
                      return (
                        <button
                          key={row.model_id}
                          type="button"
                          data-testid={`arena-row-${row.model_family}`}
                          data-rank={row.rank}
                          data-selected={isActive ? 'true' : 'false'}
                          onClick={() => onSelectArenaModel?.(row.model_id, row.model_family)}
                          className={
                            'moss-bar-row moss-bar-row--compact w-full cursor-pointer rounded px-1 py-0.5 text-left transition-colors ' +
                            (isActive
                              ? 'border border-[var(--accent)] bg-[var(--surface-soft)]'
                              : 'border border-transparent hover:bg-[var(--surface-soft)]')
                          }
                        >
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span
                              data-testid={`arena-rank-badge-${row.model_family}`}
                              className={
                                'moss-pill h-5 px-1.5 text-[0.58rem] ' +
                                (isChampion ? 'moss-pill--lime' : '')
                              }
                            >
                              #{row.rank}
                            </span>
                            <div className="min-w-0">
                              <div className="flex items-center gap-1 truncate text-[0.7rem] font-medium text-[var(--ink)]">
                                <span>{row.model_family.toUpperCase()}</span>
                                {row.statistical_baseline && (
                                  <span className="chip chip--quiet px-1 py-0 text-[0.54rem]">
                                    {t('pred.arenaStatTag')}
                                  </span>
                                )}
                                {isActive && (
                                  <span className="text-[0.56rem] text-[var(--accent)]">
                                    · {t('pred.arenaActiveChip')}
                                  </span>
                                )}
                              </div>
                              <div className="num text-[0.58rem] text-[var(--ink-faint)]">
                                MAE {row.mae.toFixed(4)} · RMSE {row.rmse.toFixed(4)} · F1{' '}
                                {row.macro_f1.toFixed(2)} · P80 {fmtShare(row.picp_80)} · IS{' '}
                                {row.interval_score_80.toFixed(4)}
                              </div>
                            </div>
                          </div>
                          <div className="moss-bar-track">
                            <div
                              className={'moss-bar-fill ' + (isChampion ? 'moss-bar-fill--lime' : '')}
                              style={{ width: `${scorePct}%` }}
                            />
                          </div>
                          <div className="num text-right text-[0.68rem] font-medium text-[var(--ink)]">
                            {fmtShare(row.dir_acc)}
                          </div>
                        </button>
                      );
                    })}
                  </div>
                </div>
              ) : lowerView === 'compare' && evaluationRun && evaluationRun.leaderboard.length > 0 ? (
                <div className="flex flex-col gap-1.5">
                  <div className="flex items-center justify-between text-[0.66rem] num text-[var(--ink-muted)]">
                    <span>
                      {evaluationRun.fairness_audit.identical_valid_samples
                        ? t('pred.fairnessPass', {
                            count: evaluationRun.fairness_audit.common_valid_sample_count,
                          })
                        : t('pred.fairnessDiff')}
                    </span>
                    <span>{evaluationRun.evaluation_id}</span>
                  </div>
                  <div className="moss-bar-list">
                    {evaluationRun.leaderboard.map((row, idx) => {
                      const accPct =
                        row.directional_accuracy != null
                          ? Math.round(row.directional_accuracy * 100)
                          : 50;
                      return (
                        <div key={row.model_name} className="moss-bar-row moss-bar-row--compact">
                          <div className="flex min-w-0 items-center gap-1.5">
                            <span
                              className={
                                'moss-pill h-5 px-1.5 text-[0.6rem] ' +
                                (idx === 0 ? 'moss-pill--lime' : '')
                              }
                            >
                              #{row.rank}
                            </span>
                            <div className="min-w-0">
                              <div className="truncate text-[0.72rem] font-medium text-[var(--ink)]">
                                {row.model_name}
                              </div>
                              <div className="num text-[0.62rem] text-[var(--ink-faint)]">
                                MAE {row.mae != null ? row.mae.toFixed(4) : '—'} · PICP80{' '}
                                {row.picp_80 != null ? fmtShare(row.picp_80) : '—'}
                              </div>
                            </div>
                          </div>
                          <div className="moss-bar-track">
                            <div
                              className={'moss-bar-fill ' + (idx === 0 ? 'moss-bar-fill--lime' : '')}
                              style={{ width: `${Math.max(12, Math.min(100, accPct))}%` }}
                            />
                          </div>
                          <div className="num text-right text-[0.72rem] font-medium text-[var(--ink)]">
                            {row.directional_accuracy != null
                              ? fmtShare(row.directional_accuracy)
                              : '—'}
                          </div>
                        </div>
                      );
                    })}
                  </div>
                </div>
              ) : (
                <>
                  {walkForward ? (
                    <div className="moss-kpi-metrics">
                      <div className="moss-kpi-metric">
                        <span className="moss-kpi-metric__label">{t('pred.dirAccuracy')}</span>
                        <span className="moss-kpi-metric__val">
                          {fmtShare(
                            dir?.directional_accuracy ??
                              walkForward.directional_accuracy ??
                              walkForward.win_rate,
                          )}
                        </span>
                      </div>
                      <div className="moss-kpi-metric">
                        <span className="moss-kpi-metric__label">{t('pred.maeRmse')}</span>
                        <span className="moss-kpi-metric__val">
                          {(reg?.mae ?? walkForward.mae).toFixed(4)} /{' '}
                          {(reg?.rmse ?? walkForward.rmse).toFixed(4)}
                        </span>
                      </div>
                      <div className="moss-kpi-metric">
                        <span className="moss-kpi-metric__label">{t('pred.picp80')}</span>
                        <span className="moss-kpi-metric__val">
                          {iv80 ? fmtShare(iv80.picp) : fmtShare(walkForward.picp_80)}
                        </span>
                      </div>
                    </div>
                  ) : (
                    <div className="text-[0.68rem] text-[var(--ink-faint)]">
                      {t('pred.wfPendingHint', {
                        detail: prediction
                          ? `${prediction.model_name} · ${fmtDate(prediction.as_of)}`
                          : t('pred.pendingStatus'),
                      })}
                    </div>
                  )}

                  {features.length > 0 && (
                    <div className="flex flex-col gap-1 pt-0.5">
                      {features.map(([name, weight], idx) => (
                        <div className="moss-bar-row moss-bar-row--compact" key={name}>
                          <span className="truncate text-[0.68rem] text-[var(--ink-soft)]" title={name}>
                            {name}
                          </span>
                          <div className="moss-bar-track">
                            <div
                              className={'moss-bar-fill ' + (idx === 0 ? 'moss-bar-fill--lime' : '')}
                              style={{ width: `${(weight / maxFeature) * 100}%` }}
                            />
                          </div>
                          <span className="num text-[0.66rem] text-[var(--ink)]">
                            {(weight * 100).toFixed(1)}%
                          </span>
                        </div>
                      ))}
                    </div>
                  )}
                </>
              )}
            </div>
          </>
        )}
      </div>

      {/* 底部轻量操作栏 */}
      <div className="moss-pred-panel__foot">
        <button
          type="button"
          className="moss-pill"
          data-testid="run-arena-btn"
          disabled={isRunningArena || isComparingModels || predCooldownSeconds > 0}
          onClick={() => (onRunArena ? onRunArena() : onRunCompare())}
          title={onRunArena ? t('pred.arenaTitle') : t('pred.compareBtnTitle')}
        >
          {(isRunningArena || isComparingModels) ? (
            <RefreshCw size={10} className="spin" />
          ) : onRunArena ? (
            <Trophy size={10} />
          ) : null}
          <span>
            {onRunArena
              ? isRunningArena
                ? t('pred.runningArenaBtn')
                : predCooldownSeconds > 0
                  ? t('pred.compareCooldownBtn', { seconds: predCooldownSeconds })
                  : t('pred.runArenaBtn')
              : isComparingModels
                ? t('pred.comparingBtn')
                : predCooldownSeconds > 0
                  ? t('pred.compareCooldownBtn', { seconds: predCooldownSeconds })
                  : t('pred.compareBtn')}
          </span>
        </button>

        <div className="flex items-center gap-1.5">
          <button
            type="button"
            className="moss-pill"
            data-testid="export-arena-json-btn"
            disabled={!hasCompareLeaderboard}
            onClick={() => {
              if (hasArenaLeaderboard && onExportArena) {
                onExportArena('json');
              } else if (evaluationRun) {
                exportEvaluationToJson(evaluationRun);
              }
            }}
            title={t('pred.exportJsonTitle')}
          >
            <Download size={10} />
            <span>{t('pred.exportJson')}</span>
          </button>
          <button
            type="button"
            className="moss-pill"
            data-testid="export-arena-md-btn"
            disabled={!hasCompareLeaderboard}
            onClick={() => {
              if (hasArenaLeaderboard && onExportArena) {
                onExportArena('markdown');
              } else if (evaluationRun) {
                exportEvaluationToMarkdown(evaluationRun);
              }
            }}
            title={t('pred.exportMdTitle')}
          >
            <Download size={10} />
            <span>{t('pred.exportMd')}</span>
          </button>
        </div>
      </div>
    </section>
  );
};
