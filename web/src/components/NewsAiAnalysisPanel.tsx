import React from 'react';
import {
  Cpu,
  LineChart,
  RefreshCw,
  ShieldAlert,
  Sparkles,
  TriangleAlert,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type { FriendlyError } from '../lib/errorMessages';
import { formatNewsEventTypeLabel } from '../lib/labels';
import {
  formatSignedReactionPct,
  formatVolumeRatioLabel,
  resolveNewsSentimentDeltaClass,
  resolvePriceChangeColorVar,
} from '../lib/newsUtils';
import type { NewsAnalysisResult } from '../types';
import { SmartProgressBar } from './SmartProgressBar';

export interface NewsAiAnalysisPanelProps {
  newsId: string;
  selectedAnalysis: NewsAnalysisResult | null;
  hasCloudLlmReady: boolean;
  analyzing: boolean;
  analysisLoading: boolean;
  showAnalyzeBar: boolean;
  analysisError: FriendlyError | null;
  onRunAnalysis: (newsId: string, force: boolean) => void;
  onOpenLlmSettings: () => void;
  onSelectMarketSymbol: (symbol: string) => void;
}

export const NewsAiAnalysisPanel: React.FC<NewsAiAnalysisPanelProps> = ({
  newsId,
  selectedAnalysis,
  hasCloudLlmReady,
  analyzing,
  analysisLoading,
  showAnalyzeBar,
  analysisError,
  onRunAnalysis,
  onOpenLlmSettings,
  onSelectMarketSymbol,
}) => {
  const { locale, t } = useI18n();

  return (
    <div
      className="mt-auto flex flex-col gap-3 rounded-lg border border-[var(--line)] bg-[var(--surface-sunk)] p-4"
      data-testid="news-ai-analysis-panel"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Sparkles size={14} style={{ color: 'var(--accent)' }} />
          <span className="text-[0.8rem] font-semibold text-[var(--ink)]">
            {t('news.aiPanelTitle')}
          </span>
          {selectedAnalysis && (
            <span className="chip chip--quiet" data-testid="news-analysis-cache-badge">
              {selectedAnalysis.cached
                ? t('news.cachedZeroTokenBadge')
                : t('news.freshTokensBadge', {
                    tokens: selectedAnalysis.tokens_used,
                  })}
            </span>
          )}
          {selectedAnalysis?.used_fallback && (
            <span
              className="chip border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-medium"
              data-testid="news-analysis-failover-badge"
            >
              {t('news.failoverUsedBadge', {
                provider: selectedAnalysis.model_provider || selectedAnalysis.model_name,
              })}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2">
          {!hasCloudLlmReady && !selectedAnalysis && (
            <button
              type="button"
              className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
              onClick={onOpenLlmSettings}
            >
              <Cpu size={11} />
              <span>{t('news.aiPanelGoConfig')}</span>
            </button>
          )}
          {selectedAnalysis ? (
            <button
              type="button"
              data-testid="news-reanalyze-btn"
              className="btn btn--ghost h-7 px-3 text-[length:var(--text-xs)]"
              disabled={analyzing}
              onClick={() => onRunAnalysis(newsId, true)}
            >
              <RefreshCw size={11} className={analyzing ? 'spin' : ''} />
              <span>{analyzing ? t('news.analyzingBtn') : t('news.reanalyzeBtn')}</span>
            </button>
          ) : (
            <button
              type="button"
              data-testid="news-analyze-btn"
              className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
              disabled={analyzing || analysisLoading}
              onClick={() => onRunAnalysis(newsId, false)}
            >
              <Sparkles size={11} />
              <span>{analyzing ? t('news.analyzingBtn') : t('news.analyzeBtn')}</span>
            </button>
          )}
        </div>
      </div>

      {showAnalyzeBar && (
        <SmartProgressBar
          active
          variant="inline"
          label={t('news.analyzeProgressLabel')}
          testId="news-analyze-progress"
        />
      )}

      {analysisError && (
        <div
          className="flex flex-wrap items-center justify-between gap-2.5 rounded border border-[var(--err-ink)] bg-[var(--surface)] px-3 py-2.5 text-[length:var(--text-xs)]"
          data-testid="news-analysis-error"
        >
          <div className="flex min-w-0 flex-1 items-start gap-2">
            <TriangleAlert size={14} className="mt-0.5 shrink-0 text-[var(--err-ink)]" />
            <div className="flex flex-col gap-0.5">
              <span
                className="font-semibold text-[var(--err-ink)]"
                data-testid="news-analysis-error-title"
              >
                {analysisError.title}
              </span>
              <span className="text-[var(--ink-soft)]">{analysisError.message}</span>
              {analysisError.hint && (
                <span className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                  {analysisError.hint}
                </span>
              )}
            </div>
          </div>
          {(analysisError.actionKind === 'open_provider_settings' ||
            analysisError.code === 'LLM_INVALID_API' ||
            !hasCloudLlmReady) && (
            <button
              type="button"
              data-testid="news-analysis-error-config-btn"
              className="btn btn--ghost h-7 shrink-0 px-2.5 text-[length:var(--text-xs)]"
              onClick={onOpenLlmSettings}
            >
              <Cpu size={11} />
              <span>{t('news.aiPanelGoConfig')}</span>
            </button>
          )}
        </div>
      )}

      {selectedAnalysis ? (
        <div className="flex flex-col gap-3">
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            <div className="flex flex-col gap-1.5 rounded border border-[var(--hairline)] bg-[var(--surface)] p-2.5">
              <div className="flex items-center justify-between">
                <span className="eyebrow">{t('news.aiPanelSlotAuthenticity')}</span>
                <span className="font-mono text-[0.78rem] font-semibold text-[var(--ink)] num">
                  {Math.round(selectedAnalysis.credibility_score)}/100
                </span>
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-[var(--line)]">
                <div
                  className="h-full"
                  style={{
                    width: `${Math.max(4, Math.min(100, selectedAnalysis.credibility_score))}%`,
                    background: 'var(--accent)',
                  }}
                />
              </div>
              <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <span className="font-semibold text-[var(--ink)]">
                  {selectedAnalysis.credibility_grade === 'high'
                    ? t('news.gradeHigh')
                    : selectedAnalysis.credibility_grade === 'low'
                      ? t('news.gradeLow')
                      : t('news.gradeMedium')}
                </span>
                {selectedAnalysis.credibility_rationale
                  ? ` · ${selectedAnalysis.credibility_rationale}`
                  : ''}
              </div>
            </div>

            <div className="flex flex-col gap-1.5 rounded border border-[var(--hairline)] bg-[var(--surface)] p-2.5">
              <span className="eyebrow">{t('news.aiPanelSlotImportance')}</span>
              <div className="flex items-center gap-2">
                <span
                  data-testid="news-analysis-importance-badge"
                  className={`chip ${
                    selectedAnalysis.importance_level === 'P0'
                      ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-semibold'
                      : 'chip--quiet'
                  }`}
                >
                  {selectedAnalysis.importance_level}
                </span>
                <span
                  className="text-[0.75rem] font-medium text-[var(--ink)]"
                  title={selectedAnalysis.event_type}
                >
                  {formatNewsEventTypeLabel(selectedAnalysis.event_type, locale)}
                </span>
              </div>
              <span className="font-mono text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                {selectedAnalysis.model_provider} · {selectedAnalysis.model_name}
              </span>
            </div>

            <div className="flex flex-col gap-1.5 rounded border border-[var(--hairline)] bg-[var(--surface)] p-2.5">
              <span className="eyebrow">{t('news.aiPanelSlotSentiment')}</span>
              <div>
                <span
                  data-testid="news-analysis-sentiment-badge"
                  className={`delta ${resolveNewsSentimentDeltaClass(selectedAnalysis.sentiment)}`}
                >
                  {selectedAnalysis.sentiment === 'bullish'
                    ? t('news.sentBullish')
                    : selectedAnalysis.sentiment === 'bearish'
                      ? t('news.sentBearish')
                      : t('news.sentNeutral')}
                </span>
              </div>
              <span className="text-[length:var(--text-xs)] leading-snug text-[var(--ink-soft)]">
                {selectedAnalysis.core_logic}
              </span>
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--hairline)] bg-[var(--surface)] px-3 py-2">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="eyebrow">{t('news.affectedTargetsLabel')}:</span>
              {selectedAnalysis.affected_symbols.map((sym) => (
                <button
                  key={sym}
                  type="button"
                  data-testid={`news-analysis-jump-${sym}`}
                  className="moss-pill inline-flex items-center gap-1 font-mono text-[length:var(--text-xs)]"
                  onClick={() => onSelectMarketSymbol(sym)}
                >
                  <LineChart size={11} style={{ color: 'var(--accent)' }} />
                  <span>{sym}</span>
                </button>
              ))}
              {selectedAnalysis.affected_sectors.map((sec) => (
                <span key={sec} className="chip chip--quiet">
                  {sec}
                </span>
              ))}
            </div>
            {selectedAnalysis.risk_warnings.length > 0 && (
              <div className="flex flex-wrap items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--warn-ink)]">
                <ShieldAlert size={11} />
                <span>{selectedAnalysis.risk_warnings.join(' · ')}</span>
              </div>
            )}
          </div>

          <div
            className="flex flex-col gap-2 rounded border border-[var(--hairline)] bg-[var(--surface)] p-3"
            data-testid="news-analysis-reaction-card"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="eyebrow">{t('news.reactionRegimeLabel')}</span>
              <span
                data-testid="news-analysis-regime-badge"
                className={`chip ${
                  selectedAnalysis.reaction_regime === 'capital_resonance'
                    ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-semibold'
                    : 'chip--quiet'
                }`}
              >
                {selectedAnalysis.reaction_regime === 'priced_in'
                  ? t('news.regimePricedIn')
                  : selectedAnalysis.reaction_regime === 'capital_resonance'
                    ? t('news.regimeResonance')
                    : selectedAnalysis.reaction_regime === 'divergence_warning'
                      ? t('news.regimeDivergence')
                      : t('news.regimePending')}
              </span>
            </div>

            <p className="text-[length:var(--text-xs)] leading-snug text-[var(--ink-soft)]">
              {selectedAnalysis.reaction_summary}
            </p>

            {selectedAnalysis.symbol_snapshots.length > 0 && (
              <div className="flex flex-col gap-1.5">
                {selectedAnalysis.symbol_snapshots.map((snap) => (
                  <div
                    key={snap.symbol}
                    className="rounded border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-2"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-1.5 pb-1.5 text-[length:var(--text-xs)]">
                      <button
                        type="button"
                        className="font-mono font-semibold text-[var(--accent)] hover:underline"
                        onClick={() => onSelectMarketSymbol(snap.symbol)}
                      >
                        {snap.symbol}
                      </button>
                      <span className="font-mono text-[var(--ink-faint)]">
                        {snap.event_trade_date}
                        {snap.after_hours ? ` · ${t('news.snapshotAfterHoursTag')}` : ''}
                      </span>
                    </div>
                    {snap.data_available ? (
                      <div className="grid grid-cols-3 gap-2 text-[length:var(--text-xs)]">
                        {(
                          [
                            { label: t('news.snapshotTMinus1'), pt: snap.t_minus_1 },
                            { label: t('news.snapshotT0'), pt: snap.t_0 },
                            { label: t('news.snapshotTPlus1'), pt: snap.t_plus_1 },
                          ] as const
                        ).map((col) => (
                          <div
                            key={col.label}
                            className="flex flex-col rounded border border-[var(--hairline)] bg-[var(--surface)] px-2 py-1.5"
                          >
                            <span className="eyebrow">{col.label}</span>
                            <span
                              className="mt-0.5 font-mono font-semibold num"
                              style={{
                                color: resolvePriceChangeColorVar(col.pt?.pct_change),
                              }}
                            >
                              {formatSignedReactionPct(col.pt?.pct_change)}
                            </span>
                            <span className="font-mono text-[0.75rem] text-[var(--ink-faint)] num">
                              {t('news.snapshotVolRatio')}:{' '}
                              {formatVolumeRatioLabel(col.pt?.volume_ratio)}
                            </span>
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                        {t('news.snapshotNoData', { symbol: snap.symbol })}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      ) : (
        <div
          className="flex flex-col items-center justify-center gap-2.5 rounded-md border border-[var(--line)] bg-[var(--surface)] px-4 py-5 text-center"
          data-testid="news-ai-empty-guide"
        >
          <Sparkles size={18} style={{ color: 'var(--accent-text)' }} />
          <p className="max-w-[26rem] text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-soft)]">
            {hasCloudLlmReady ? t('news.aiPanelEmptyGuideReady') : t('news.aiPanelNeedLlm')}
          </p>
          {hasCloudLlmReady ? (
            <button
              type="button"
              className="btn btn--primary h-8 px-3.5 text-[length:var(--text-xs)]"
              disabled={analyzing || analysisLoading}
              onClick={() => onRunAnalysis(newsId, false)}
            >
              <Sparkles size={12} />
              <span>{analyzing ? t('news.analyzingBtn') : t('news.analyzeBtn')}</span>
            </button>
          ) : (
            <button
              type="button"
              className="btn btn--ghost h-8 px-3.5 text-[length:var(--text-xs)]"
              onClick={onOpenLlmSettings}
            >
              <Cpu size={12} />
              <span>{t('news.aiPanelGoConfig')}</span>
            </button>
          )}
        </div>
      )}
    </div>
  );
};
