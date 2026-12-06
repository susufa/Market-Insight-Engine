import React, { useCallback, useEffect, useState } from 'react';
import {
  X,
  RefreshCw,
  Database,
  Server,
  CalendarDays,
  Star,
  SlidersHorizontal,
  Download,
  TriangleAlert,
} from 'lucide-react';
import {
  fetchHealth,
  fetchSystemOverview,
  fetchTopbarIndicesConfig,
  updateTopbarIndicesConfig,
} from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type {
  HealthState,
  SystemOverview,
  TopbarIndexCandidate,
} from '../types';
import { SmartProgressBar } from './SmartProgressBar';
import { useI18n } from '../i18n/I18nContext';

interface SystemStatusModalProps {
  isOpen: boolean;
  onClose: () => void;
  health: HealthState;
  onHealthUpdate: (next: HealthState) => void;
  onOpenProviders: () => void;
  onOpenUpdate: () => void;
  onIndicesConfigChanged?: () => void;
}

export const SystemStatusModal: React.FC<SystemStatusModalProps> = ({
  isOpen,
  onClose,
  health,
  onHealthUpdate,
  onOpenProviders,
  onOpenUpdate,
  onIndicesConfigChanged,
}) => {
  const { locale, t } = useI18n();
  const [overview, setOverview] = useState<SystemOverview | null>(null);
  const [versionLabel, setVersionLabel] = useState('0.6.8');
  const [loading, setLoading] = useState(false);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);
  const [indexSlots, setIndexSlots] = useState<string[]>([]);
  const [indexCandidates, setIndexCandidates] = useState<TopbarIndexCandidate[]>([]);
  const [savingIndices, setSavingIndices] = useState(false);
  const [indexSavedNotice, setIndexSavedNotice] = useState<string | null>(null);
  const showStatusSlowProgress = useDelayedLoading(isOpen && loading, 250, 280);

  useModalBehavior(isOpen, onClose);

  const probeAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [h, ov, idxCfg] = await Promise.all([
        fetchHealth(),
        fetchSystemOverview(),
        fetchTopbarIndicesConfig(),
      ]);
      onHealthUpdate(h ? 'live' : 'offline');
      if (h?.version) {
        setVersionLabel(h.version);
      }
      setOverview(ov);
      if (idxCfg) {
        setIndexSlots(idxCfg.symbols);
        setIndexCandidates(idxCfg.candidates);
      }
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setHasLoaded(true);
      setLoading(false);
    }
  }, [locale, onHealthUpdate]);

  const handleSaveIndices = async () => {
    if (indexSlots.length !== 6) return;
    setSavingIndices(true);
    setError(null);
    setIndexSavedNotice(null);
    try {
      const updated = await updateTopbarIndicesConfig({ symbols: indexSlots });
      setIndexSlots(updated.symbols);
      setIndexSavedNotice(t('sys.indicesSaved'));
      onIndicesConfigChanged?.();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setSavingIndices(false);
    }
  };

  const handleResetIndices = async () => {
    setSavingIndices(true);
    setError(null);
    setIndexSavedNotice(null);
    try {
      const updated = await updateTopbarIndicesConfig({ reset_default: true });
      setIndexSlots(updated.symbols);
      setIndexSavedNotice(t('sys.indicesResetOk'));
      onIndicesConfigChanged?.();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setSavingIndices(false);
    }
  };

  useEffect(() => {
    if (!isOpen) {
      setHasLoaded(false);
      return;
    }
    setHasLoaded(false);
    void probeAll();
  }, [isOpen, probeAll]);

  if (!isOpen) return null;

  const providerEntries = Object.entries(overview?.providers ?? {});

  return (
    <div
      className="scrim"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="system-status-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="dialog__head">
          <div className="flex flex-col gap-1">
            <span className="eyebrow">{t('sys.eyebrow')}</span>
            <h2 id="system-status-title" className="display text-[1.05rem] text-warm-900">
              {t('sys.title')}
            </h2>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => void probeAll()}
              disabled={loading}
            >
              <RefreshCw size={11} className={loading ? 'spin' : undefined} />
              {t('sys.probeBtn')}
            </button>
            <button type="button" className="icon-btn" onClick={onClose} aria-label={t('sys.closeAria')}>
              <X size={14} />
            </button>
          </div>
        </div>

        <div className="dialog__body">
          <SmartProgressBar
            active={showStatusSlowProgress}
            variant="inline"
            label={t('sys.slowProgress')}
            testId="status-modal-progress"
          />
          {error && (
            <div className="note note--warn justify-between gap-2">
              <div className="flex items-start gap-1.5">
                <TriangleAlert size={12} className="mt-0.5 shrink-0" />
                <span>{error.message}</span>
              </div>
            </div>
          )}

          <div className="grid grid-cols-2 gap-2">
            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <Server size={10} /> {t('sys.engineStatus')}
              </span>
              <span className="stat__v flex items-center gap-1.5">
                <span
                  className={
                    'led ' +
                    (health === 'live'
                      ? 'led--live'
                      : health === 'checking'
                        ? 'led--warn'
                        : 'led--off')
                  }
                />
                {health === 'live' ? 'ONLINE' : health === 'checking' ? 'CHECKING' : 'OFFLINE'}
              </span>
              <span className="stat__hint">{t('sys.versionText', { version: versionLabel })}</span>
            </div>

            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <Database size={10} /> {t('sys.coverageTitle')}
              </span>
              <span className="stat__v">
                {overview
                  ? t('sys.coverageValue', {
                      securities: overview.cached_securities_count,
                      covered: overview.covered_symbols_count,
                    })
                  : '—'}
              </span>
              <span className="stat__hint">{t('sys.coverageHint')}</span>
            </div>

            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <CalendarDays size={10} /> {t('sys.latestDateTitle')}
              </span>
              <span className="stat__v">
                {overview?.latest_bar_date
                  ? overview.latest_bar_date.slice(0, 10)
                  : !hasLoaded || loading
                    ? t('sys.loadingText')
                    : t('sys.noDataText')}
              </span>
              <span className="stat__hint">{t('sys.latestDateHint')}</span>
            </div>

            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <Star size={10} /> {t('sys.watchlistTitle')}
              </span>
              <span className="stat__v">
                {overview ? t('sys.watchlistValue', { count: overview.watchlist_count }) : '—'}
              </span>
              <span className="stat__hint">{t('sys.watchlistHint')}</span>
            </div>
          </div>

          <div className="provider-card">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="eyebrow">{t('sys.providersHeader')}</span>
              <button
                type="button"
                className="btn btn--quiet h-6 px-2 text-[0.65rem]"
                onClick={() => {
                  onClose();
                  onOpenProviders();
                }}
              >
                <SlidersHorizontal size={11} />
                {t('sys.manageProvidersBtn')}
              </button>
            </div>
            {providerEntries.length > 0 ? (
              <div className="flex flex-wrap gap-1.5">
                {providerEntries.map(([pid, info]) => (
                  <span
                    key={pid}
                    className={'chip ' + (info.enabled ? 'chip--ok' : 'chip--quiet')}
                  >
                    {pid.toUpperCase()} · {info.enabled ? t('sys.enabledBadge') : t('sys.disabledBadge')}
                    {pid !== 'akshare'
                      ? info.configured
                        ? t('sys.configuredBadge')
                        : t('sys.unconfiguredBadge')
                      : ''}
                  </span>
                ))}
              </div>
            ) : !hasLoaded || loading ? (
              <div className="flex gap-2 py-1" data-testid="status-providers-skeleton">
                <div className="moss-skeleton-line w-24" />
                <div className="moss-skeleton-line w-24" />
              </div>
            ) : (
              <div className="text-[0.7rem] text-warm-400">{t('sys.noProvidersText')}</div>
            )}
          </div>

          {indexSlots.length === 6 && indexCandidates.length > 0 && (
            <div className="provider-card" data-testid="topbar-indices-config-card">
              <div className="mb-2 flex items-center justify-between gap-2">
                <span className="eyebrow">{t('sys.indicesConfigHeader')}</span>
                <div className="flex items-center gap-1.5">
                  <button
                    type="button"
                    className="btn btn--quiet h-6 px-2 text-[0.64rem]"
                    disabled={savingIndices}
                    onClick={() => void handleResetIndices()}
                  >
                    {t('sys.indicesResetBtn')}
                  </button>
                  <button
                    type="button"
                    className="btn btn--primary h-6 px-2 text-[0.64rem]"
                    disabled={savingIndices || new Set(indexSlots).size !== 6}
                    onClick={() => void handleSaveIndices()}
                  >
                    {savingIndices ? <RefreshCw size={10} className="spin" /> : null}
                    {t('sys.indicesSaveBtn')}
                  </button>
                </div>
              </div>
              <div className="grid grid-cols-2 gap-1.5 sm:grid-cols-3">
                {indexSlots.map((sym, idx) => (
                  <label key={idx} className="field">
                    <span className="text-[0.6rem] text-warm-400">#{idx + 1}</span>
                    <select
                      className="select py-1 text-[0.68rem]"
                      value={sym}
                      onChange={(e) => {
                        const next = [...indexSlots];
                        next[idx] = e.target.value;
                        setIndexSlots(next);
                        setIndexSavedNotice(null);
                      }}
                    >
                      {indexCandidates.map((cand) => {
                        const cname =
                          locale === 'zh-TW'
                            ? cand.name_zh_tw
                            : locale === 'en-US'
                              ? cand.name_en
                              : cand.name_zh_cn;
                        return (
                          <option key={cand.symbol} value={cand.symbol}>
                            {cname} ({cand.symbol})
                          </option>
                        );
                      })}
                    </select>
                  </label>
                ))}
              </div>
              {indexSavedNotice && (
                <div className="mt-1.5 text-[0.64rem]" style={{ color: 'var(--ok-ink)' }}>
                  {indexSavedNotice}
                </div>
              )}
            </div>
          )}
        </div>

        <div className="dialog__foot">
          <button
            type="button"
            className="btn btn--ghost"
            onClick={() => {
              onClose();
              onOpenUpdate();
            }}
          >
            <Download size={12} />
            {t('sys.pullUpdateBtn')}
          </button>
          <button type="button" className="btn btn--primary" onClick={onClose}>
            {t('sys.doneBtn')}
          </button>
        </div>
      </div>
    </div>
  );
};
