import React, { useCallback, useState } from 'react';
import {
  CandlestickChart,
  Briefcase,
  Newspaper,
  PanelLeftClose,
  PanelLeftOpen,
  ScrollText,
  Settings,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { Tooltip } from './Tooltip';

export type RailPageId = 'market' | 'portfolio' | 'news' | 'logs' | 'settings';
export const RAIL_EXPANDED_STORAGE_KEY = 'mie.railExpanded';

function readStoredRailExpanded(): boolean {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage.getItem(RAIL_EXPANDED_STORAGE_KEY) === 'true';
    }
  } catch {
    /* ignore storage unavailability */
  }
  return false;
}

function writeStoredRailExpanded(next: boolean): void {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(RAIL_EXPANDED_STORAGE_KEY, String(next));
    }
  } catch {
    /* ignore storage quota / private mode */
  }
}

/* -------------------------------------------------------------------------- */
/* 1. Left Slim / Expandable Navigation Rail                                  */
/* -------------------------------------------------------------------------- */

interface LeftIconRailProps {
  activePage: RailPageId;
  onSelectPage: (page: RailPageId) => void;
  onOpenLogs: () => void;
  unreadLogErrors: number;
}

export const LeftIconRail: React.FC<LeftIconRailProps> = ({
  activePage,
  onSelectPage,
  onOpenLogs,
  unreadLogErrors,
}) => {
  const { t } = useI18n();
  const [expanded, setExpanded] = useState<boolean>(readStoredRailExpanded);

  const toggleExpanded = useCallback(() => {
    setExpanded((prev) => {
      const next = !prev;
      writeStoredRailExpanded(next);
      return next;
    });
  }, []);

  return (
    <aside
      className="moss-rail"
      data-expanded={expanded ? 'true' : 'false'}
      aria-label={t('rail.navAria')}
    >
      <div className="moss-rail__head">
        <Tooltip content={`Market Insight Engine · v${__APP_VERSION__}`} side="right">
          <button
            type="button"
            className="moss-rail__brand"
            onClick={() => onSelectPage('market')}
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
        </Tooltip>
        {expanded && <span className="moss-rail__brand-title">MIE · v{__APP_VERSION__}</span>}
      </div>

      <nav className="moss-rail__nav" aria-label={t('rail.sectionAria')}>
        <Tooltip content={t('rail.market')} side="right">
          <button
            type="button"
            className="moss-rail__btn"
            data-active={activePage === 'market'}
            data-testid="rail-btn-market"
            onClick={() => onSelectPage('market')}
            aria-label={t('rail.market')}
          >
            <CandlestickChart size={16} strokeWidth={1.7} className="shrink-0" />
            {expanded && <span className="moss-rail__label">{t('rail.market')}</span>}
          </button>
        </Tooltip>

        <Tooltip content={t('rail.newsTitle')} side="right">
          <button
            type="button"
            className="moss-rail__btn"
            data-active={activePage === 'news'}
            data-testid="rail-btn-news"
            onClick={() => onSelectPage('news')}
            aria-label={t('rail.news')}
          >
            <Newspaper size={16} strokeWidth={1.7} className="shrink-0" />
            {expanded && <span className="moss-rail__label">{t('rail.news')}</span>}
          </button>
        </Tooltip>

        <Tooltip content={t('rail.portfolioTitle')} side="right">
          <button
            type="button"
            className="moss-rail__btn"
            data-active={activePage === 'portfolio'}
            data-testid="rail-btn-portfolio"
            onClick={() => onSelectPage('portfolio')}
            aria-label={t('rail.portfolio')}
          >
            <Briefcase size={16} strokeWidth={1.7} className="shrink-0" />
            {expanded && <span className="moss-rail__label">{t('rail.portfolio')}</span>}
          </button>
        </Tooltip>

        <div className="moss-rail__sep" />

        <Tooltip
          content={
            unreadLogErrors > 0
              ? t('rail.logsUnread', { count: unreadLogErrors })
              : t('rail.logs')
          }
          side="right"
        >
          <button
            type="button"
            className="moss-rail__btn relative"
            data-active={activePage === 'logs'}
            data-testid="rail-btn-logs"
            onClick={onOpenLogs}
            aria-label={t('rail.logs')}
          >
            <ScrollText size={16} strokeWidth={1.7} className="shrink-0" />
            {expanded && <span className="moss-rail__label">{t('rail.logs')}</span>}
            {unreadLogErrors > 0 && activePage !== 'logs' && (
              <span className="moss-rail__dot moss-rail__dot--error" />
            )}
          </button>
        </Tooltip>
      </nav>

      <div className="moss-rail__foot">
        <Tooltip content={t('rail.settingsTitle')} side="right">
          <button
            type="button"
            className="moss-rail__btn"
            data-active={activePage === 'settings'}
            data-testid="rail-btn-settings"
            onClick={() => onSelectPage('settings')}
            aria-label={t('rail.settings')}
          >
            <Settings size={16} strokeWidth={1.7} className="shrink-0" />
            {expanded && <span className="moss-rail__label">{t('rail.settings')}</span>}
          </button>
        </Tooltip>

        <Tooltip content={expanded ? t('rail.collapseBtn') : t('rail.expandBtn')} side="right">
          <button
            type="button"
            className="moss-rail__btn"
            data-testid="rail-expand-toggle"
            data-no-drag="true"
            aria-expanded={expanded}
            aria-label={expanded ? t('rail.collapseBtn') : t('rail.expandBtn')}
            onClick={(e) => {
              e.stopPropagation();
              toggleExpanded();
            }}
          >
            {expanded ? (
              <PanelLeftClose size={15} strokeWidth={1.7} className="shrink-0" />
            ) : (
              <PanelLeftOpen size={15} strokeWidth={1.7} className="shrink-0" />
            )}
            {expanded && (
              <span className="moss-rail__label">
                {expanded ? t('rail.collapseBtn') : t('rail.expandBtn')}
              </span>
            )}
          </button>
        </Tooltip>
      </div>
    </aside>
  );
};

export { CandlestickChart };
