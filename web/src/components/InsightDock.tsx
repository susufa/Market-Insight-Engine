import React, { useEffect, useRef, useState } from 'react';
import {
  Layers,
  PieChart,
  TrendingUp,
  ShieldCheck,
  CheckCircle2,
  ArrowUpRight,
  ArrowDownRight,
  Database,
  Trash2,
  Zap,
  RefreshCw,
  BarChart2,
} from 'lucide-react';
import { FundamentalsTab } from './FundamentalsTab';
import { fetchQualitySummary, fetchStorageStats, pruneIntradayStorage } from '../api';
import type {
  BreadthReport,
  ColorScheme,
  IndicatorRow,
  QualitySummaryResponse,
  QuoteResponse,
  RelativePerformance,
  SectorSummary,
  Security,
  SettingsTabId,
  StorageStatsResponse,
} from '../types';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import {
  clamp,
  fmtAmount,
  fmtDate,
  fmtPct,
  fmtPrice,
  fmtShare,
  fmtVolume,
  pctFromRatio,
  tone,
} from '../lib/format';
import {
  formatDataOriginLabel,
  formatGateValueLabel,
  formatMarketLabel,
  formatQualityStatusLabel,
} from '../lib/labels';

export type DockTabId = 'breadth' | 'overview' | 'relative' | 'governance' | 'fundamentals';
export type TabId = DockTabId;
export const DOCK_HEIGHT_STORAGE_KEY = 'mie.dockHeight';

export function readStoredDockHeight(): number | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      const raw = window.localStorage.getItem(DOCK_HEIGHT_STORAGE_KEY);
      if (!raw) return null;
      const num = Number(raw);
      if (Number.isFinite(num) && num >= 192 && num <= 960) {
        return Math.round(num);
      }
    }
  } catch {
    /* ignore storage unavailability */
  }
  return null;
}

export function writeStoredDockHeight(height: number | null): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      if (height === null) {
        window.localStorage.removeItem(DOCK_HEIGHT_STORAGE_KEY);
      } else {
        window.localStorage.setItem(DOCK_HEIGHT_STORAGE_KEY, String(Math.round(height)));
      }
    }
  } catch {
    /* ignore storage quota / private mode */
  }
}

interface InsightDockProps {
  quote: QuoteResponse | null;
  security?: Security;
  breadth: BreadthReport | null;
  sectors: SectorSummary[];
  relative: RelativePerformance | null;
  latestIndicator: IndicatorRow | null;
  colorScheme: ColorScheme;
  qualityStatus: string;
  isCached: boolean;
  dataOrigin: string;
  sourceInterface: string;
  totalBars: number;
  activeTab?: DockTabId;
  onTabChange?: (tab: DockTabId) => void;
  isLoadingDockData?: boolean;
  onRefreshDockData?: () => void;
  onOpenSettings?: (tab?: SettingsTabId) => void;
}

const SHOW_FUNDAMENTALS_TAB = false;

const ALL_TABS: Array<{ id: DockTabId; index: string; labelKey: TranslationKey; icon: React.ReactNode }> = [
  { id: 'breadth', index: '01', labelKey: 'dock.tab.breadth', icon: <PieChart size={12} /> },
  { id: 'overview', index: '02', labelKey: 'dock.tab.overview', icon: <Layers size={12} /> },
  { id: 'relative', index: '03', labelKey: 'dock.tab.relative', icon: <TrendingUp size={12} /> },
  { id: 'governance', index: '04', labelKey: 'dock.tab.governance', icon: <ShieldCheck size={12} /> },
  { id: 'fundamentals', index: '05', labelKey: 'dock.tab.fundamentals', icon: <BarChart2 size={12} /> },
];

const TABS = ALL_TABS.filter((item) => SHOW_FUNDAMENTALS_TAB || item.id !== 'fundamentals');

const TONE_UP_DOWN = (value: number | null | undefined, _upIsRed?: boolean) => {
  const tVal = tone(value);
  return tVal;
};

export const InsightDock: React.FC<InsightDockProps> = ({
  quote,
  security,
  breadth,
  sectors,
  relative,
  latestIndicator,
  colorScheme,
  qualityStatus,
  isCached,
  dataOrigin,
  sourceInterface,
  totalBars,
  activeTab,
  onTabChange,
  isLoadingDockData = false,
  onRefreshDockData,
  onOpenSettings,
}) => {
  const { t } = useI18n();
  const [internalTab, setInternalTab] = useState<DockTabId>('breadth');
  const tab = activeTab ?? internalTab;
  const setTab = (next: DockTabId) => {
    setInternalTab(next);
    onTabChange?.(next);
  };
  const sectionRef = useRef<HTMLElement | null>(null);
  const tabRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const [customHeight, setCustomHeight] = useState<number | null>(() => readStoredDockHeight());
  const [resizing, setResizing] = useState(false);
  const upIsRed = colorScheme !== 'INTL';

  useEffect(() => {
    const drawer = sectionRef.current?.closest('.moss-dock-drawer') as HTMLElement | null;
    if (!drawer) return;
    if (customHeight !== null) {
      drawer.style.setProperty('--dock-height', `${customHeight}px`);
      drawer.style.setProperty('--dock-max-height', '62vh');
    } else {
      drawer.style.removeProperty('--dock-height');
      drawer.style.removeProperty('--dock-max-height');
    }
  }, [customHeight]);

  const handleResizeMouseDown = (event: React.MouseEvent<HTMLDivElement>) => {
    if (event.button !== 0 || typeof window === 'undefined') return;
    event.preventDefault();
    const drawer = sectionRef.current?.closest('.moss-dock-drawer') as HTMLElement | null;
    const startHeight =
      customHeight ?? (drawer ? Math.round(drawer.getBoundingClientRect().height) : 260);
    const startY = event.clientY;
    const maxAllowed = Math.max(240, Math.round(window.innerHeight * 0.6));
    let latestHeight = clamp(startHeight, 192, maxAllowed);
    setResizing(true);

    const onMouseMove = (moveEv: MouseEvent) => {
      const next = clamp(Math.round(startHeight + (startY - moveEv.clientY)), 192, maxAllowed);
      latestHeight = next;
      setCustomHeight(next);
    };
    const onMouseUp = () => {
      setResizing(false);
      writeStoredDockHeight(latestHeight);
      window.removeEventListener('mousemove', onMouseMove);
      window.removeEventListener('mouseup', onMouseUp);
    };
    window.addEventListener('mousemove', onMouseMove);
    window.addEventListener('mouseup', onMouseUp);
  };

  const handleResetDockHeight = () => {
    setCustomHeight(null);
    writeStoredDockHeight(null);
  };

  const onTabKey = (event: React.KeyboardEvent<HTMLButtonElement>, index: number) => {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
    event.preventDefault();
    const next =
      event.key === 'ArrowRight'
        ? (index + 1) % TABS.length
        : (index - 1 + TABS.length) % TABS.length;
    setTab(TABS[next].id);
    tabRefs.current[next]?.focus();
  };

  const high = quote?.high ?? null;
  const low = quote?.low ?? null;
  const prevClose = quote?.prev_close ?? null;
  const amplitude =
    high !== null && low !== null && prevClose !== null && prevClose > 0
      ? ((high - low) / prevClose) * 100
      : null;
  const vwap =
    quote && quote.volume > 0 && quote.amount > 0 ? quote.amount / quote.volume : null;

  return (
    <section ref={sectionRef} className="dock" aria-label={t('dock.aria')}>
      <div
        className="moss-dock-resize-handle"
        data-testid="dock-resize-handle"
        data-dragging={resizing ? 'true' : 'false'}
        role="separator"
        aria-orientation="horizontal"
        aria-label={t('dock.resizeHandleAria')}
        title={t('dock.resizeHandleAria')}
        onMouseDown={handleResizeMouseDown}
        onDoubleClick={handleResetDockHeight}
      >
        <span className="moss-dock-resize-grip" aria-hidden="true" />
      </div>
      <div className="dock__tabs" role="tablist" aria-label={t('dock.tabsAria')}>
        {TABS.map((item, index) => (
          <button
            type="button"
            key={item.id}
            role="tab"
            ref={(node) => {
              tabRefs.current[index] = node;
            }}
            aria-selected={tab === item.id}
            aria-controls={'dock-panel-' + item.id}
            id={'dock-tab-' + item.id}
            data-testid={'dock-tab-' + item.id}
            tabIndex={tab === item.id ? 0 : -1}
            className="dock-tab"
            data-active={tab === item.id}
            onClick={() => setTab(item.id)}
            onKeyDown={(event) => onTabKey(event, index)}
          >
            <span className="dock-tab__index">{item.index}</span>
            {item.icon}
            <span>{t(item.labelKey)}</span>
          </button>
        ))}
        <div className="ml-auto hidden shrink-0 items-center gap-2 py-1 pl-3 lg:flex">
          <span className="eyebrow">{security?.symbol ?? '—'}</span>
          <span className="text-warm-300">/</span>
          <span className="eyebrow">{security?.asset_type ?? 'stock'}</span>
          <span className="text-warm-300">/</span>
          <span className="eyebrow">{t('dock.barsCount', { count: totalBars })}</span>
        </div>
      </div>

      <div
        className="dock__body"
        role="tabpanel"
        id={'dock-panel-' + tab}
        aria-labelledby={'dock-tab-' + tab}
        key={tab}
      >
        {tab === 'overview' && (
          <Overview
            quote={quote}
            latest={latestIndicator}
            amplitude={amplitude}
            vwap={vwap}
            security={security}
          />
        )}
        {tab === 'breadth' && (
          <Breadth
            breadth={breadth}
            sectors={sectors}
            upIsRed={upIsRed}
            isLoading={isLoadingDockData}
            onRefresh={onRefreshDockData}
          />
        )}
        {tab === 'relative' && <Relative relative={relative} upIsRed={upIsRed} />}
        {tab === 'governance' && (
          <Governance
            qualityStatus={qualityStatus}
            isCached={isCached}
            dataOrigin={dataOrigin}
            sourceInterface={sourceInterface}
            onOpenSettings={onOpenSettings}
          />
        )}
        {SHOW_FUNDAMENTALS_TAB && tab === 'fundamentals' && (
          <FundamentalsTab symbol={security?.symbol ?? ''} />
        )}
      </div>
    </section>
  );
};

/* -------------------------------------------------------------------------- */
/* Panels                                                                     */
/* -------------------------------------------------------------------------- */

interface OverviewProps {
  quote: QuoteResponse | null;
  latest: IndicatorRow | null;
  amplitude: number | null;
  vwap: number | null;
  security?: Security;
}

const Overview: React.FC<OverviewProps> = ({ quote, latest, amplitude, vwap, security }) => {
  const { locale, t } = useI18n();
  const price = quote?.last_price ?? null;
  const low = quote?.low ?? null;
  const high = quote?.high ?? null;
  const position =
    price !== null && low !== null && high !== null && high > low
      ? clamp(((price - low) / (high - low)) * 100, 0, 100)
      : null;

  const stats = [
    { label: t('dock.ov.amp'), value: amplitude === null ? '—' : amplitude.toFixed(2) + '%', hint: t('dock.ov.ampHint') },
    { label: t('dock.ov.vwap'), value: fmtPrice(vwap), hint: t('dock.ov.vwapHint') },
    { label: t('dock.ov.prevClose'), value: fmtPrice(quote?.prev_close), hint: t('dock.ov.prevCloseHint') },
    {
      label: t('dock.ov.market'),
      value:
        formatMarketLabel(security?.market ?? 'CN_A', locale) +
        ' / ' +
        (security?.currency ?? 'CNY'),
      hint: t('dock.ov.marketHint'),
    },
    { label: t('dock.ov.rsi'), value: fmtPrice(latest?.rsi_14, 1), hint: t('dock.ov.rsiHint') },
    { label: t('dock.ov.atr'), value: fmtPrice(latest?.atr_14), hint: t('dock.ov.atrHint') },
  ];

  const groups: Array<{ title: string; rows: Array<{ k: string; v: string }> }> = [
    {
      title: t('dock.ov.maGroup'),
      rows: [
        { k: 'MA5', v: fmtPrice(latest?.ma_5) },
        { k: 'MA10', v: fmtPrice(latest?.ma_10) },
        { k: 'MA20', v: fmtPrice(latest?.ma_20) },
        { k: 'MA60', v: fmtPrice(latest?.ma_60) },
      ],
    },
    {
      title: 'MACD (12,26,9)',
      rows: [
        { k: 'DIF', v: fmtPrice(latest?.macd_dif, 3) },
        { k: 'DEA', v: fmtPrice(latest?.macd_dea, 3) },
        { k: 'HIST', v: fmtPrice(latest?.macd_hist, 3) },
      ],
    },
    {
      title: 'KDJ (9,3,3)',
      rows: [
        { k: 'K', v: fmtPrice(latest?.kdj_k, 1) },
        { k: 'D', v: fmtPrice(latest?.kdj_d, 1) },
        { k: 'J', v: fmtPrice(latest?.kdj_j, 1) },
      ],
    },
    {
      title: 'BOLL (20,2)',
      rows: [
        { k: 'UP', v: fmtPrice(latest?.boll_upper) },
        { k: 'MID', v: fmtPrice(latest?.boll_mid) },
        { k: 'LOW', v: fmtPrice(latest?.boll_lower) },
      ],
    },
  ];

  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-col gap-1.5" data-testid="dock-overview-intraday-range">
        <div className="flex items-center justify-between text-[length:var(--text-xs)] num text-[var(--ink-faint)]">
          <span>{t('wl.intradayLow', { value: fmtPrice(low) })}</span>
          <span>{t('wl.currentPrice', { value: fmtPrice(price) })}</span>
          <span>{t('wl.intradayHigh', { value: fmtPrice(high) })}</span>
        </div>
        <div className="range-track">
          <div className="range-fill" style={{ width: `${position ?? 0}%` }} />
          {position !== null && (
            <div className="range-marker" style={{ left: `${position}%` }} />
          )}
        </div>
      </div>

      <div className="panel-grid panel-grid--2">
        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="eyebrow">{t('dock.ov.header')}</span>
            <span className="eyebrow">{fmtDate(quote?.ts)}</span>
          </div>
          <div className="stat-grid">
            {stats.map((s) => (
              <div className="stat" key={s.label}>
                <span className="eyebrow">{s.label}</span>
                <span className="stat__v">{s.value}</span>
                <span className="stat__hint">{s.hint}</span>
              </div>
            ))}
          </div>
          <div className="code-line">
            {t('dock.ov.tapeNote', {
              volume: fmtVolume(quote?.volume, locale),
              amount: fmtAmount(quote?.amount, locale, security?.currency ?? quote?.currency ?? 'CNY'),
            })}
          </div>
        </div>

        <div className="flex flex-col gap-2">
          <div className="flex items-center justify-between">
            <span className="eyebrow">{t('dock.ov.indHeader')}</span>
            <span className="eyebrow">{t('dock.ov.indBoundary')}</span>
          </div>
          {!latest ? (
            <div className="panel-empty">
              <span className="text-[length:var(--text-xs)] font-medium text-warm-600">{t('dock.ov.indEmptyTitle')}</span>
              <span className="text-[length:var(--text-xs)] text-warm-400">
                {t('dock.ov.indEmptyDesc')}
              </span>
            </div>
          ) : (
            <div className="grid grid-cols-2 gap-x-4 gap-y-1 lg:grid-cols-4">
              {groups.map((group) => (
                <div key={group.title} className="flex flex-col">
                  <span className="eyebrow mb-1">{group.title}</span>
                  <div className="ledger">
                    {group.rows.map((row) => (
                      <div className="ledger-row" key={row.k}>
                        <span className="ledger-row__k">{row.k}</span>
                        <span className="ledger-row__v">{row.v}</span>
                      </div>
                    ))}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
};

interface BreadthProps {
  breadth: BreadthReport | null;
  sectors: SectorSummary[];
  upIsRed: boolean;
  isLoading?: boolean;
  onRefresh?: () => void;
}

const Breadth: React.FC<BreadthProps> = ({
  breadth,
  sectors,
  upIsRed,
  isLoading = false,
  onRefresh,
}) => {
  const { t } = useI18n();
  const upClass = 'up';
  const downClass = 'down';
  void upIsRed;

  return (
    <div className="panel-grid panel-grid--2">
      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <span className="eyebrow">{t('dock.br.header')}</span>
          <div className="flex items-center gap-2">
            <span className="eyebrow">{breadth ? fmtDate(breadth.trade_date) : '—'}</span>
            {onRefresh && (
              <button
                type="button"
                className="btn h-6 px-1.5 text-[length:var(--text-xs)]"
                data-testid="dock-breadth-refresh-btn"
                disabled={isLoading}
                onClick={onRefresh}
                title={t('top.refreshAria')}
                aria-label={t('top.refreshAria')}
              >
                <RefreshCw size={11} className={isLoading ? 'animate-spin' : ''} />
              </button>
            )}
          </div>
        </div>

        {!breadth ? (
          <div className="panel-empty">
            <span className="text-[length:var(--text-xs)] font-medium text-warm-600">{t('dock.br.emptyTitle')}</span>
            <span className="text-[length:var(--text-xs)] text-warm-400">
              {t('dock.br.emptyDesc')}
            </span>
          </div>
        ) : (
          <div className="flex flex-col gap-2">
            <div className="flex items-baseline justify-between">
              <span className="text-[length:var(--text-xs)] text-warm-600">
                {t('dock.br.coverage')} <b className="num text-warm-900">{fmtShare(breadth.coverage_rate)}</b>
                <span className="text-warm-400">
                  {' '}
                  {t('dock.br.countsDetail', {
                    active: breadth.active_traded_count,
                    suspended: breadth.suspended_count,
                    missing: breadth.missing_count,
                  })}
                </span>
              </span>
              <span className="eyebrow">
                {t('dock.br.universeCount', { count: breadth.total_universe_count })}
              </span>
            </div>

            <div className="ratio-bar">
              <div
                className="ratio-bar__up"
                style={{ width: (breadth.advance_ratio * 100).toFixed(2) + '%' }}
                title={t('dock.br.upTitle', { count: breadth.advance_count })}
              />
              <div
                className="ratio-bar__flat"
                style={{
                  width:
                    (
                      (breadth.flat_count / Math.max(1, breadth.active_traded_count)) * 100
                    ).toFixed(2) + '%',
                }}
                title={t('dock.br.flatTitle', { count: breadth.flat_count })}
              />
              <div
                className="ratio-bar__down"
                style={{ width: (breadth.decline_ratio * 100).toFixed(2) + '%' }}
                title={t('dock.br.downTitle', { count: breadth.decline_count })}
              />
            </div>

            <div className="grid grid-cols-3 gap-2">
              <div className="flex items-center gap-1 text-[length:var(--text-xs)]">
                <ArrowUpRight size={12} className={upClass} />
                <span className={upClass + ' num font-semibold'}>{breadth.advance_count}</span>
                <span className="text-warm-400 num">
                  {fmtShare(breadth.advance_ratio)} · {t('dock.br.limitUp', { count: breadth.limit_up_count })}
                </span>
              </div>
              <div className="flex items-center gap-1 text-[length:var(--text-xs)]">
                <span className="num text-warm-600">{breadth.flat_count}</span>
                <span className="text-warm-400">{t('dock.br.flat')}</span>
              </div>
              <div className="flex items-center justify-end gap-1 text-[length:var(--text-xs)]">
                <ArrowDownRight size={12} className={downClass} />
                <span className={downClass + ' num font-semibold'}>{breadth.decline_count}</span>
                <span className="text-warm-400 num">
                  {fmtShare(breadth.decline_ratio)} · {t('dock.br.limitDown', { count: breadth.limit_down_count })}
                </span>
              </div>
            </div>

            <div className="flex items-center gap-3 text-[length:var(--text-xs)] num text-warm-500">
              <span>
                {t('dock.br.median')}{' '}
                <b className={TONE_UP_DOWN(breadth.median_change_pct, upIsRed)}>
                  {breadth.median_change_pct.toFixed(2)}%
                </b>
              </span>
              <span className="text-warm-300">|</span>
              <span>
                {t('dock.br.weightedMean')}{' '}
                <b className={TONE_UP_DOWN(breadth.mean_change_pct, upIsRed)}>
                  {breadth.mean_change_pct.toFixed(2)}%
                </b>
              </span>
            </div>
          </div>
        )}
      </div>

      <div className="flex min-w-0 flex-col gap-2">
        <div className="flex items-center justify-between">
          <span className="eyebrow">{t('dock.sec.header')}</span>
          <span className="eyebrow">{t('dock.sec.bench')}</span>
        </div>
        {sectors.length === 0 ? (
          <div className="panel-empty">
            <span className="text-[length:var(--text-xs)] font-medium text-warm-600">{t('dock.sec.emptyTitle')}</span>
            <span className="text-[length:var(--text-xs)] text-warm-400">
              {t('dock.sec.emptyDesc')}
            </span>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="table">
              <thead>
                <tr>
                  <th>{t('dock.sec.colSector')}</th>
                  <th>{t('dock.sec.colCount')}</th>
                  <th className="t-right">{t('dock.sec.colChange')}</th>
                  <th className="t-right">{t('dock.sec.colRs')}</th>
                  <th>{t('dock.sec.colTop')}</th>
                  <th>{t('dock.sec.colWorst')}</th>
                </tr>
              </thead>
              <tbody>
                {sectors.slice(0, 6).map((sector) => (
                  <tr key={sector.sector_name}>
                    <td className="t-name">{sector.sector_name}</td>
                    <td className="text-warm-500">{sector.constituent_count}</td>
                    <td className={'t-right font-semibold ' + TONE_UP_DOWN(sector.avg_change_pct, upIsRed)}>
                      {fmtPct(sector.avg_change_pct)}
                    </td>
                    <td className="t-right">
                      <span className="inline-flex items-center gap-1.5">
                        <span
                          className="spark-track"
                          style={{ width: '2.6rem', display: 'inline-flex' }}
                        >
                          <span
                            className="spark-fill"
                            style={{
                              width:
                                Math.min(100, Math.abs(sector.relative_strength_vs_bench) * 8) + '%',
                              background:
                                sector.relative_strength_vs_bench >= 0
                                  ? 'var(--up)'
                                  : 'var(--down)',
                            }}
                          />
                        </span>
                        <span className={TONE_UP_DOWN(sector.relative_strength_vs_bench, upIsRed)}>
                          {fmtPct(sector.relative_strength_vs_bench)}
                        </span>
                      </span>
                    </td>
                    <td className="t-name">
                      {sector.top_performer}{' '}
                      <span className="text-[0.75rem] text-warm-400">
                        {fmtPct(sector.top_performer_pct, 1)}
                      </span>
                    </td>
                    <td className="t-name">
                      {sector.worst_performer}{' '}
                      <span className="text-[0.75rem] text-warm-400">
                        {fmtPct(sector.worst_performer_pct, 1)}
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
};

interface RelativeProps {
  relative: RelativePerformance | null;
  upIsRed: boolean;
}

const Relative: React.FC<RelativeProps> = ({ relative, upIsRed }) => {
  const { t } = useI18n();
  if (!relative) {
    return (
      <div className="panel-grid panel-grid--2">
        <div className="panel-empty">
          <span className="text-[length:var(--text-xs)] font-medium text-warm-600">{t('dock.rel.emptyTitle')}</span>
          <span className="text-[length:var(--text-xs)] text-warm-400">
            {t('dock.rel.emptyDesc')}
          </span>
        </div>
      </div>
    );
  }

  const excessTone = TONE_UP_DOWN(relative.cumulative_excess_return, upIsRed);
  const alphaTone = TONE_UP_DOWN(relative.alpha_annualized, upIsRed);

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="eyebrow">
          CAPM · {relative.symbol} vs {relative.benchmark_symbol}
        </span>
        <span className="eyebrow">
          {fmtDate(relative.start_date)} → {fmtDate(relative.end_date)} ·{' '}
          {t('dock.rel.days', { count: relative.sample_count })}
        </span>
      </div>

      <div className="stat-grid moss-rel-grid">
        <div className="stat">
          <span className="eyebrow">{t('dock.rel.beta')}</span>
          <span className="stat__v">{relative.beta.toFixed(3)}</span>
          <span className="stat__hint">{t('dock.rel.betaHint')}</span>
        </div>
        <div className="stat">
          <span className="eyebrow">{t('dock.rel.alpha')}</span>
          <span className={'stat__v ' + alphaTone}>{pctFromRatio(relative.alpha_annualized)}</span>
          <span className="stat__hint">{t('dock.rel.alphaHint')}</span>
        </div>
        <div className="stat">
          <span className="eyebrow">{t('dock.rel.corr')}</span>
          <span className="stat__v">{relative.correlation.toFixed(3)}</span>
          <span className="stat__hint">{t('dock.rel.corrHint')}</span>
        </div>
        <div className="stat">
          <span className="eyebrow">{t('dock.rel.r2')}</span>
          <span className="stat__v">{relative.r_squared.toFixed(3)}</span>
          <span className="stat__hint">{t('dock.rel.r2Hint')}</span>
        </div>
        <div className="stat">
          <span className="eyebrow">{t('dock.rel.stockRetVol')}</span>
          <span className="stat__v">
            {pctFromRatio(relative.stock_annualized_return, 1)} / {pctFromRatio(relative.stock_volatility_annualized, 1)}
          </span>
          <span className="stat__hint">{t('dock.rel.stockRetVolHint')}</span>
        </div>
        <div className="stat">
          <span className="eyebrow">{t('dock.rel.benchRetVol')}</span>
          <span className="stat__v">
            {pctFromRatio(relative.benchmark_annualized_return, 1)} /{' '}
            {pctFromRatio(relative.benchmark_volatility_annualized, 1)}
          </span>
          <span className="stat__hint">{t('dock.rel.benchRetVolHint')}</span>
        </div>
        <div className="stat">
          <span className="eyebrow">{t('dock.rel.excess')}</span>
          <span className={'stat__v ' + excessTone}>
            {pctFromRatio(relative.cumulative_excess_return)}
          </span>
          <span className="stat__hint">{t('dock.rel.excessHint')}</span>
        </div>
      </div>

      <div className="code-line">
        {t('dock.rel.equation')}
      </div>
    </div>
  );
};

const GATE_SPECS: Array<{ titleKey: TranslationKey; value: string; detailKey: TranslationKey }> = [
  { titleKey: 'dock.gov.gate1Title', value: 'ENFORCED', detailKey: 'dock.gov.gate1Detail' },
  { titleKey: 'dock.gov.gate2Title', value: 'ENFORCED', detailKey: 'dock.gov.gate2Detail' },
  { titleKey: 'dock.gov.gate3Title', value: 'ACTIVE', detailKey: 'dock.gov.gate3Detail' },
  { titleKey: 'dock.gov.gate4Title', value: 'WAL', detailKey: 'dock.gov.gate4Detail' },
];

interface GovernanceProps {
  qualityStatus: string;
  isCached: boolean;
  dataOrigin: string;
  sourceInterface: string;
  onOpenSettings?: (tab?: SettingsTabId) => void;
}

const Governance: React.FC<GovernanceProps> = ({
  qualityStatus,
  isCached,
  dataOrigin,
  sourceInterface,
  onOpenSettings,
}) => {
  const { locale, t } = useI18n();
  const [storageStats, setStorageStats] = useState<StorageStatsResponse | null>(null);
  const [dqSummary, setDqSummary] = useState<QualitySummaryResponse | null>(null);
  const [pruningIntraday, setPruningIntraday] = useState(false);
  const [pruneNotice, setPruneNotice] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    Promise.all([fetchStorageStats(), fetchQualitySummary()])
      .then(([st, dq]) => {
        if (!alive) return;
        if (st) setStorageStats(st);
        if (dq) setDqSummary(dq);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  const handlePruneIntraday = async () => {
    if (pruningIntraday) return;
    setPruningIntraday(true);
    setPruneNotice(null);
    try {
      const res = await pruneIntradayStorage(false);
      const freedMb = (res.reclaimed_bytes / (1024 * 1024)).toFixed(2);
      setPruneNotice(
        t('dock.gov.intradayPrunedNotice', {
          deleted: res.deleted_files,
          trimmed: res.trimmed_files,
          mb: freedMb,
        }),
      );
      const refreshed = await fetchStorageStats();
      if (refreshed) setStorageStats(refreshed);
    } catch {
      /* ignore non-fatal prune error in offline preview */
    } finally {
      setPruningIntraday(false);
    }
  };

  const intradayInfo = storageStats?.intraday;
  return (
    <div className="panel-grid panel-grid--2">
      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <span className="eyebrow">{t('dock.gov.gatesHeader')}</span>
          <span
            className={'chip ' + (qualityStatus === 'PASS' ? 'chip--ok' : 'chip--warn')}
            title={qualityStatus}
          >
            <ShieldCheck size={10} />
            {formatQualityStatusLabel(qualityStatus, locale)}
          </span>
        </div>
        <div className="grid grid-cols-1 gap-1.5 sm:grid-cols-2">
          {GATE_SPECS.map((gate) => (
            <div key={gate.titleKey} className="note note--info items-start">
              <CheckCircle2 size={12} className="mt-0.5 shrink-0 text-[var(--info-ink)]" />
              <div className="flex flex-col gap-0.5">
                <span className="flex items-center gap-1.5 text-[length:var(--text-xs)] font-medium text-warm-800">
                  {t(gate.titleKey)}
                  <span
                    className="font-mono text-[length:var(--text-xs)] text-[var(--info-ink)]"
                    title={gate.value}
                  >
                    {formatGateValueLabel(gate.value, locale)}
                  </span>
                </span>
                <span className="text-[length:var(--text-xs)] leading-relaxed text-warm-500">{t(gate.detailKey)}</span>
              </div>
            </div>
          ))}
        </div>
      </div>

      <div className="flex flex-col gap-2">
        <div className="flex items-center justify-between">
          <span className="eyebrow">{t('dock.gov.lineageHeader')}</span>
          <span className="eyebrow">{isCached ? t('dock.gov.lruHit') : t('dock.gov.storeTag')}</span>
        </div>
        <div className="code-line">
          P_ex = (P_cum − D + R × P_r) / (1 + B + R)
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="chip">{t('dock.gov.adjNone')}</span>
          <span className="chip">{t('dock.gov.adjQfq')}</span>
          <span className="chip">{t('dock.gov.adjHfq')}</span>
        </div>

        <div className="ledger">
          <div className="ledger-row">
            <span className="ledger-row__k">
              <Database size={11} className="text-warm-400" />
              {t('dock.gov.originLabel')}
            </span>
            <span className="ledger-row__v" title={dataOrigin || 'unknown'}>
              {formatDataOriginLabel(dataOrigin, locale)}
            </span>
          </div>
          <div className="ledger-row">
            <span className="ledger-row__k">
              <Database size={11} className="text-warm-400" />
              {t('dock.gov.interfaceLabel')}
            </span>
            <span className="ledger-row__v truncate" title={sourceInterface}>
              {sourceInterface || 'local_store'}
            </span>
          </div>
          <div className="ledger-row">
            <span className="ledger-row__k">
              <Zap size={11} className="text-warm-400" />
              {t('dock.gov.cacheLabel')}
            </span>
            <span className="ledger-row__v">
              {isCached ? t('dock.gov.cacheHitVal') : t('dock.gov.cacheStoreVal')}
            </span>
          </div>
          <div className="ledger-row">
            <span className="ledger-row__k">
              <Database size={11} className="text-warm-400" />
              {t('dock.gov.intradayHeader')}
            </span>
            <span className="ledger-row__v flex items-center gap-2" data-testid="intraday-hot-zone-summary">
              <span className="truncate">
                {intradayInfo && intradayInfo.file_count > 0
                  ? t('dock.gov.intradaySummary', {
                      symbols: intradayInfo.symbol_count,
                      files: intradayInfo.file_count,
                      mb: intradayInfo.size_mb.toFixed(2),
                      maxSymbols: intradayInfo.max_symbols,
                      maxMb: intradayInfo.max_total_mb,
                    })
                  : t('dock.gov.intradayEmpty')}
              </span>
              <button
                type="button"
                className="btn btn--ghost h-6 shrink-0 px-2 text-[0.75rem]"
                data-testid="prune-intraday-btn"
                disabled={pruningIntraday}
                onClick={() => void handlePruneIntraday()}
              >
                <Trash2 size={10} />
                {pruningIntraday ? t('dock.gov.intradayPruningBtn') : t('dock.gov.intradayPruneBtn')}
              </button>
            </span>
          </div>
          <div className="ledger-row">
            <span className="ledger-row__k">
              <ShieldCheck size={11} className="text-warm-400" />
              {t('dock.gov.dqSummaryLabel')}
            </span>
            <span className="ledger-row__v flex items-center gap-2" data-testid="dock-dq-summary">
              <span className="num truncate">
                {dqSummary
                  ? t('dock.gov.dqSummaryVal', {
                      pass: dqSummary.pass_count,
                      warn: dqSummary.warning_count,
                      quar: dqSummary.active_quarantine_count,
                    })
                  : '—'}
              </span>
              {onOpenSettings && (
                <button
                  type="button"
                  className="btn btn--ghost h-6 shrink-0 px-2 text-[0.75rem]"
                  data-testid="dock-open-quality-settings"
                  onClick={() => onOpenSettings('quality')}
                >
                  <span>{t('dock.gov.openDqSettingsBtn')}</span>
                </button>
              )}
            </span>
          </div>
        </div>

        {pruneNotice && (
          <div className="note note--info" data-testid="intraday-prune-notice">
            <span>{pruneNotice}</span>
          </div>
        )}

        <div className="note">
          <span>
            {t('dock.gov.note')}
          </span>
        </div>
      </div>
    </div>
  );
};
