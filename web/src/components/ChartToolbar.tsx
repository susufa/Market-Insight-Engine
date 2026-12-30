import React from 'react';
import { ChevronDown, RefreshCw, X } from 'lucide-react';
import type { AdjustType, SubChartIndicator, Timeframe } from '../types';
import { useI18n } from '../i18n/I18nContext';
import { Tooltip } from './Tooltip';
import {
  ADJUST_IDS,
  INTRADAY_TIMEFRAMES,
  OVERLAY_IDS,
  SUB_TABS,
  TIMEFRAME_IDS,
  type Overlay,
} from './chartHelpers';

export interface ChartToolbarProps {
  timeframe: Timeframe;
  isIntraday: boolean;
  intradayMenuOpen: boolean;
  intradayMenuRef: React.RefObject<HTMLDivElement | null>;
  onToggleIntradayMenu: () => void;
  onCloseIntradayMenu: () => void;
  onTimeframeChange: (tf: Timeframe) => void;
  showVwap: boolean;
  onToggleVwap: () => void;
  isFetchingIntraday?: boolean;
  intradayRefreshDisabled: boolean;
  intradayRefreshReason: string;
  onFetchIntraday?: () => void;
  adjType: AdjustType;
  onAdjTypeChange: (adj: AdjustType) => void;
  overlay: Overlay;
  onOverlayChange: (oid: Overlay) => void;
  sub: SubChartIndicator;
  onSubChange: (id: SubChartIndicator) => void;
  extraTools?: React.ReactNode;
}

export const ChartToolbar: React.FC<ChartToolbarProps> = ({
  timeframe,
  isIntraday,
  intradayMenuOpen,
  intradayMenuRef,
  onToggleIntradayMenu,
  onCloseIntradayMenu,
  onTimeframeChange,
  showVwap,
  onToggleVwap,
  isFetchingIntraday,
  intradayRefreshDisabled,
  intradayRefreshReason,
  onFetchIntraday,
  adjType,
  onAdjTypeChange,
  overlay,
  onOverlayChange,
  sub,
  onSubChange,
  extraTools,
}) => {
  const { t } = useI18n();

  return (
    <div className="chart-toolbar-primary flex flex-col items-end gap-1.5" data-testid="chart-toolbar">
      <div className="flex flex-wrap items-center justify-end gap-1.5">
        <div
          className="seg seg--compact"
          role="group"
          aria-label={t('chart.tfGroup')}
          data-testid="chart-timeframe-group"
        >
          {TIMEFRAME_IDS.map((tf) => (
            <button
              type="button"
              key={tf}
              className="seg__item"
              data-active={timeframe === tf}
              onClick={() => {
                onCloseIntradayMenu();
                onTimeframeChange(tf);
              }}
            >
              {t(`chart.tf.${tf}`)}
            </button>
          ))}
          <div className="intraday-menu-wrap" ref={intradayMenuRef}>
            <button
              type="button"
              className="seg__item intraday-trigger"
              data-testid="chart-intraday-btn"
              data-active={isIntraday}
              aria-haspopup="menu"
              aria-expanded={intradayMenuOpen}
              title={t('chart.intradayBtnTitle')}
              onClick={onToggleIntradayMenu}
            >
              <span>{isIntraday ? timeframe : t('chart.intradayBtnLabel')}</span>
              <ChevronDown size={10} />
            </button>
            {intradayMenuOpen && (
              <div
                className="intraday-popover"
                role="menu"
                aria-label={t('chart.intradayMenuAria')}
                data-testid="chart-intraday-menu"
              >
                {INTRADAY_TIMEFRAMES.map((itf) => (
                  <button
                    type="button"
                    key={itf}
                    role="menuitemradio"
                    aria-checked={timeframe === itf}
                    data-testid={`chart-intraday-opt-${itf}`}
                    className="intraday-menu-item"
                    data-active={timeframe === itf}
                    onClick={() => {
                      onCloseIntradayMenu();
                      onTimeframeChange(itf);
                    }}
                  >
                    <span>{t(`chart.tf.${itf}`)}</span>
                    <span className="text-[0.75rem] opacity-75">{itf}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        {isIntraday && (
          <div className="flex items-center gap-1">
            <Tooltip content={t('chart.vwapTitle')} side="bottom">
              <button
                type="button"
                className="moss-pill h-[1.48rem] px-2 text-[0.75rem]"
                data-testid="chart-vwap-toggle"
                data-active={showVwap}
                aria-pressed={showVwap}
                onClick={onToggleVwap}
              >
                {t('chart.vwapToggle')}
              </button>
            </Tooltip>
            {onFetchIntraday && (
              <Tooltip
                content={
                  intradayRefreshDisabled
                    ? intradayRefreshReason
                    : t('chart.refreshIntradayTitle', { tf: timeframe })
                }
                side="bottom"
                delayMs={60}
              >
                <button
                  type="button"
                  className="icon-btn"
                  data-testid="chart-intraday-refresh"
                  aria-disabled={intradayRefreshDisabled}
                  aria-label={t('chart.refreshIntradayTitle', { tf: timeframe })}
                  onClick={() => {
                    if (intradayRefreshDisabled) return;
                    onFetchIntraday();
                  }}
                >
                  <RefreshCw size={12} className={isFetchingIntraday ? 'spin' : undefined} />
                </button>
              </Tooltip>
            )}
          </div>
        )}

        <div
          className="seg seg--compact"
          role="group"
          aria-label={t('chart.adjGroup')}
          data-testid="chart-adjust-group"
        >
          {ADJUST_IDS.map((adj) => (
            <button
              type="button"
              key={adj}
              className="seg__item"
              data-active={adjType === adj}
              onClick={() => onAdjTypeChange(adj)}
            >
              {t(`chart.adj.${adj}`)}
            </button>
          ))}
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-end gap-2">
        <div className="toolbar-group">
          <span className="toolbar-label" data-testid="chart-overlay-group-label">
            {t('chart.overlayGroupShort')}
          </span>
          <div className="seg seg--compact" role="group" aria-label={t('chart.overlayGroup')}>
            {OVERLAY_IDS.map((oid) => (
              <button
                type="button"
                key={oid}
                className="seg__item"
                data-active={overlay === oid}
                onClick={() => onOverlayChange(oid)}
              >
                {oid === 'NONE' ? t('chart.overlayNone') : oid}
              </button>
            ))}
          </div>
        </div>

        <div className="toolbar-group">
          <span className="toolbar-label" data-testid="chart-sub-group-label">
            {t('chart.subGroupShort')}
          </span>
          <div className="seg seg--compact" role="group" aria-label={t('chart.subGroup')}>
            {SUB_TABS.map((id) => (
              <button
                type="button"
                key={id}
                className="seg__item"
                data-active={sub === id}
                onClick={() => onSubChange(id)}
              >
                {id}
              </button>
            ))}
          </div>
        </div>
      </div>

      {extraTools && (
        <div className="flex w-full items-center justify-end pt-0.5">
          {extraTools}
        </div>
      )}
    </div>
  );
};

export interface ChartToolsStripProps {
  drawingTool: 'none' | 'hline' | 'trendline' | 'ruler';
  onDrawingToolChange: (tool: 'none' | 'hline' | 'trendline' | 'ruler') => void;
  onClearDrawings: () => void;
  compareSymbol: string;
  onCompareSymbolChange: (sym: string) => void;
}

/**
 * Full-width hairline toolbar strip below the hero header holding drawing tools
 * and symbol comparison input.
 */
export const ChartToolsStrip: React.FC<ChartToolsStripProps> = ({
  drawingTool,
  onDrawingToolChange,
  onClearDrawings,
  compareSymbol,
  onCompareSymbolChange,
}) => {
  const { t } = useI18n();

  return (
    <div className="chart-tools-strip" data-testid="chart-tools-strip">
      <div className="toolbar-group">
        <div className="seg seg--compact" role="group" data-testid="chart-drawing-tools">
          {(['hline', 'trendline', 'ruler'] as const).map((dt) => (
            <button
              key={dt}
              type="button"
              className="seg__item"
              data-active={drawingTool === dt}
              onClick={() => onDrawingToolChange(drawingTool === dt ? 'none' : dt)}
            >
              {dt === 'hline'
                ? t('chart.drawHline')
                : dt === 'trendline'
                  ? t('chart.drawTrendline')
                  : t('chart.drawRuler')}
            </button>
          ))}
          <button type="button" className="seg__item" onClick={onClearDrawings}>
            {t('chart.drawClear')}
          </button>
        </div>
      </div>

      <div className="relative flex items-center">
        <input
          type="text"
          className="input h-[1.6rem] w-48 max-w-full pr-6 pl-2.5 text-[0.75rem]"
          data-testid="chart-compare-input"
          placeholder={t('chart.comparePlaceholder')}
          value={compareSymbol}
          onChange={(e) => onCompareSymbolChange(e.target.value)}
        />
        {compareSymbol && (
          <button
            type="button"
            className="absolute right-1 inline-flex h-5 w-5 items-center justify-center rounded text-[var(--ink-muted)] hover:text-[var(--ink)]"
            aria-label={t('app.dismiss')}
            onClick={() => onCompareSymbolChange('')}
          >
            <X size={11} />
          </button>
        )}
      </div>
    </div>
  );
};
