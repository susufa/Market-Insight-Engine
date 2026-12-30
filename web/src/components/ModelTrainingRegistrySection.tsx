import React from 'react';
import { Star, Trash2 } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type { MlModelRecord } from '../types';

export interface ModelTrainingRegistrySectionProps {
  models: MlModelRecord[];
  familyDisplay: Record<string, string>;
  showAllSymbols: boolean;
  onToggleShowAllSymbols: (checked: boolean) => void;
  busyActionId: string | null;
  confirmDeleteId: string | null;
  isTaskRunning: boolean;
  onPruneModels: () => void;
  onSetDefault: (modelId: string) => void;
  onDeleteModel: (modelId: string) => void;
  onConfirmDeleteChange: (modelId: string | null) => void;
}

function extractNumMetric(metrics: MlModelRecord['metrics_json'], key: string): number | null {
  if (!metrics || typeof metrics !== 'object') return null;
  const val = (metrics as Record<string, unknown>)[key];
  return typeof val === 'number' && Number.isFinite(val) ? val : null;
}

export const ModelTrainingRegistrySection: React.FC<ModelTrainingRegistrySectionProps> = ({
  models,
  familyDisplay,
  showAllSymbols,
  onToggleShowAllSymbols,
  busyActionId,
  confirmDeleteId,
  isTaskRunning,
  onPruneModels,
  onSetDefault,
  onDeleteModel,
  onConfirmDeleteChange,
}) => {
  const { t } = useI18n();

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="eyebrow">{t('train.inventoryHeader')}</span>
        <div className="flex items-center gap-2.5">
          <button
            type="button"
            data-testid="prune-models-btn"
            className="btn btn--ghost h-7 whitespace-nowrap px-2.5 text-[length:var(--text-xs)]"
            onClick={onPruneModels}
            disabled={busyActionId !== null || isTaskRunning || models.length === 0}
          >
            <Trash2 size={11} />
            <span>
              {busyActionId === '__prune__' ? t('train.pruningBtn') : t('train.pruneBtn')}
            </span>
          </button>
          <label className="flex cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
            <input
              type="checkbox"
              className="checkbox"
              checked={showAllSymbols}
              onChange={(e) => onToggleShowAllSymbols(e.target.checked)}
            />
            <span>{t('train.showAllSymbols')}</span>
          </label>
        </div>
      </div>

      {models.length === 0 ? (
        <div className="rounded-lg border border-dashed border-[var(--hairline)] px-4 py-6 text-center text-[length:var(--text-xs)] text-[var(--ink-muted)]">
          {t('train.emptyRegistry')}
        </div>
      ) : (
        <div className="max-h-[240px] overflow-y-auto overflow-x-hidden rounded-lg border border-[var(--hairline)]">
          <table className="w-full table-fixed border-collapse text-left font-sans text-[length:var(--text-xs)]">
            <thead className="sticky top-0 z-10 border-b border-[var(--line)] bg-[var(--surface)] text-[length:var(--text-xs)] uppercase tracking-wide text-[var(--ink-muted)]">
              <tr>
                <th className="w-[25%] sticky top-0 z-10 whitespace-nowrap bg-[var(--surface)] px-2.5 py-2 shadow-[inset_0_-1px_0_var(--line)]">{t('train.colModel')}</th>
                <th className="w-[8%] sticky top-0 z-10 whitespace-nowrap bg-[var(--surface)] px-2 py-2 shadow-[inset_0_-1px_0_var(--line)]">{t('train.colHorizon')}</th>
                <th className="w-[25%] sticky top-0 z-10 whitespace-nowrap bg-[var(--surface)] px-2 py-2 shadow-[inset_0_-1px_0_var(--line)]">{t('train.colOos')}</th>
                <th className="w-[15%] sticky top-0 z-10 whitespace-nowrap bg-[var(--surface)] px-2 py-2 pr-3 shadow-[inset_0_-1px_0_var(--line)]">{t('train.colSha')}</th>
                <th className="w-[27%] sticky top-0 z-10 whitespace-nowrap bg-[var(--surface)] px-2.5 py-2 text-right shadow-[inset_0_-1px_0_var(--line)]">{t('train.colActions')}</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--hairline)]">
              {models.map((mdl) => {
                const dirAcc = extractNumMetric(mdl.metrics_json, 'dir_acc');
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
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium text-[var(--ink)]">
                          {familyDisplay[mdl.model_family] ?? mdl.model_family.toUpperCase()}
                        </span>
                        {showAllSymbols && mdl.symbol && (
                          <span className="chip chip--quiet num">{mdl.symbol}</span>
                        )}
                        {mdl.is_default && (
                          <span className="chip chip--ok text-[length:var(--text-xs)]">
                            <Star size={9} />
                            {t('train.defaultBadge')}
                          </span>
                        )}
                        {mdl.adj_type && (
                          <span className="chip chip--quiet px-1.5 py-0 text-[length:var(--text-xs)]">
                            {mdl.adj_type.toUpperCase()}
                          </span>
                        )}
                        {typeof mdl.write_epoch === 'number' && (
                          <span className="text-[length:var(--text-xs)] num text-[var(--ink-faint)]">
                            {t('train.epochLabel', { epoch: mdl.write_epoch })}
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 num font-medium">{mdl.horizon}D</td>
                    <td className="whitespace-nowrap px-2 py-2 num text-[var(--ink-soft)]">
                      {dirAcc !== null ? `${t('train.oosHitLabel')} ${(dirAcc * 100).toFixed(1)}%` : '—'}
                      {picp80 !== null ? ` · ${t('train.oosCovLabel')} ${(picp80 * 100).toFixed(0)}%` : ''}
                    </td>
                    <td className="whitespace-nowrap px-2 py-2 pr-3 font-mono text-[length:var(--text-xs)] text-[var(--ink-muted)]">
                      {mdl.sha256 ? mdl.sha256.slice(0, 10) : '—'}
                    </td>
                    <td className="whitespace-nowrap px-2.5 py-2 text-right">
                      <div className="inline-flex items-center justify-end gap-2">
                        {!mdl.is_default && (
                          <button
                            type="button"
                            data-testid={`set-default-${mdl.model_id}`}
                            className="btn btn--ghost h-6 shrink-0 whitespace-nowrap px-2 text-[length:var(--text-xs)]"
                            onClick={() => onSetDefault(mdl.model_id)}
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
                              className="btn btn--ghost h-6 shrink-0 whitespace-nowrap border-market-red/50 px-2 text-[length:var(--text-xs)] text-market-red"
                              onClick={() => onDeleteModel(mdl.model_id)}
                              disabled={isBusy}
                            >
                              {t('train.confirmDeleteBtn')}
                            </button>
                            <button
                              type="button"
                              className="btn btn--ghost h-6 shrink-0 whitespace-nowrap px-2 text-[length:var(--text-xs)]"
                              onClick={() => onConfirmDeleteChange(null)}
                              disabled={isBusy}
                            >
                              {t('train.cancelDeleteBtn')}
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            data-testid={`delete-model-${mdl.model_id}`}
                            className="btn btn--ghost h-6 shrink-0 whitespace-nowrap px-2 text-[length:var(--text-xs)] text-[var(--ink-muted)] hover:text-market-red"
                            onClick={() => onConfirmDeleteChange(mdl.model_id)}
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
  );
};
