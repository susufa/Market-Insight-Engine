import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Cpu,
  FileText,
  LineChart,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  TriangleAlert,
  X,
} from 'lucide-react';
import { generateNewsBrief } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { resolveNewsSentimentDeltaClass } from '../lib/newsUtils';
import type { NewsBriefResult } from '../types';
import { SmartProgressBar } from './SmartProgressBar';

interface NewsBriefModalProps {
  isOpen: boolean;
  watchlistSymbols: string[];
  hasCloudLlmReady: boolean;
  onClose: () => void;
  onOpenLlmSettings: () => void;
  onSelectMarketSymbol: (symbol: string) => void;
}

export const NewsBriefModal: React.FC<NewsBriefModalProps> = ({
  isOpen,
  watchlistSymbols,
  hasCloudLlmReady,
  onClose,
  onOpenLlmSettings,
  onSelectMarketSymbol,
}) => {
  const { locale, t } = useI18n();
  const modalRef = useRef<HTMLDivElement | null>(null);
  useModalBehavior(isOpen, onClose, { containerRef: modalRef });

  const [scope, setScope] = useState<'watchlist' | 'all'>(
    watchlistSymbols.length > 0 ? 'watchlist' : 'all',
  );
  const [hours, setHours] = useState<24 | 72>(24);
  const [brief, setBrief] = useState<NewsBriefResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);

  const showProgress = useDelayedLoading(loading, 250, 280);

  const loadBrief = useCallback(
    async (force = false) => {
      setLoading(true);
      setError(null);
      try {
        const res = await generateNewsBrief({
          symbols: scope === 'watchlist' && watchlistSymbols.length > 0 ? watchlistSymbols : [],
          hours,
          force,
          language: locale,
        });
        setBrief(res);
      } catch (err) {
        setError(parseApiError(err, locale));
      } finally {
        setLoading(false);
      }
    },
    [scope, watchlistSymbols, hours, locale],
  );

  useEffect(() => {
    if (!isOpen) return;
    if (!hasCloudLlmReady) return;
    void loadBrief(false);
  }, [isOpen, hasCloudLlmReady, loadBrief]);

  if (!isOpen) return null;

  const sentLabel = (sent: string) =>
    sent === 'bullish'
      ? t('news.sentBullish')
      : sent === 'bearish'
        ? t('news.sentBearish')
        : t('news.sentNeutral');

  const briefModal = (
    <div
      role="presentation"
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1200,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
        background: 'rgba(0, 0, 0, 0.76)',
        backdropFilter: 'none',
        WebkitBackdropFilter: 'none',
      }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={modalRef}
        className="dialog selectable"
        role="dialog"
        aria-modal="true"
        aria-label={t('news.briefTitle')}
        data-testid="news-brief-modal"
        style={{
          width: 'min(740px, 92vw)',
          maxHeight: 'min(86vh, 740px)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          margin: 0,
          backdropFilter: 'none',
          WebkitBackdropFilter: 'none',
        }}
      >
        <div className="dialog__head">
          <div className="flex items-center gap-2">
            <FileText size={15} style={{ color: 'var(--accent)' }} />
            <div>
              <h2 className="dialog__title">{t('news.briefTitle')}</h2>
              <p className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">{t('news.briefSubtitle')}</p>
            </div>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label={t('logs.closeNotice')}
            data-testid="news-brief-close-btn"
          >
            <X size={14} />
          </button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] bg-[var(--surface-sunk)] px-4 py-2">
          <div className="flex flex-wrap items-center gap-2">
            <div className="seg seg--compact">
              <button
                type="button"
                className="seg__item"
                data-active={scope === 'watchlist'}
                disabled={watchlistSymbols.length === 0}
                onClick={() => setScope('watchlist')}
              >
                {t('news.briefScopeWatchlist', { count: watchlistSymbols.length })}
              </button>
              <button
                type="button"
                className="seg__item"
                data-active={scope === 'all'}
                onClick={() => setScope('all')}
              >
                {t('news.briefScopeAll')}
              </button>
            </div>

            <div className="seg seg--compact">
              <button
                type="button"
                className="seg__item"
                data-active={hours === 24}
                onClick={() => setHours(24)}
              >
                {t('news.briefWindow24h')}
              </button>
              <button
                type="button"
                className="seg__item"
                data-active={hours === 72}
                onClick={() => setHours(72)}
              >
                {t('news.briefWindow72h')}
              </button>
            </div>
          </div>

          <div className="flex items-center gap-2">
            {brief?.used_fallback && (
              <span
                className="chip border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)]"
                data-testid="news-brief-failover-badge"
              >
                {t('news.failoverUsedBadge', {
                  provider: brief.model_provider || brief.model_name,
                })}
              </span>
            )}
            {brief && brief.news_count > 0 && (
              <span
                className="chip chip--quiet"
                data-testid="news-brief-cache-badge"
              >
                {brief.cached
                  ? t('news.cachedZeroTokenBadge')
                  : t('news.freshTokensBadge', { tokens: brief.tokens_used })}
              </span>
            )}
            <button
              type="button"
              className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
              data-testid="news-brief-refresh-btn"
              disabled={loading || !hasCloudLlmReady}
              onClick={() => void loadBrief(true)}
            >
              <RefreshCw size={11} className={loading ? 'spin' : ''} />
              <span>{loading ? t('news.briefGeneratingBtn') : t('news.briefRefreshBtn')}</span>
            </button>
          </div>
        </div>

        {showProgress && (
          <SmartProgressBar active variant="inline" label={t('news.briefGeneratingBtn')} />
        )}

        <div className="dialog__body flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto p-4">
          {!hasCloudLlmReady ? (
            <div
              className="flex flex-col items-start gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-4"
              data-testid="news-brief-need-llm"
            >
              <p className="text-[0.78rem] text-[var(--ink-soft)]">{t('news.briefNeedLlm')}</p>
              <button
                type="button"
                className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
                onClick={() => {
                  onClose();
                  onOpenLlmSettings();
                }}
              >
                <Sparkles size={12} />
                <span>{t('news.aiPanelGoConfig')}</span>
              </button>
            </div>
          ) : error ? (
            <div
              className="flex flex-col gap-2.5 rounded-lg border border-[var(--err-ink)] bg-[var(--surface-sunk)] p-3.5 text-[length:var(--text-xs)]"
              data-testid="news-brief-error"
            >
              <div className="flex items-start gap-2">
                <TriangleAlert size={15} className="mt-0.5 shrink-0 text-[var(--err-ink)]" />
                <div className="flex flex-col gap-1">
                  <div className="font-semibold text-[var(--err-ink)]">{error.title}</div>
                  <div className="text-[var(--ink-soft)]">{error.message}</div>
                  {error.hint && (
                    <div className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">{error.hint}</div>
                  )}
                </div>
              </div>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                {(error.actionKind === 'open_provider_settings' ||
                  error.code === 'LLM_INVALID_API') && (
                  <button
                    type="button"
                    data-testid="news-brief-error-config-btn"
                    className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
                    onClick={() => {
                      onClose();
                      onOpenLlmSettings();
                    }}
                  >
                    <Cpu size={12} />
                    <span>{t('news.aiPanelGoConfig')}</span>
                  </button>
                )}
                <button
                  type="button"
                  className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
                  onClick={() => void loadBrief(true)}
                >
                  <RefreshCw size={11} />
                  <span>{t('news.errRetryBtn')}</span>
                </button>
              </div>
            </div>
          ) : brief ? (
            <>
              <div className="flex flex-col gap-2 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-3.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="eyebrow">{t('news.briefOverallSentiment')}</span>
                  <span
                    className={`delta ${resolveNewsSentimentDeltaClass(brief.overall_sentiment)}`}
                  >
                    {sentLabel(brief.overall_sentiment)}
                  </span>
                </div>
                <p
                  className="text-[0.82rem] leading-relaxed text-[var(--ink)]"
                  data-testid="news-brief-headline"
                >
                  {brief.headline_summary || t('news.briefEmpty')}
                </p>
              </div>

              {brief.key_events.length > 0 && (
                <div className="flex flex-col gap-2">
                  <span className="eyebrow">{t('news.briefKeyEvents')}</span>
                  <div className="flex flex-col gap-2">
                    {brief.key_events.map((ev, idx) => (
                      <div
                        key={`${ev.title}-${idx}`}
                        className="rounded-lg border border-[var(--line)] bg-[var(--surface)] p-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-[0.78rem] font-semibold text-[var(--ink)]">
                            {ev.title}
                          </span>
                          <div className="flex items-center gap-1.5">
                            <span
                              className={`chip ${
                                ev.importance_level === 'P0'
                                  ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)]'
                                  : 'chip--quiet'
                              }`}
                            >
                              {ev.importance_level}
                            </span>
                            <span className={`delta ${resolveNewsSentimentDeltaClass(ev.sentiment)}`}>
                              {sentLabel(ev.sentiment)}
                            </span>
                          </div>
                        </div>
                        {ev.takeaway && (
                          <p className="mt-1.5 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                            {ev.takeaway}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {brief.movers_to_watch.length > 0 && (
                <div className="flex flex-col gap-2">
                  <span className="eyebrow">{t('news.briefMovers')}</span>
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                    {brief.movers_to_watch.map((mv) => (
                      <button
                        key={mv.symbol}
                        type="button"
                        className="flex flex-col items-start gap-1 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-2.5 text-left hover:border-[var(--accent)]"
                        onClick={() => {
                          onClose();
                          onSelectMarketSymbol(mv.symbol);
                        }}
                      >
                        <span className="inline-flex items-center gap-1 font-mono text-[length:var(--text-xs)] font-semibold text-[var(--accent-text)]">
                          <LineChart size={11} />
                          <span>{mv.symbol}</span>
                        </span>
                        <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">{mv.reason}</span>
                      </button>
                    ))}
                  </div>
                </div>
              )}

              {brief.risk_warnings.length > 0 && (
                <div className="flex flex-col gap-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-3">
                  <div className="flex items-center gap-1.5 text-[length:var(--text-xs)] font-semibold text-[var(--warn-ink)]">
                    <ShieldAlert size={13} />
                    <span>{t('news.briefRisks')}</span>
                  </div>
                  <ul className="list-disc space-y-1 pl-4 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                    {brief.risk_warnings.map((w, i) => (
                      <li key={i}>{w}</li>
                    ))}
                  </ul>
                </div>
              )}
            </>
          ) : null}
        </div>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(briefModal, document.body) : briefModal;
};
