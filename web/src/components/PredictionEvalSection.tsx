import React from 'react';
import { RefreshCw } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { fmtDate, fmtShare } from '../lib/format';
import { formatFeatureLabel } from '../lib/labels';
import type {
  ArenaLeaderboardRow,
  ArenaRunRecord,
  EvaluationRunRecord,
  ModelEvaluationSummary,
  PredictionResult,
} from '../types';
import { Tooltip } from './Tooltip';

export interface PredictionEvalSectionProps {
  lowerView: 'eval' | 'compare';
  onLowerViewChange: (view: 'eval' | 'compare') => void;
  hasCompareLeaderboard: boolean;
  hasArenaLeaderboard: boolean;
  arenaRun: ArenaRunRecord | null | undefined;
  arenaRows: ArenaLeaderboardRow[];
  activeRegistryId: string | null | undefined;
  evaluationRun: EvaluationRunRecord | null;
  evalHorizon: number;
  walkForward: ModelEvaluationSummary | null;
  prediction: PredictionResult | null;
  dir: { directional_accuracy?: number | null } | null;
  reg: { mae: number; rmse: number } | null;
  iv80: { picp: number } | null;
  features: Array<[string, number]>;
  maxFeature: number;
  formatArenaModelLabel: (family: string) => string;
  arenaDisabledReason: string;
  arenaEmptyDisabled: boolean;
  isRunningArena?: boolean;
  onRunArena?: () => void;
  onSelectArenaModel?: (modelId: string, family: string) => void;
}

export const PredictionEvalSection: React.FC<PredictionEvalSectionProps> = ({
  lowerView,
  onLowerViewChange,
  hasCompareLeaderboard,
  hasArenaLeaderboard,
  arenaRun,
  arenaRows,
  activeRegistryId,
  evaluationRun,
  evalHorizon,
  walkForward,
  prediction,
  dir,
  reg,
  iv80,
  features,
  maxFeature,
  formatArenaModelLabel,
  arenaDisabledReason,
  arenaEmptyDisabled,
  isRunningArena = false,
  onRunArena,
  onSelectArenaModel,
}) => {
  const { t, locale } = useI18n();

  return (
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
          {(hasCompareLeaderboard || Boolean(onRunArena)) && (
            <div className="seg seg--compact">
              <button
                type="button"
                className="seg__item"
                data-active={lowerView === 'eval'}
                onClick={() => onLowerViewChange('eval')}
              >
                {t('pred.tabEval')}
              </button>
              <button
                type="button"
                className="seg__item"
                data-active={lowerView === 'compare'}
                data-testid="pred-tab-arena"
                onClick={() => onLowerViewChange('compare')}
              >
                {hasArenaLeaderboard
                  ? t('pred.arenaTab', { count: arenaRows.length })
                  : evaluationRun
                    ? t('pred.tabCompare', { count: evaluationRun.leaderboard.length })
                    : t('pred.arenaEmptyTab')}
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
        <div className="moss-pred-arena-wrap" data-testid="arena-leaderboard-panel">
          <div className="flex items-center justify-between text-[0.75rem] num text-[var(--ink-muted)]">
            <span>
              {t('pred.arenaFairHash', {
                count: arenaRun.oos_sample_count,
                hash: arenaRun.oos_dates_hash,
              })}
            </span>
            <span className="truncate">{t('pred.arenaSwitchHint')}</span>
          </div>
          <div className="moss-pred-arena-scroll">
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
                  className="moss-arena-card cursor-pointer"
                >
                  <div className="moss-arena-card__top">
                    <div className="flex min-w-0 items-center gap-1.5">
                      <span
                        data-testid={`arena-rank-badge-${row.model_family}`}
                        className={
                          'moss-pill h-5 shrink-0 px-1.5 text-[0.75rem] ' +
                          (isChampion ? 'moss-pill--info' : '')
                        }
                      >
                        #{row.rank}
                      </span>
                      <span className="truncate font-sans text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                        {formatArenaModelLabel(row.model_family)}
                      </span>
                      {row.statistical_baseline && (
                        <span className="chip chip--quiet shrink-0 px-1.5 py-0 text-[0.75rem]">
                          {t('pred.arenaStatTag')}
                        </span>
                      )}
                      {isActive && (
                        <span className="shrink-0 text-[0.75rem] font-medium text-[var(--accent-text)]">
                          · {t('pred.arenaActiveChip')}
                        </span>
                      )}
                    </div>
                    <span className="num shrink-0 text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                      {t('pred.arenaHitLabel')} {fmtShare(row.dir_acc)}
                    </span>
                  </div>
                  <div className="moss-bar-track">
                    <div
                      className={'moss-bar-fill ' + (isChampion ? 'moss-bar-fill--lime' : '')}
                      style={{ width: `${scorePct}%` }}
                    />
                  </div>
                  <div className="moss-arena-card__meta">
                    <span>
                      {t('pred.arenaP80Label')}{' '}
                      <strong className="num font-medium text-[var(--ink-soft)]">
                        {fmtShare(row.picp_80)}
                      </strong>
                    </span>
                    <span>·</span>
                    <span>
                      {t('pred.arenaMaeLabel')}{' '}
                      <strong className="num font-medium text-[var(--ink-soft)]">
                        {(row.mae * 100).toFixed(2)}%
                      </strong>
                    </span>
                  </div>
                </button>
              );
            })}
          </div>
        </div>
      ) : lowerView === 'compare' && evaluationRun && evaluationRun.leaderboard.length > 0 ? (
        <div className="moss-pred-arena-wrap">
          <div className="flex items-center justify-between text-[length:var(--text-xs)] num text-[var(--ink-muted)]">
            <span>
              {evaluationRun.fairness_audit.identical_valid_samples
                ? t('pred.fairnessPass', {
                    count: evaluationRun.fairness_audit.common_valid_sample_count,
                  })
                : t('pred.fairnessDiff')}
            </span>
            <span>{evaluationRun.evaluation_id}</span>
          </div>
          <div className="moss-pred-arena-scroll">
            {evaluationRun.leaderboard.map((row, idx) => {
              const accPct =
                row.directional_accuracy != null
                  ? Math.round(row.directional_accuracy * 100)
                  : 50;
              return (
                <div key={row.model_name} className="moss-arena-card">
                  <div className="moss-arena-card__top">
                    <div className="flex min-w-0 items-center gap-1.5">
                      <span
                        className={
                          'moss-pill h-5 shrink-0 px-1.5 text-[0.75rem] ' +
                          (idx === 0 ? 'moss-pill--info' : '')
                        }
                      >
                        #{row.rank}
                      </span>
                      <span className="truncate font-sans text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                        {row.model_name}
                      </span>
                    </div>
                    <span className="num shrink-0 text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                      {row.directional_accuracy != null
                        ? `${t('pred.arenaHitLabel')} ${fmtShare(row.directional_accuracy)}`
                        : '—'}
                    </span>
                  </div>
                  <div className="moss-bar-track">
                    <div
                      className={'moss-bar-fill ' + (idx === 0 ? 'moss-bar-fill--lime' : '')}
                      style={{ width: `${Math.max(12, Math.min(100, accPct))}%` }}
                    />
                  </div>
                  <div className="moss-arena-card__meta">
                    <span>
                      {t('pred.arenaP80Label')}{' '}
                      <strong className="num font-medium text-[var(--ink-soft)]">
                        {row.picp_80 != null ? fmtShare(row.picp_80) : '—'}
                      </strong>
                    </span>
                    <span>·</span>
                    <span>
                      {t('pred.arenaMaeLabel')}{' '}
                      <strong className="num font-medium text-[var(--ink-soft)]">
                        {row.mae != null ? `${(row.mae * 100).toFixed(2)}%` : '—'}
                      </strong>
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      ) : lowerView === 'compare' && onRunArena ? (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-dashed border-[var(--line-strong)] bg-[var(--surface-sunk)] px-3 py-2"
          data-testid="arena-empty-guide"
        >
          <div className="flex min-w-0 flex-col gap-0.5">
            <span className="text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
              {t('pred.arenaEmptyGuideTitle')}
            </span>
            <span className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
              {t('pred.arenaEmptyGuideEta')}
            </span>
          </div>
          <Tooltip content={arenaDisabledReason} disabled={!arenaEmptyDisabled} side="top" delayMs={60}>
            <button
              type="button"
              className="btn btn--primary h-7 shrink-0 px-2.5 text-[length:var(--text-xs)]"
              data-testid="arena-empty-run-btn"
              aria-disabled={arenaEmptyDisabled}
              onClick={() => {
                if (arenaEmptyDisabled) return;
                onRunArena?.();
              }}
            >
              {isRunningArena ? <RefreshCw size={11} className="spin" /> : null}
              <span>
                {isRunningArena ? t('pred.runningArenaBtn') : t('pred.runArenaBtn')}
              </span>
            </button>
          </Tooltip>
        </div>
      ) : (
        <>
          {walkForward ? (
            <>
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
              <div
                className="text-[length:var(--text-xs)] text-[var(--ink-faint)] num"
                data-testid="pred-eval-scope-note"
              >
                {t('pred.evalScopeNote')}
                {prediction?.train_date_range?.[0] && prediction?.train_date_range?.[1]
                  ? ` · ${prediction.train_date_range[0]} ~ ${prediction.train_date_range[1]}`
                  : ''}
              </div>
            </>
          ) : (
            <div className="font-sans text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-faint)]">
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
                  <span
                    className="truncate text-[length:var(--text-xs)] text-[var(--ink-soft)]"
                    title={name}
                  >
                    {formatFeatureLabel(name, locale)}
                  </span>
                  <div className="moss-bar-track">
                    <div
                      className={'moss-bar-fill ' + (idx === 0 ? 'moss-bar-fill--lime' : '')}
                      style={{ width: `${(weight / maxFeature) * 100}%` }}
                    />
                  </div>
                  <span className="num text-[length:var(--text-xs)] text-[var(--ink)]">
                    {(weight * 100).toFixed(1)}%
                  </span>
                </div>
              ))}
            </div>
          )}

          {!walkForward && !hasCompareLeaderboard && onRunArena && (
            <div
              className="mt-1 flex flex-wrap items-center justify-between gap-2 rounded-md border border-dashed border-[var(--line-strong)] bg-[var(--surface-sunk)] px-3 py-2"
              data-testid="arena-empty-guide"
            >
              <div className="flex min-w-0 flex-col gap-0.5">
                <span className="text-[length:var(--text-xs)] font-semibold text-[var(--ink)]">
                  {t('pred.arenaEmptyGuideTitle')}
                </span>
                <span className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
                  {t('pred.arenaEmptyGuideEta')}
                </span>
              </div>
              <Tooltip content={arenaDisabledReason} disabled={!arenaEmptyDisabled} side="top" delayMs={60}>
                <button
                  type="button"
                  className="btn btn--primary h-7 shrink-0 px-2.5 text-[length:var(--text-xs)]"
                  data-testid="arena-empty-run-btn"
                  aria-disabled={arenaEmptyDisabled}
                  onClick={() => {
                    if (arenaEmptyDisabled) return;
                    onRunArena?.();
                  }}
                >
                  {isRunningArena ? <RefreshCw size={11} className="spin" /> : null}
                  <span>
                    {isRunningArena ? t('pred.runningArenaBtn') : t('pred.runArenaBtn')}
                  </span>
                </button>
              </Tooltip>
            </div>
          )}
        </>
      )}
    </div>
  );
};
