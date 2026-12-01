import React, { useMemo, useState } from 'react';
import {
  LayoutGrid,
  Sparkles,
  PieChart,
  TrendingUp,
  Layers,
  ShieldCheck,
  ScrollText,
  SlidersHorizontal,
  Sun,
  Moon,
  Activity,
  Play,
  RefreshCw,
  Download,
  Star,
  X,
  ArrowUpRight,
  BarChart3,
  Cpu,
} from 'lucide-react';
import type {
  BreadthReport,
  ColorScheme,
  HealthState,
  IndicatorRow,
  PredictionResult,
  PredictionRunResultPayload,
  QuoteResponse,
  Security,
  ThemeMode,
  WatchlistItem,
} from '../types';
import {
  clamp,
  fmtAmount,
  fmtDate,
  fmtPct,
  fmtPrice,
  fmtShare,
  formatSecurityDisplayName,
  pctFromRatio,
  tone,
} from '../lib/format';

export type DockTabId = 'forecast' | 'breadth' | 'overview' | 'relative' | 'governance';
export type RailPageId = 'market' | 'logs';

/* -------------------------------------------------------------------------- */
/* 1. Left Slim Icon Rail (56px, Mossbeam signature vertical navigation)      */
/* -------------------------------------------------------------------------- */

interface LeftIconRailProps {
  activePage: RailPageId;
  activeTab: DockTabId;
  onSelectTab: (tab: DockTabId) => void;
  onOpenLogs: () => void;
  unreadLogErrors: number;
  health: HealthState;
  theme: ThemeMode;
  activeTaskCount: number;
  onToggleTheme: () => void;
  onOpenProviders: () => void;
  onOpenSystemStatus: () => void;
  onOpenMonitor: () => void;
}

const NAV_ITEMS: Array<{ id: DockTabId; label: string; icon: React.ReactNode }> = [
  { id: 'forecast', label: '总览与预测验证', icon: <LayoutGrid size={16} strokeWidth={1.7} /> },
  { id: 'breadth', label: '市场广度与轮动', icon: <PieChart size={16} strokeWidth={1.7} /> },
  { id: 'overview', label: '盘口与技术指标', icon: <Layers size={16} strokeWidth={1.7} /> },
  { id: 'relative', label: '相对表现 CAPM', icon: <TrendingUp size={16} strokeWidth={1.7} /> },
  { id: 'governance', label: '数据治理与血缘', icon: <ShieldCheck size={16} strokeWidth={1.7} /> },
];

export const LeftIconRail: React.FC<LeftIconRailProps> = ({
  activePage,
  activeTab,
  onSelectTab,
  onOpenLogs,
  unreadLogErrors,
  health,
  theme,
  activeTaskCount,
  onToggleTheme,
  onOpenProviders,
  onOpenSystemStatus,
  onOpenMonitor,
}) => {
  return (
    <aside className="moss-rail" aria-label="主导航栏">
      <button
        type="button"
        className="moss-rail__brand"
        onClick={() => onSelectTab('forecast')}
        title="Market Insight Engine · v0.4.7"
        aria-label="Market Insight Engine 首页"
      >
        <svg viewBox="0 0 24 24" fill="none" className="h-5 w-5" aria-hidden="true">
          <path
            d="M4.5 16.5 L9.2 11.4 L12.8 14.1 L19.2 6.8"
            stroke="var(--ink)"
            strokeWidth="2"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
          <circle cx="19.2" cy="6.8" r="2.1" fill="var(--accent)" />
        </svg>
      </button>

      <nav className="moss-rail__nav" aria-label="功能分区">
        {NAV_ITEMS.map((item) => (
          <button
            key={item.id}
            type="button"
            className="moss-rail__btn"
            data-active={activePage === 'market' && activeTab === item.id}
            onClick={() => onSelectTab(item.id)}
            title={item.label}
            aria-label={item.label}
          >
            {item.icon}
          </button>
        ))}

        <div className="moss-rail__sep" />

        <button
          type="button"
          className="moss-rail__btn relative"
          data-active={activePage === 'logs'}
          onClick={onOpenLogs}
          title={unreadLogErrors > 0 ? `运行日志（${unreadLogErrors} 条未读错误）` : '运行日志'}
          aria-label="运行日志"
        >
          <ScrollText size={16} strokeWidth={1.7} />
          {unreadLogErrors > 0 && activePage !== 'logs' && (
            <span className="moss-rail__dot moss-rail__dot--error" />
          )}
        </button>

        <button
          type="button"
          className="moss-rail__btn relative"
          onClick={onOpenMonitor}
          title="后台任务监控抽屉"
          aria-label="任务监控"
        >
          <Activity size={16} strokeWidth={1.7} />
          {activeTaskCount > 0 && <span className="moss-rail__dot" />}
        </button>

        <button
          type="button"
          className="moss-rail__btn"
          onClick={onOpenProviders}
          title="数据源 API 配置与连通测试"
          aria-label="数据源配置"
        >
          <SlidersHorizontal size={16} strokeWidth={1.7} />
        </button>
      </nav>

      <div className="moss-rail__foot">
        <button
          type="button"
          className="moss-rail__btn"
          onClick={onOpenSystemStatus}
          title={`系统状态：${health.toUpperCase()}（点击查看概览）`}
          aria-label="系统状态"
        >
          <span
            className={
              'led ' +
              (health === 'live' ? 'led--live' : health === 'checking' ? 'led--warn' : 'led--off')
            }
          />
        </button>

        <button
          type="button"
          className="moss-rail__btn"
          onClick={onToggleTheme}
          title={theme === 'dark' ? '切换暖纸亮色主题' : '切换静谧暗色主题'}
          aria-label="切换主题"
        >
          {theme === 'dark' ? <Sun size={15} strokeWidth={1.7} /> : <Moon size={15} strokeWidth={1.7} />}
        </button>

        <div className="moss-rail__avatar" title="Market Insight Engine v0.4.7 · 本地优先">
          ME
        </div>
      </div>
    </aside>
  );
};

/* -------------------------------------------------------------------------- */
/* 2. Top-Right Card A: Donut Ring Consensus / Breadth Card                   */
/* -------------------------------------------------------------------------- */

interface DonutConsensusCardProps {
  prediction: PredictionResult | null;
  predRunResult: PredictionRunResultPayload | null;
  breadth: BreadthReport | null;
  evalHorizon: number;
  isRunningPrediction: boolean;
  predCooldownSeconds: number;
  colorScheme: ColorScheme;
  onRunOneClickPrediction: () => void;
  onOpenForecastTab: () => void;
}

export const DonutConsensusCard: React.FC<DonutConsensusCardProps> = ({
  prediction,
  predRunResult,
  breadth,
  evalHorizon,
  isRunningPrediction,
  predCooldownSeconds,
  colorScheme,
  onRunOneClickPrediction,
  onOpenForecastTab,
}) => {
  const upIsRed = colorScheme === 'CN';
  const ringRatio = useMemo(() => {
    if (prediction?.probabilities?.up != null) {
      return clamp(prediction.probabilities.up, 0, 1);
    }
    if (breadth?.advance_ratio != null) {
      return clamp(breadth.advance_ratio, 0, 1);
    }
    return 0;
  }, [prediction, breadth]);

  const pctInt = Math.round(ringRatio * 100);
  const radius = 34;
  const circumference = 2 * Math.PI * radius;
  const dashOffset = circumference * (1 - ringRatio);

  const toneCls = (val: number | null | undefined) => {
    const t = tone(val);
    if (t === 'flat') return 'flat';
    return (t === 'up') === upIsRed ? 'up' : 'down';
  };

  return (
    <section className="moss-card moss-kpi-card" aria-label="模型共识与市场广度">
      <div className="moss-card__head">
        <span className="eyebrow">
          {prediction ? `SIGNAL · ${prediction.horizon}D 前向预测` : 'BREADTH · 市场广度'}
        </span>
        <button
          type="button"
          className="moss-pill moss-pill--lime"
          disabled={isRunningPrediction || predCooldownSeconds > 0}
          onClick={onRunOneClickPrediction}
          title="执行一键预测（有权重秒级推理，无权重异步训练）"
        >
          {isRunningPrediction ? (
            <RefreshCw size={10} className="spin" />
          ) : (
            <Play size={10} />
          )}
          <span>
            {isRunningPrediction
              ? '计算中…'
              : predCooldownSeconds > 0
                ? `冷却 ${predCooldownSeconds}s`
                : `预测 ${evalHorizon}D`}
          </span>
        </button>
      </div>

      <div className="moss-donut-row">
        <div className="moss-donut" aria-label={`看涨占比 ${pctInt}%`}>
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
          <div className="flex items-baseline gap-1.5">
            <span
              className={
                'hero-num hero-num--md ' +
                (prediction ? toneCls(prediction.point_estimate) : '')
              }
            >
              {prediction
                ? pctFromRatio(prediction.point_estimate)
                : breadth
                  ? fmtShare(breadth.advance_ratio)
                  : '—'}
            </span>
            <span className="num text-[0.68rem] text-[var(--ink-faint)]">
              {prediction ? '预期收益' : '上涨占比'}
            </span>
          </div>

          <div className="truncate text-[0.7rem] text-[var(--ink-soft)]">
            {predRunResult?.consensus?.summary_text
              ? predRunResult.consensus.summary_text
              : prediction
                ? `${prediction.model_name} · 看涨 ${fmtShare(prediction.probabilities?.up)}`
                : breadth
                  ? `涨 ${breadth.advance_count} / 跌 ${breadth.decline_count} · 覆盖 ${fmtShare(breadth.coverage_rate)}`
                  : '点击右上角执行本地量化预测'}
          </div>

          <div className="mt-1 flex items-center justify-between gap-2 text-[0.62rem] num text-[var(--ink-faint)]">
            <span>
              {breadth
                ? `全市场涨 ${breadth.advance_count} · 覆盖 ${fmtShare(breadth.coverage_rate)}`
                : '点时无前瞻校验'}
            </span>
            <button
              type="button"
              className="inline-flex items-center gap-0.5 text-[var(--ink-soft)] hover:text-[var(--accent)]"
              onClick={onOpenForecastTab}
            >
              <span>详情</span>
              <ArrowUpRight size={10} />
            </button>
          </div>
        </div>
      </div>

      <div className="moss-kpi-metrics" aria-label="关键分布微指标">
        {prediction ? (
          <>
            <div className="moss-kpi-metric">
              <span className="moss-kpi-metric__label">看涨占比</span>
              <span className="moss-kpi-metric__val">
                {prediction.probabilities?.up != null ? fmtShare(prediction.probabilities.up) : '—'}
              </span>
            </div>
            <div className="moss-kpi-metric">
              <span className="moss-kpi-metric__label">震荡占比</span>
              <span className="moss-kpi-metric__val">
                {(() => {
                  const p = prediction.probabilities;
                  if (!p) return '—';
                  const flatVal = p.flat ?? p.neutral ?? (p.up != null && p.down != null ? Math.max(0, 1 - p.up - p.down) : null);
                  return flatVal != null ? fmtShare(flatVal) : '—';
                })()}
              </span>
            </div>
            <div className="moss-kpi-metric">
              <span className="moss-kpi-metric__label">看跌占比</span>
              <span className="moss-kpi-metric__val">
                {prediction.probabilities?.down != null ? fmtShare(prediction.probabilities.down) : '—'}
              </span>
            </div>
          </>
        ) : (
          <>
            <div className="moss-kpi-metric">
              <span className="moss-kpi-metric__label">涨跌中位数</span>
              <span className="moss-kpi-metric__val">
                {breadth?.median_change_pct != null ? fmtPct(breadth.median_change_pct) : '—'}
              </span>
            </div>
            <div className="moss-kpi-metric">
              <span className="moss-kpi-metric__label">加权均值</span>
              <span className="moss-kpi-metric__val">
                {breadth?.mean_change_pct != null ? fmtPct(breadth.mean_change_pct) : '—'}
              </span>
            </div>
            <div className="moss-kpi-metric">
              <span className="moss-kpi-metric__label">涨停 / 跌停</span>
              <span className="moss-kpi-metric__val">
                {breadth ? `${breadth.limit_up_count} / ${breadth.limit_down_count}` : '—'}
              </span>
            </div>
          </>
        )}
      </div>
    </section>
  );
};

/* -------------------------------------------------------------------------- */
/* 3. Top-Right Card B: Target Price & Mini Bar Histogram Card                */
/* -------------------------------------------------------------------------- */

interface TargetHistogramCardProps {
  quote: QuoteResponse | null;
  prediction: PredictionResult | null;
  bars: IndicatorRow[];
  latestIndicator: IndicatorRow | null;
}

export const TargetHistogramCard: React.FC<TargetHistogramCardProps> = ({
  quote,
  prediction,
  bars,
  latestIndicator,
}) => {
  const lastPrice = quote?.last_price ?? null;
  const targetPrice =
    lastPrice !== null && prediction
      ? lastPrice * (1 + prediction.point_estimate)
      : null;
  const lowTarget =
    lastPrice !== null && prediction
      ? lastPrice * (1 + prediction.lower_bound)
      : null;
  const highTarget =
    lastPrice !== null && prediction
      ? lastPrice * (1 + prediction.upper_bound)
      : null;

  const miniBars = useMemo(() => {
    const slice = bars.slice(-11);
    if (slice.length === 0) {
      return [28, 36, 44, 32, 55, 48, 62, 58, 70, 64, 86];
    }
    const vols = slice.map((b) => Math.max(1, b.volume || 0));
    const maxV = Math.max(...vols, 1);
    return vols.map((v) => Math.max(16, Math.round((v / maxV) * 100)));
  }, [bars]);

  const amplitudePct =
    quote && quote.high > 0 && quote.low > 0 && quote.prev_close > 0
      ? ((quote.high - quote.low) / quote.prev_close) * 100
      : null;
  const vwapPrice =
    quote && quote.amount > 0 && quote.volume > 0 ? quote.amount / quote.volume : null;
  const volRatio5d = useMemo(() => {
    if (bars.length < 2) return null;
    const latestVol = bars[bars.length - 1]?.volume ?? 0;
    const prevWindow = bars.slice(-6, -1);
    if (prevWindow.length === 0 || latestVol <= 0) return null;
    const avgVol = prevWindow.reduce((acc, b) => acc + (b.volume || 0), 0) / prevWindow.length;
    return avgVol > 0 ? latestVol / avgVol : null;
  }, [bars]);

  return (
    <section className="moss-card moss-kpi-card" aria-label="目标区间与量能柱图">
      <div className="moss-card__head">
        <span className="eyebrow">
          {targetPrice !== null ? `TARGET · ${prediction?.horizon ?? 5}D 隐含目标` : 'TURNOVER · 当日量能'}
        </span>
        <span className="eyebrow">
          {latestIndicator?.rsi_14 != null ? `RSI ${latestIndicator.rsi_14.toFixed(1)}` : fmtDate(quote?.ts)}
        </span>
      </div>

      <div className="moss-kpi-metrics moss-kpi-metrics--mid" aria-label="日内微结构读数">
        <div className="moss-kpi-metric">
          <span className="moss-kpi-metric__label">日内振幅</span>
          <span className="moss-kpi-metric__val">
            {amplitudePct !== null ? `${amplitudePct.toFixed(2)}%` : '—'}
          </span>
        </div>
        <div className="moss-kpi-metric">
          <span className="moss-kpi-metric__label">VWAP 均价</span>
          <span className="moss-kpi-metric__val">
            {vwapPrice !== null ? `¥${fmtPrice(vwapPrice)}` : '—'}
          </span>
        </div>
        <div className="moss-kpi-metric">
          <span className="moss-kpi-metric__label">量比 (5D)</span>
          <span className="moss-kpi-metric__val">
            {volRatio5d !== null ? `${volRatio5d.toFixed(2)}x` : '—'}
          </span>
        </div>
      </div>

      <div className="moss-hist-row">
        <div className="flex min-w-0 flex-col justify-between gap-1">
          <div className="hero-num hero-num--md text-[var(--ink)]">
            {targetPrice !== null
              ? `¥${fmtPrice(targetPrice)}`
              : quote?.amount
                ? fmtAmount(quote.amount)
                : '—'}
          </div>
          <div className="text-[0.68rem] num text-[var(--ink-soft)]">
            {lowTarget !== null && highTarget !== null
              ? `80% 区间 ${fmtPrice(lowTarget)} – ${fmtPrice(highTarget)}`
              : `成交额 ${fmtAmount(quote?.amount)}`}
          </div>
          <div className="text-[0.61rem] num text-[var(--ink-faint)]">
            {latestIndicator?.atr_14 != null
              ? `ATR(14) ${fmtPrice(latestIndicator.atr_14)} · 成交额 ${fmtAmount(quote?.amount)}`
              : '近 11 交易日量能脉冲'}
          </div>
        </div>

        <div className="moss-hist" aria-label="近11日成交量脉冲柱图">
          {miniBars.map((h, i) => {
            const isLast = i === miniBars.length - 1;
            return (
              <span
                key={i}
                className="moss-hist__bar"
                data-accent={isLast}
                style={{ height: `${h}%` }}
              />
            );
          })}
        </div>
      </div>
    </section>
  );
};

/* -------------------------------------------------------------------------- */
/* 4. Bottom-Left Card (5 cols): Watchlist & MA Signals (Mossbeam list style) */
/* -------------------------------------------------------------------------- */

interface WatchlistSignalCardProps {
  selectedSymbol: string;
  watchlistItems: WatchlistItem[];
  securities: Security[];
  quote: QuoteResponse | null;
  latestIndicator: IndicatorRow | null;
  colorScheme: ColorScheme;
  onSelectSymbol: (symbol: string) => void;
  onRemoveWatchlistItem: (symbol: string) => void;
  onUpdateWatchlistBatch: () => void;
}

const MA_COLORS: Record<string, string> = {
  MA5: 'var(--chart-ma5)',
  MA10: 'var(--chart-ma10)',
  MA20: 'var(--chart-ma20)',
  MA60: 'var(--chart-ma60)',
};

export const WatchlistSignalCard: React.FC<WatchlistSignalCardProps> = ({
  selectedSymbol,
  watchlistItems,
  securities,
  quote,
  latestIndicator,
  colorScheme,
  onSelectSymbol,
  onRemoveWatchlistItem,
  onUpdateWatchlistBatch,
}) => {
  const [view, setView] = useState<'watchlist' | 'signals'>('watchlist');
  const upIsRed = colorScheme === 'CN';
  const toneClass = (v: number | null | undefined) => {
    const t = tone(v);
    if (t === 'flat') return 'flat';
    return (t === 'up') === upIsRed ? 'up' : 'down';
  };

  const displayList = useMemo(() => {
    if (watchlistItems.length > 0) {
      return watchlistItems.map((w) => ({
        symbol: w.symbol,
        name: w.name || securities.find((s) => s.symbol === w.symbol)?.name || w.symbol,
        market: securities.find((s) => s.symbol === w.symbol)?.market || 'CN_A',
        note: w.note,
        isWatchlist: true,
      }));
    }
    return securities.slice(0, 6).map((s) => ({
      symbol: s.symbol,
      name: s.name,
      market: s.market,
      note: s.asset_type,
      isWatchlist: false,
    }));
  }, [watchlistItems, securities]);

  const price = quote?.last_price ?? null;
  const low = quote?.low ?? null;
  const high = quote?.high ?? null;
  const position =
    price !== null && low !== null && high !== null && high > low
      ? clamp(((price - low) / (high - low)) * 100, 0, 100)
      : null;

  const maRows = latestIndicator
    ? [
        { label: 'MA5', value: latestIndicator.ma_5 },
        { label: 'MA10', value: latestIndicator.ma_10 },
        { label: 'MA20', value: latestIndicator.ma_20 },
        { label: 'MA60', value: latestIndicator.ma_60 },
      ]
    : [];

  return (
    <section className="moss-card moss-list-card" aria-label="自选标的与均线信号">
      <div className="moss-card__head">
        <div className="flex min-w-0 items-center gap-1.5">
          <span className="eyebrow truncate">
            {view === 'watchlist' ? 'WATCHLIST' : 'SIGNALS'}
          </span>
          <div className="seg seg--compact shrink-0">
            <button
              type="button"
              className="seg__item"
              data-active={view === 'watchlist'}
              onClick={() => setView('watchlist')}
            >
              自选 ({watchlistItems.length || displayList.length})
            </button>
            <button
              type="button"
              className="seg__item"
              data-active={view === 'signals'}
              onClick={() => setView('signals')}
            >
              均线
            </button>
          </div>
        </div>

        {watchlistItems.length > 0 && view === 'watchlist' ? (
          <button
            type="button"
            className="moss-pill shrink-0"
            onClick={onUpdateWatchlistBatch}
            title="将全部自选股填入更新面板"
          >
            <Download size={10} />
            <span>批量</span>
          </button>
        ) : (
          <span className="moss-pill shrink-0">{selectedSymbol}</span>
        )}
      </div>

      {view === 'watchlist' ? (
        <div className="moss-list">
          {displayList.length === 0 ? (
            <div className="panel-empty">
              <span className="text-[0.74rem] text-[var(--ink-soft)]">暂无自选或本地标的</span>
              <span className="text-[0.65rem] text-[var(--ink-faint)]">
                点击顶部「+ 更新行情」拉取初始标的，或点亮星标加入自选
              </span>
            </div>
          ) : (
            displayList.map((item) => {
              const isSelected = item.symbol === selectedSymbol;
              return (
                <div
                  key={item.symbol}
                  className="moss-row"
                  data-active={isSelected}
                  onClick={() => onSelectSymbol(item.symbol)}
                  role="button"
                  tabIndex={0}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      onSelectSymbol(item.symbol);
                    }
                  }}
                >
                  <div className="moss-row__icon" data-active={isSelected}>
                    {item.isWatchlist ? (
                      <Star
                        size={13}
                        style={
                          isSelected
                            ? { color: 'var(--accent)', fill: 'var(--accent)' }
                            : { color: 'var(--ink-muted)' }
                        }
                      />
                    ) : (
                      <BarChart3 size={13} />
                    )}
                  </div>

                  <div className="min-w-0 flex-1">
                    <div className="truncate text-[0.78rem] font-medium text-[var(--ink)]">
                      {formatSecurityDisplayName(item.symbol, item.name) || item.symbol}
                    </div>
                    <div className="num truncate text-[0.63rem] text-[var(--ink-faint)]">
                      {item.symbol} · {item.market}
                      {item.note ? ` · ${item.note}` : ''}
                    </div>
                  </div>

                  <div className="flex shrink-0 items-center gap-1.5">
                    <span
                      className={
                        'moss-pill num ' + (isSelected ? 'moss-pill--lime' : '')
                      }
                    >
                      {isSelected && quote?.pct_change != null
                        ? fmtPct(quote.pct_change)
                        : isSelected
                          ? '当前'
                          : '切换'}
                    </span>
                    {item.isWatchlist && (
                      <button
                        type="button"
                        className="moss-row__del"
                        onClick={(e) => {
                          e.stopPropagation();
                          onRemoveWatchlistItem(item.symbol);
                        }}
                        title={`移出自选 ${item.symbol}`}
                        aria-label={`移出自选 ${item.symbol}`}
                      >
                        <X size={11} />
                      </button>
                    )}
                  </div>
                </div>
              );
            })
          )}
        </div>
      ) : (
        <div className="flex flex-1 flex-col justify-between gap-3 pt-1">
          <div className="flex flex-col gap-1.5">
            <div className="flex items-center justify-between text-[0.64rem] num text-[var(--ink-faint)]">
              <span>日内低 {fmtPrice(low)}</span>
              <span>现价 {fmtPrice(price)}</span>
              <span>日内高 {fmtPrice(high)}</span>
            </div>
            <div className="range-track">
              <div className="range-fill" style={{ width: `${position ?? 0}%` }} />
              {position !== null && (
                <div className="range-marker" style={{ left: `${position}%` }} />
              )}
            </div>
          </div>

          <div className="flex flex-col gap-1.5">
            {maRows.map((row) => {
              const d = row.value && price ? ((price - row.value) / row.value) * 100 : null;
              return (
                <div className="moss-row moss-row--compact" key={row.label}>
                  <div className="moss-row__icon">
                    <Cpu size={12} style={{ color: MA_COLORS[row.label] }} />
                  </div>
                  <div className="min-w-0 flex-1">
                    <div className="text-[0.74rem] font-medium text-[var(--ink)]">{row.label}</div>
                    <div className="text-[0.61rem] text-[var(--ink-faint)]">移动平均线</div>
                  </div>
                  <div className="flex items-baseline gap-2.5 num">
                    <span className="text-[0.76rem] font-medium text-[var(--ink)]">
                      {fmtPrice(row.value)}
                    </span>
                    <span className={'moss-pill ' + toneClass(d)}>{fmtPct(d)}</span>
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </section>
  );
};

export { Sparkles };
