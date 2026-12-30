import React from 'react';
import {
  CalendarClock,
  Check,
  ChevronDown,
  ChevronRight,
  Layers,
  Sparkles,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type {
  AcquisitionDateMode,
  AcquisitionPoolName,
  AcquisitionPresetRange,
} from '../types';

export interface DataUpdateStrategyPanelProps {
  currentSymbol: string;
  scope: string;
  poolName: AcquisitionPoolName | null;
  selectedSymbols: string[];
  dateMode: AcquisitionDateMode;
  presetRange: AcquisitionPresetRange;
  showCustomDates: boolean;
  computedDates: { start: string; end: string };
  customStart: string;
  customEnd: string;
  provider: string;
  providerOptions: Array<{ id: string; label: string; open: boolean }>;
  force: boolean;
  presetOptions: Array<{ id: AcquisitionPresetRange }>;
  poolOptions: AcquisitionPoolName[];
  presetLabelKey: (
    id: AcquisitionPresetRange,
  ) => 'update.preset3m' | 'update.preset1y' | 'update.preset3y' | 'update.preset5y';
  poolLabelKey: (
    id: AcquisitionPoolName,
  ) =>
    | 'update.poolWatchlist'
    | 'update.poolHs300'
    | 'update.poolZz500'
    | 'update.poolCyb50'
    | 'update.poolHkCore'
    | 'update.poolUsTech'
    | 'update.poolTwCore'
    | 'update.poolJpCore'
    | 'update.poolKrCore'
    | 'update.poolGlobalIndices';
  onSelectAllHistory: () => void;
  onDateModeChange: (mode: AcquisitionDateMode) => void;
  onPresetRangeChange: (preset: AcquisitionPresetRange) => void;
  onToggleCustomDates: (open: boolean) => void;
  onCustomStartChange: (val: string) => void;
  onCustomEndChange: (val: string) => void;
  onProviderChange: (val: string) => void;
  onForceChange: (val: boolean) => void;
  onSelectPool: (pool: 'current' | AcquisitionPoolName) => void;
}

export const DataUpdateStrategyPanel: React.FC<DataUpdateStrategyPanelProps> = ({
  currentSymbol,
  scope,
  poolName,
  selectedSymbols,
  dateMode,
  presetRange,
  showCustomDates,
  computedDates,
  customStart,
  customEnd,
  provider,
  providerOptions,
  force,
  presetOptions,
  poolOptions,
  presetLabelKey,
  poolLabelKey,
  onSelectAllHistory,
  onDateModeChange,
  onPresetRangeChange,
  onToggleCustomDates,
  onCustomStartChange,
  onCustomEndChange,
  onProviderChange,
  onForceChange,
  onSelectPool,
}) => {
  const { t } = useI18n();

  return (
    <>
      <button
        type="button"
        className="all-action-btn"
        data-active={dateMode === 'all_history'}
        onClick={onSelectAllHistory}
      >
        <span className="flex items-center gap-2">
          <Sparkles size={13} style={{ color: 'var(--accent)' }} />
          <span>{t('update.allHistoryBtn')}</span>
        </span>
        <span className="chk-box" data-checked={dateMode === 'all_history'}>
          {dateMode === 'all_history' && <Check size={11} strokeWidth={3} />}
        </span>
      </button>

      <div className="field">
        <span className="eyebrow">{t('update.strategyLabel')}</span>
        <div className="grid grid-cols-3 gap-1.5">
          <button
            type="button"
            className="range-chip col-span-2"
            data-active={dateMode === 'smart_incremental'}
            onClick={() => {
              onDateModeChange('smart_incremental');
              onToggleCustomDates(false);
            }}
          >
            <span className="flex items-center gap-1 font-medium">
              <CalendarClock size={11} /> {t('update.smartIncTitle')}
            </span>
            <span className="range-chip__hint">{t('update.smartIncHint')}</span>
          </button>
          {presetOptions.map((p) => (
            <button
              type="button"
              key={p.id}
              className="range-chip"
              data-active={dateMode === 'preset' && presetRange === p.id}
              onClick={() => {
                onDateModeChange('preset');
                onPresetRangeChange(p.id);
                onToggleCustomDates(false);
              }}
            >
              <span className="font-medium">{t(presetLabelKey(p.id))}</span>
              <span className="range-chip__hint">{p.id.toUpperCase()}</span>
            </button>
          ))}
        </div>
      </div>

      <div>
        <button
          type="button"
          className="flex w-full items-center justify-between text-[length:var(--text-xs)] text-warm-500 hover:text-warm-900"
          onClick={() => {
            const next = !showCustomDates;
            onToggleCustomDates(next);
            if (next) onDateModeChange('custom');
          }}
        >
          <span className="flex items-center gap-1">
            {showCustomDates ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
            {t('update.customDatesToggle')}
          </span>
          <span className="num text-[0.75rem]">
            {computedDates.start} → {computedDates.end}
          </span>
        </button>

        {showCustomDates && (
          <div className="mt-1.5 grid grid-cols-2 gap-1.5 rounded-[0.45rem] border border-warm-200 bg-warm-100 p-2">
            <label className="field">
              <span className="text-[0.75rem] text-warm-500">{t('update.startDate')}</span>
              <input
                type="date"
                className="input num py-1 text-[length:var(--text-xs)]"
                value={customStart}
                onChange={(e) => {
                  onDateModeChange('custom');
                  onCustomStartChange(e.target.value);
                }}
              />
            </label>
            <label className="field">
              <span className="text-[0.75rem] text-warm-500">{t('update.endDate')}</span>
              <input
                type="date"
                className="input num py-1 text-[length:var(--text-xs)]"
                value={customEnd}
                onChange={(e) => {
                  onDateModeChange('custom');
                  onCustomEndChange(e.target.value);
                }}
              />
            </label>
            <label className="field">
              <span className="text-[0.75rem] text-warm-500">{t('update.prefProvider')}</span>
              <select
                className="select py-1 text-[length:var(--text-xs)]"
                value={provider}
                onChange={(e) => onProviderChange(e.target.value)}
              >
                <option value="auto">{t('update.providerAuto')}</option>
                {providerOptions.map((opt) => (
                  <option key={opt.id} value={opt.id}>
                    {opt.label}
                    {opt.open ? ' [⚠]' : ''}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex items-end gap-1.5 pb-1 text-[length:var(--text-xs)] text-warm-600 cursor-pointer">
              <input
                type="checkbox"
                className="checkbox"
                checked={force}
                onChange={(e) => onForceChange(e.target.checked)}
              />
              {t('update.forceOverwrite')}
            </label>
          </div>
        )}
      </div>

      <div className="field">
        <span className="eyebrow">{t('update.poolSection')}</span>
        <div className="flex flex-wrap gap-1.5">
          <button
            type="button"
            className="pool-chip"
            data-testid="pool-chip-current"
            data-active={
              scope === 'symbols' &&
              selectedSymbols.length === 1 &&
              selectedSymbols[0] === currentSymbol.toUpperCase()
            }
            onClick={() => onSelectPool('current')}
          >
            {t('update.poolCurrent', { symbol: currentSymbol })}
          </button>
          {poolOptions.map((pool) => (
            <button
              type="button"
              key={pool}
              className="pool-chip"
              data-testid={`pool-chip-${pool}`}
              data-active={
                (scope === 'pool' && poolName === pool) ||
                (scope === 'watchlist' && pool === 'watchlist')
              }
              onClick={() => onSelectPool(pool)}
            >
              <Layers size={10} />
              {t(poolLabelKey(pool))}
            </button>
          ))}
        </div>
      </div>
    </>
  );
};
