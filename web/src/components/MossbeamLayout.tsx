import React, { useMemo, useState } from 'react';
import {
  Sparkles,
  Briefcase,
  Newspaper,
  ScrollText,
  Sun,
  Moon,
  Download,
  Star,
  X,
  Cpu,
} from 'lucide-react';
import type {
  ColorScheme,
  HealthState,
  IndicatorRow,
  QuoteResponse,
  Security,
  ThemeMode,
  WatchlistItem,
} from '../types';
import { useI18n } from '../i18n/I18nContext';
import {
  clamp,
  fmtPct,
  fmtPrice,
  formatSecurityDisplayName,
  tone,
} from '../lib/format';

export type RailPageId = 'market' | 'portfolio' | 'news' | 'logs';

/* -------------------------------------------------------------------------- */
/* 1. Left Slim Icon Rail (56px, 3 Standalone Pages + System Health/Theme)    */
/* -------------------------------------------------------------------------- */

interface LeftIconRailProps {
  activePage: RailPageId;
  onSelectPage: (page: RailPageId) => void;
  onOpenLogs: () => void;
  unreadLogErrors: number;
  health: HealthState;
  theme: ThemeMode;
  onToggleTheme: () => void;
  onOpenSystemStatus: () => void;
}

export const LeftIconRail: React.FC<LeftIconRailProps> = ({
  activePage,
  onSelectPage,
  onOpenLogs,
  unreadLogErrors,
  health,
  theme,
  onToggleTheme,
  onOpenSystemStatus,
}) => {
  const { t } = useI18n();
  return (
    <aside className="moss-rail" aria-label={t('rail.navAria')}>
      <button
        type="button"
        className="moss-rail__brand"
        onClick={() => onSelectPage('market')}
        title="Market Insight Engine · v0.7.7"
        aria-label={t('rail.homeAria')}
      >
        <svg
          viewBox="0 0 24 24"
          fill="none"
          strokeLinecap="round"
          strokeLinejoin="round"
          className="h-full w-full block"
          aria-hidden="true"
        >
          <rect x="1.2" y="1.2" width="21.6" height="21.6" rx="5.2" fill="#000000" stroke="#C8F135" strokeWidth="2" />
          <rect x="4.8" y="13.5" width="2.4" height="5.2" rx="0.8" fill="#2A3614" />
          <rect x="8.8" y="10.2" width="2.4" height="8.5" rx="0.8" fill="#2A3614" />
          <rect x="12.8" y="12.0" width="2.4" height="6.7" rx="0.8" fill="#2A3614" />
          <rect x="16.8" y="8.8" width="2.4" height="9.9" rx="0.8" fill="#3D5218" />
          <path d="M4.8 17.2 L9.4 11.4 L13.4 14.3 L18.8 6.4" stroke="#FFFFFF" strokeWidth="2.6" />
          <circle cx="18.8" cy="6.4" r="2.4" fill="#C8F135" />
        </svg>
      </button>

      <nav className="moss-rail__nav" aria-label={t('rail.sectionAria')}>
        <button
          type="button"
          className="moss-rail__btn"
          data-active={activePage === 'market'}
          data-testid="rail-btn-market"
          onClick={() => onSelectPage('market')}
          title={t('rail.market')}
          aria-label={t('rail.market')}
        >
          <Sparkles size={16} strokeWidth={1.7} />
        </button>

        <button
          type="button"
          className="moss-rail__btn"
          data-active={activePage === 'news'}
          data-testid="rail-btn-news"
          onClick={() => onSelectPage('news')}
          title={t('rail.newsTitle')}
          aria-label={t('rail.news')}
        >
          <Newspaper size={16} strokeWidth={1.7} />
        </button>

        <button
          type="button"
          className="moss-rail__btn"
          data-active={activePage === 'portfolio'}
          data-testid="rail-btn-portfolio"
          onClick={() => onSelectPage('portfolio')}
          title={t('rail.portfolioTitle')}
          aria-label={t('rail.portfolio')}
        >
          <Briefcase size={16} strokeWidth={1.7} />
        </button>

        <div className="moss-rail__sep" />

        <button
          type="button"
          className="moss-rail__btn relative"
          data-active={activePage === 'logs'}
          data-testid="rail-btn-logs"
          onClick={onOpenLogs}
          title={
            unreadLogErrors > 0
              ? t('rail.logsUnread', { count: unreadLogErrors })
              : t('rail.logs')
          }
          aria-label={t('rail.logs')}
        >
          <ScrollText size={16} strokeWidth={1.7} />
          {unreadLogErrors > 0 && activePage !== 'logs' && (
            <span className="moss-rail__dot moss-rail__dot--error" />
          )}
        </button>
      </nav>

      <div className="moss-rail__foot">
        <button
          type="button"
          className="moss-rail__btn"
          onClick={onOpenSystemStatus}
          title={t('rail.statusTitle', { status: health.toUpperCase() })}
          aria-label={t('rail.statusAria')}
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
          title={theme === 'dark' ? t('rail.themeToLight') : t('rail.themeToDark')}
          aria-label={t('rail.themeAria')}
        >
          {theme === 'dark' ? <Sun size={15} strokeWidth={1.7} /> : <Moon size={15} strokeWidth={1.7} />}
        </button>
      </div>
    </aside>
  );
};

/* -------------------------------------------------------------------------- */
/* 2. Bottom-Left Card: Pure Watchlist & MA Signals                           */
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
  const { t } = useI18n();
  const [view, setView] = useState<'watchlist' | 'signals'>('watchlist');
  const upIsRed = colorScheme === 'CN';
  const toneClass = (v: number | null | undefined) => {
    const t = tone(v);
    if (t === 'flat') return 'flat';
    return (t === 'up') === upIsRed ? 'up' : 'down';
  };

  const displayList = useMemo(() => {
    return watchlistItems.map((w) => ({
      symbol: w.symbol,
      name: w.name || securities.find((s) => s.symbol === w.symbol)?.name || w.symbol,
      market: securities.find((s) => s.symbol === w.symbol)?.market || 'CN_A',
      note: w.note,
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
    <section className="moss-card moss-list-card" aria-label={t('wl.cardAria')}>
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
              {t('wl.tabWatchlist', { count: watchlistItems.length })}
            </button>
            <button
              type="button"
              className="seg__item"
              data-active={view === 'signals'}
              onClick={() => setView('signals')}
            >
              {t('wl.tabSignals')}
            </button>
          </div>
        </div>

        {watchlistItems.length > 0 && view === 'watchlist' ? (
          <button
            type="button"
            className="moss-pill shrink-0"
            onClick={onUpdateWatchlistBatch}
            title={t('wl.batchTitle')}
          >
            <Download size={10} />
            <span>{t('wl.batchBtn')}</span>
          </button>
        ) : (
          <span className="moss-pill shrink-0">{selectedSymbol}</span>
        )}
      </div>

      {view === 'watchlist' ? (
        <div className="moss-list">
          {displayList.length === 0 ? (
            <div className="moss-watchlist-empty" data-testid="watchlist-empty-state">
              <div className="moss-watchlist-empty__icon" aria-hidden="true">
                <Star size={16} />
              </div>
              <div className="text-[0.84rem] font-semibold text-[var(--ink)]">
                {t('wl.emptyTitle')}
              </div>
              <div className="max-w-[16rem] text-center text-[0.72rem] leading-relaxed text-[var(--ink-muted)]">
                {t('wl.emptyHint')}
              </div>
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
                    <Star
                      size={13}
                      style={
                        isSelected
                          ? { color: 'var(--accent)', fill: 'var(--accent)' }
                          : { color: 'var(--ink-muted)' }
                      }
                    />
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
                          ? t('wl.currentBadge')
                          : t('wl.switchBadge')}
                    </span>
                    <button
                      type="button"
                      className="moss-row__del"
                      onClick={(e) => {
                        e.stopPropagation();
                        onRemoveWatchlistItem(item.symbol);
                      }}
                      title={t('wl.removeAria', { symbol: item.symbol })}
                      aria-label={t('wl.removeAria', { symbol: item.symbol })}
                    >
                      <X size={11} />
                    </button>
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
                    <div className="text-[0.61rem] text-[var(--ink-faint)]">{t('wl.maSubtitle')}</div>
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
