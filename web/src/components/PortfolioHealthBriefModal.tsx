import React, { useCallback, useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import {
  Activity,
  Cpu,
  LineChart,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  TriangleAlert,
  X,
} from 'lucide-react';
import { generatePortfolioHealthBrief } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { formatSignedPct, resolvePortfolioPnlClass } from '../lib/portfolioUtils';
import type {
  ColorScheme,
  PortfolioCurrencyCode,
  PortfolioHealthBriefResponse,
} from '../types';
import { SmartProgressBar } from './SmartProgressBar';

interface PortfolioHealthBriefModalProps {
  isOpen: boolean;
  accountId?: string;
  baseCurrency: PortfolioCurrencyCode;
  colorScheme: ColorScheme;
  hasCloudLlmReady: boolean;
  onClose: () => void;
  onOpenLlmSettings: () => void;
  onSelectMarketSymbol: (symbol: string) => void;
}

export const PortfolioHealthBriefModal: React.FC<PortfolioHealthBriefModalProps> = ({
  isOpen,
  accountId,
  baseCurrency,
  colorScheme,
  hasCloudLlmReady,
  onClose,
  onOpenLlmSettings,
  onSelectMarketSymbol,
}) => {
  const { locale, t } = useI18n();
  const modalRef = useRef<HTMLDivElement | null>(null);
  useModalBehavior(isOpen, onClose, { containerRef: modalRef });

  const [brief, setBrief] = useState<PortfolioHealthBriefResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);
  const showProgress = useDelayedLoading(loading, 250, 280);

  const loadBrief = useCallback(
    async (force = false) => {
      setLoading(true);
      setError(null);
      try {
        const res = await generatePortfolioHealthBrief({
          account_id: accountId || null,
          base_currency: baseCurrency,
          hours: 24,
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
    [accountId, baseCurrency, locale],
  );

  useEffect(() => {
    if (!isOpen) {
      setBrief(null);
      setError(null);
      return;
    }
    if (!hasCloudLlmReady) {
      setError(null);
      return;
    }
    void loadBrief(false);
  }, [isOpen, hasCloudLlmReady, loadBrief]);

  if (!isOpen) return null;

  const healthBadge = (lvl: PortfolioHealthBriefResponse['health_level']) => {
    if (lvl === 'high_risk') {
      return {
        label: t('portfolio.briefHealthHighRisk'),
        cls: 'border-[var(--err-ink)] text-[var(--err-ink)] bg-[var(--surface)]',
        icon: <TriangleAlert size={12} />,
      };
    }
    if (lvl === 'caution') {
      return {
        label: t('portfolio.briefHealthCaution'),
        cls: 'border-[var(--warn-ink)] text-[var(--warn-ink)] bg-[var(--surface)]',
        icon: <ShieldAlert size={12} />,
      };
    }
    return {
      label: t('portfolio.briefHealthHealthy'),
      cls: 'border-[var(--accent)] text-[var(--accent)] bg-[var(--accent-soft)]',
      icon: <ShieldCheck size={12} />,
    };
  };

  const forecastLabel = (dir: string) => {
    if (dir === 'bullish') return t('portfolio.briefForecastBullish');
    if (dir === 'bearish') return t('portfolio.briefForecastBearish');
    if (dir === 'neutral') return t('portfolio.briefForecastNeutral');
    return t('portfolio.briefForecastNone');
  };

  const modalNode = (
    <div
      role="presentation"
      data-testid="portfolio-brief-backdrop"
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
        aria-label={t('portfolio.briefTitle')}
        data-testid="portfolio-brief-modal"
        style={{
          width: 'min(780px, 92vw)',
          maxHeight: 'min(86vh, 760px)',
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
            <Activity size={15} style={{ color: 'var(--accent)' }} />
            <div>
              <h2 className="dialog__title">{t('portfolio.briefTitle')}</h2>
              <p className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">{t('portfolio.briefSubtitle')}</p>
            </div>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label={t('logs.closeNotice')}
            data-testid="portfolio-brief-close-btn"
          >
            <X size={14} />
          </button>
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] bg-[var(--surface-sunk)] px-4 py-2">
          <div className="flex flex-wrap items-center gap-2 text-[length:var(--text-xs)]">
            <span className="chip chip--quiet font-mono">
              {accountId ? `${baseCurrency}` : `${t('portfolio.scopeAll')} · ${baseCurrency}`}
            </span>
            {brief?.used_fallback && (
              <span
                className="chip border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)]"
                data-testid="portfolio-brief-failover-badge"
              >
                {t('news.failoverUsedBadge', {
                  provider: brief.model_provider || brief.model_name,
                })}
              </span>
            )}
            {brief && brief.positions_count > 0 && (
              <span className="chip chip--quiet" data-testid="portfolio-brief-cache-badge">
                {brief.cached
                  ? t('news.cachedZeroTokenBadge')
                  : t('news.freshTokensBadge', { tokens: brief.tokens_used })}
              </span>
            )}
          </div>

          <button
            type="button"
            className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
            data-testid="portfolio-brief-refresh-btn"
            disabled={loading || !hasCloudLlmReady}
            onClick={() => void loadBrief(true)}
          >
            <RefreshCw size={11} className={loading ? 'spin' : ''} />
            <span>
              {loading ? t('portfolio.briefGeneratingBtn') : t('portfolio.briefRegenerateBtn')}
            </span>
          </button>
        </div>

        {showProgress && (
          <SmartProgressBar active variant="inline" label={t('portfolio.briefGeneratingBtn')} />
        )}

        <div className="dialog__body flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto p-4">
          {!hasCloudLlmReady ? (
            <div
              className="flex flex-col items-start gap-2.5 rounded-lg border border-[var(--err-ink)] bg-[var(--surface-sunk)] p-4"
              data-testid="portfolio-brief-need-llm"
            >
              <div className="flex items-center gap-2 font-semibold text-[var(--err-ink)] text-[0.8rem]">
                <TriangleAlert size={14} />
                <span>{t('err.LLM_INVALID_API.title')}</span>
              </div>
              <p className="text-[0.76rem] text-[var(--ink-soft)]">{t('portfolio.briefNeedLlm')}</p>
              <button
                type="button"
                className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
                data-testid="portfolio-brief-go-settings"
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
              data-testid="portfolio-brief-error"
            >
              <div className="flex items-start gap-2">
                <TriangleAlert size={15} className="mt-0.5 shrink-0 text-[var(--err-ink)]" />
                <div className="flex flex-col gap-1">
                  <div className="font-semibold text-[var(--err-ink)]">{error.title}</div>
                  <div className="text-[var(--ink-soft)]">{error.message}</div>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
                  onClick={() => {
                    onClose();
                    onOpenLlmSettings();
                  }}
                >
                  {t('news.aiPanelGoConfig')}
                </button>
                <button
                  type="button"
                  className="btn btn--quiet h-7 px-3 text-[length:var(--text-xs)]"
                  onClick={() => void loadBrief(true)}
                >
                  {t('portfolio.briefRegenerateBtn')}
                </button>
              </div>
            </div>
          ) : brief ? (
            <>
              <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-3.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  {(() => {
                    const badge = healthBadge(brief.health_level);
                    return (
                      <span className={`chip inline-flex items-center gap-1 ${badge.cls}`}>
                        {badge.icon}
                        <span>{badge.label}</span>
                      </span>
                    );
                  })()}
                  {brief.model_name && (
                    <span className="inline-flex items-center gap-1 font-mono text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                      <Cpu size={11} />
                      <span>
                        {brief.model_provider} · {brief.model_name}
                      </span>
                    </span>
                  )}
                </div>
                <p
                  className="mt-2.5 text-[0.86rem] font-semibold leading-relaxed text-[var(--ink)]"
                  data-testid="portfolio-brief-headline"
                >
                  {brief.headline}
                </p>
              </div>

              <div className="rounded-lg border border-[var(--hairline)] bg-[var(--surface)] p-3">
                <div className="eyebrow mb-1">{t('portfolio.briefDiagnosisTitle')}</div>
                <p className="text-[0.78rem] leading-relaxed text-[var(--ink-soft)]">
                  {brief.position_diagnosis}
                </p>
              </div>

              {brief.risk_highlights.length > 0 && (
                <div className="rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-3">
                  <div className="mb-1.5 flex items-center gap-1.5 text-[length:var(--text-xs)] font-semibold text-[var(--warn-ink)]">
                    <ShieldAlert size={13} />
                    <span>{t('portfolio.briefRisksTitle')}</span>
                  </div>
                  <ul className="flex list-disc flex-col gap-1 pl-4 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                    {brief.risk_highlights.map((rw, idx) => (
                      <li key={`${rw}-${idx}`}>{rw}</li>
                    ))}
                  </ul>
                </div>
              )}

              {brief.holding_cards.length > 0 && (
                <div className="flex flex-col gap-2">
                  <span className="eyebrow">{t('portfolio.briefHoldingsTitle')}</span>
                  <div className="flex flex-col gap-2">
                    {brief.holding_cards.map((card) => (
                      <div
                        key={card.symbol}
                        className="rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-3"
                      >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex items-center gap-2">
                            <button
                              type="button"
                              className="chip chip--quiet font-mono text-[length:var(--text-xs)] hover:border-[var(--accent)] hover:text-[var(--accent-text)]"
                              onClick={() => {
                                onClose();
                                onSelectMarketSymbol(card.symbol);
                              }}
                            >
                              <LineChart size={11} />
                              <span>{card.symbol}</span>
                            </button>
                            <span className="text-[0.76rem] font-medium text-[var(--ink)]">
                              {card.name}
                            </span>
                            <span className="chip chip--quiet font-mono text-[length:var(--text-xs)] num">
                              {card.weight_pct}%
                            </span>
                            <span
                              className={`font-mono text-[length:var(--text-xs)] num ${resolvePortfolioPnlClass(
                                card.unrealized_pnl_pct,
                                colorScheme,
                              )}`}
                            >
                              {formatSignedPct(card.unrealized_pnl_pct)}
                            </span>
                          </div>
                          <span className="chip chip--quiet text-[length:var(--text-xs)]">
                            {forecastLabel(card.forecast_direction)}
                          </span>
                        </div>

                        <div className="mt-1.5 flex flex-wrap items-center gap-3 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                          <span className="font-mono">{card.forecast_summary}</span>
                          <span>·</span>
                          <span>
                            {card.news_count_24h > 0
                              ? t('portfolio.briefNewsCount', { count: card.news_count_24h })
                              : t('portfolio.briefNoNews24h')}
                          </span>
                        </div>

                        {card.top_news_title && (
                          <div className="mt-1 truncate text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                            {card.news_importance ? `[${card.news_importance}] ` : ''}
                            {card.top_news_title}
                          </div>
                        )}

                        {card.takeaway && (
                          <p className="mt-1.5 text-[0.75rem] leading-relaxed text-[var(--ink)]">
                            {card.takeaway}
                          </p>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div
                className="rounded-md border border-[var(--hairline)] bg-[var(--surface)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--ink-faint)]"
                data-testid="portfolio-brief-disclaimer"
              >
                {brief.compliance_disclaimer}
              </div>
            </>
          ) : (
            <div className="flex flex-col gap-2">
              <div className="skel h-16 rounded-lg" />
              <div className="skel h-24 rounded-lg" />
              <div className="skel h-24 rounded-lg" />
            </div>
          )}
        </div>
      </div>
    </div>
  );

  return createPortal(modalNode, document.body);
};
