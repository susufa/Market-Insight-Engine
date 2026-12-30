import React from 'react';
import {
  CheckCircle2,
  Cpu,
  Play,
  ShieldCheck,
  Square,
  TriangleAlert,
  Trophy,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import type { FriendlyError } from '../lib/errorMessages';
import type {
  BuiltinModelSpec,
  MlModelFamily,
  MlStatusResponse,
  MlTrainingTaskRecord,
} from '../types';

export interface ModelTrainingControlsProps {
  mode: 'single' | 'arena';
  mlStatus: MlStatusResponse | null;
  totalBars: number;
  modelsCount: number;
  insufficientBars: boolean;
  error: FriendlyError | null;
  notice: string | null;
  builtinSpecs: BuiltinModelSpec[];
  familyDisplay: Record<string, string>;
  horizonOptions: readonly number[];
  stageDefs: Array<{ id: string; labelKey: TranslationKey }>;
  selectedFamilies: MlModelFamily[];
  arenaFamilies: MlModelFamily[];
  selectedHorizons: number[];
  arenaHorizon: number;
  isTaskRunning: boolean;
  hasExistingForSymbol: boolean;
  busyActionId: string | null;
  activeTask: MlTrainingTaskRecord | null;
  batchProgress: { done: number; total: number } | null;
  resolveStageStatus: (
    stage: string | null | undefined,
    status: string | null | undefined,
    idx: number,
  ) => 'done' | 'active' | 'pending';
  onToggleTrainFamily: (fam: MlModelFamily) => void;
  onToggleArenaFamily: (fam: MlModelFamily) => void;
  onToggleHorizon: (h: number) => void;
  onSetArenaHorizon: (h: number) => void;
  onStart: () => void;
  onCancel: () => void;
}

export const ModelTrainingControls: React.FC<ModelTrainingControlsProps> = ({
  mode,
  mlStatus,
  totalBars,
  modelsCount,
  insufficientBars,
  error,
  notice,
  builtinSpecs,
  familyDisplay,
  horizonOptions,
  stageDefs,
  selectedFamilies,
  arenaFamilies,
  selectedHorizons,
  arenaHorizon,
  isTaskRunning,
  hasExistingForSymbol,
  busyActionId,
  activeTask,
  batchProgress,
  resolveStageStatus,
  onToggleTrainFamily,
  onToggleArenaFamily,
  onToggleHorizon,
  onSetArenaHorizon,
  onStart,
  onCancel,
}) => {
  const { t } = useI18n();

  return (
    <>
      <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--hairline)] bg-[var(--surface-soft)] px-3 py-2 text-[length:var(--text-xs)]">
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
          <span className="chip chip--quiet" data-testid="train-adj-badge">
            {t('train.adjQfqBadge')}
          </span>
        </div>
        <span className="text-[length:var(--text-xs)] text-[var(--ink-muted)] num">
          {t('train.registryCountLabel', {
            count: mlStatus?.registered_models ?? modelsCount,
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
          className="rounded-lg border border-market-red/40 bg-market-red/10 px-3 py-2 text-[length:var(--text-xs)] text-[var(--ink)]"
          role="alert"
        >
          <strong>{error.title}: </strong>
          <span>{error.message}</span>
        </div>
      )}

      {notice && (
        <div className="note note--ok px-3 py-2 text-[length:var(--text-xs)]">
          <span className="inline-flex items-center gap-1.5">
            <CheckCircle2 size={13} className="text-[var(--info-ink)]" />
            {notice}
          </span>
        </div>
      )}

      <div className="grid grid-cols-1 gap-3 rounded-lg border border-[var(--hairline)] bg-[var(--surface)] p-3 md:grid-cols-12">
        <div className="flex flex-col gap-1.5 md:col-span-5">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <span className="eyebrow">
              {mode === 'arena' ? t('train.arenaFamiliesLabel') : t('train.familyLabel')}
            </span>
            {mode === 'single' && (
              <span
                className={`chip ${selectedFamilies.length > 0 ? 'chip--quiet' : 'chip--warn'} num`}
                data-testid="train-selected-count"
              >
                {selectedFamilies.length > 0
                  ? t('train.selectedCount', { count: selectedFamilies.length })
                  : t('train.selectOneHint')}
              </span>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5">
            {builtinSpecs.map((spec) => {
              const fam = spec.family as MlModelFamily;
              const active =
                mode === 'arena'
                  ? arenaFamilies.includes(fam)
                  : selectedFamilies.includes(fam);
              const label = familyDisplay[spec.family] ?? spec.family;
              return (
                <button
                  key={spec.family}
                  type="button"
                  data-testid={`train-family-${spec.family}`}
                  className="mode-chip h-7 px-2 text-[length:var(--text-xs)]"
                  data-active={active}
                  onClick={() =>
                    mode === 'arena' ? onToggleArenaFamily(fam) : onToggleTrainFamily(fam)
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
                    <span className="ml-1 text-[0.75rem] opacity-70">STAT</span>
                  )}
                  {!spec.native_available && spec.fallback_family && (
                    <span className="ml-1 text-[0.75rem] opacity-65">HGB</span>
                  )}
                </button>
              );
            })}
          </div>
        </div>

        <div className="flex flex-col gap-1.5 md:col-span-4">
          <span className="eyebrow">{t('train.horizonsLabel')}</span>
          <div className="grid grid-cols-4 gap-1.5">
            {horizonOptions.map((h) => {
              const active =
                mode === 'arena' ? arenaHorizon === h : selectedHorizons.includes(h);
              return (
                <button
                  key={h}
                  type="button"
                  data-testid={`train-horizon-${h}`}
                  className="mode-chip h-8 justify-center whitespace-nowrap px-1.5 num text-[length:var(--text-xs)]"
                  data-active={active}
                  onClick={() => (mode === 'arena' ? onSetArenaHorizon(h) : onToggleHorizon(h))}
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
              className="btn btn--ghost h-8 w-full justify-center border-market-red/50 text-[length:var(--text-xs)] text-market-red"
              onClick={onCancel}
              disabled={busyActionId === activeTask?.task_id}
            >
              <Square size={11} />
              <span>{t('train.cancelBtn')}</span>
            </button>
          ) : (
            <button
              type="button"
              data-testid="start-training-btn"
              className="btn btn--primary h-8 w-full justify-center text-[length:var(--text-xs)]"
              onClick={onStart}
              disabled={insufficientBars || (mode === 'single' && selectedFamilies.length === 0)}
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

      {activeTask && (
        <div
          className="flex flex-col gap-2 rounded-lg border border-[var(--hairline)] bg-[var(--surface-soft)] p-3"
          data-testid="training-progress-card"
        >
          <div className="flex items-center justify-between text-[length:var(--text-xs)]">
            <span className="inline-flex items-center gap-1.5 font-medium text-[var(--ink)]">
              <Cpu size={12} className={isTaskRunning ? 'spin' : undefined} />
              <span>
                {batchProgress && (
                  <>
                    {t('train.batchProgress', {
                      done: batchProgress.done,
                      total: batchProgress.total,
                    })}{' '}
                    ·{' '}
                  </>
                )}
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
            {stageDefs.map((st, idx) => {
              const stState = resolveStageStatus(activeTask.stage, activeTask.status, idx);
              const timing = activeTask.stage_timings?.[st.id];
              return (
                <span
                  key={st.id}
                  className={`chip text-[length:var(--text-xs)] ${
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
    </>
  );
};
