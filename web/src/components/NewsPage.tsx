import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Cpu,
  ExternalLink,
  FileText,
  LineChart,
  Newspaper,
  RefreshCw,
  Search,
  Settings,
  ShieldAlert,
  Sparkles,
  TriangleAlert,
  X,
} from 'lucide-react';
import {
  analyzeNewsItem,
  fetchLlmConfig,
  fetchNewsAnalysis,
  fetchNewsConfig,
  fetchNewsItems,
  syncAuthoritativeNews,
} from '../api';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import {
  buildNewsItemsQueryParams,
  computeOnboardingRequired,
  formatNewsLocalTime,
  formatNewsUtcTime,
  formatSignedReactionPct,
  formatVolumeRatioLabel,
  hasConfiguredCloudLlm,
  isSafeHttpUrl,
  resolveNewsSentimentDeltaClass,
  resolvePriceChangeColorVar,
} from '../lib/newsUtils';
import type {
  LLMGatewayConfigSummary,
  NewsAnalysisResult,
  NewsArticleItem,
  NewsCategory,
  NewsConfigResponse,
  NewsTopicTab,
} from '../types';
import { NewsBriefModal } from './NewsBriefModal';
import { NewsLlmConfigForm } from './NewsLlmConfigForm';
import { NewsLlmSettingsModal } from './NewsLlmSettingsModal';
import { SmartProgressBar } from './SmartProgressBar';

interface NewsPageProps {
  onBackToMarket: () => void;
  onSelectMarketSymbol: (symbol: string) => void;
  watchlistSymbols: string[];
  selectedMarketSymbol?: string;
  focusedNewsId?: string | null;
  onConsumeFocusedNewsId?: () => void;
}

const TOPIC_TABS: Array<{ id: NewsTopicTab; labelKey: TranslationKey }> = [
  { id: 'all', labelKey: 'news.tabAll' },
  { id: 'finance', labelKey: 'news.tabFinance' },
  { id: 'ai', labelKey: 'news.tabAi' },
  { id: 'geopolitics', labelKey: 'news.tabGeopolitics' },
  { id: 'watchlist', labelKey: 'news.tabWatchlist' },
];

const PAGE_SIZE = 30;

function sourceTierLabelKey(tier: string): TranslationKey {
  if (tier === 'tier1_official') return 'news.tierOfficial';
  if (tier === 'tier1_wire') return 'news.tierWire';
  if (tier === 'tier2_industry') return 'news.tierIndustry';
  return 'news.tierFinancial';
}

function categoryLabelKey(cat: NewsCategory | string): TranslationKey {
  if (cat === 'ai') return 'news.catAi';
  if (cat === 'geopolitics') return 'news.catGeopolitics';
  return 'news.catFinance';
}

export const NewsPage: React.FC<NewsPageProps> = ({
  onBackToMarket,
  onSelectMarketSymbol,
  watchlistSymbols,
  selectedMarketSymbol: _selectedMarketSymbol = '',
  focusedNewsId = null,
  onConsumeFocusedNewsId,
}) => {
  const { locale, t } = useI18n();

  const [configLoading, setConfigLoading] = useState(true);
  const [newsConfig, setNewsConfig] = useState<NewsConfigResponse | null>(null);
  const [llmConfig, setLlmConfig] = useState<LLMGatewayConfigSummary | null>(null);
  const [skippedOnboarding, setSkippedOnboarding] = useState(Boolean(focusedNewsId));
  const [enteredTerminalOnce, setEnteredTerminalOnce] = useState(Boolean(focusedNewsId));
  const [weakBannerDismissed, setWeakBannerDismissed] = useState(false);

  const [settingsOpen, setSettingsOpen] = useState(false);
  const [settingsTab, setSettingsTab] = useState<'news' | 'llm'>('news');
  const [briefOpen, setBriefOpen] = useState(false);

  const [activeTab, setActiveTab] = useState<NewsTopicTab>('all');
  const [symbolFilter, setSymbolFilter] = useState('');
  const [searchInput, setSearchInput] = useState('');
  const [debouncedQuery, setDebouncedQuery] = useState('');

  const [items, setItems] = useState<NewsArticleItem[]>([]);
  const [totalItems, setTotalItems] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(focusedNewsId ?? null);
  const [listLoading, setListLoading] = useState(false);
  const [hasLoadedList, setHasLoadedList] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [emptyWatchlistMode, setEmptyWatchlistMode] = useState(false);

  const [analysisById, setAnalysisById] = useState<Record<string, NewsAnalysisResult>>({});
  const [analysisLoading, setAnalysisLoading] = useState(false);
  const [analyzing, setAnalyzing] = useState(false);
  const [analysisError, setAnalysisError] = useState<FriendlyError | null>(null);

  const [isSyncing, setIsSyncing] = useState(false);
  const [syncNotice, setSyncNotice] = useState<string | null>(null);
  const [error, setError] = useState<FriendlyError | null>(null);

  const showSyncBar = useDelayedLoading(isSyncing, 250, 280);
  const showAnalyzeBar = useDelayedLoading(analyzing, 250, 280);
  const requestSeqRef = useRef(0);

  // Debounce keyword search input (280ms)
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedQuery(searchInput.trim());
    }, 280);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  // Hydrate initial config & onboarding state cleanly
  const loadConfigs = useCallback(async () => {
    setConfigLoading(true);
    setError(null);
    try {
      const [nc, lc] = await Promise.all([fetchNewsConfig(), fetchLlmConfig()]);
      setNewsConfig(nc);
      setLlmConfig(lc);
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setConfigLoading(false);
    }
  }, [locale]);

  useEffect(() => {
    void loadConfigs();
  }, [loadConfigs]);

  const onboardingRequired = useMemo(() => {
    if (configLoading) return false;
    if (enteredTerminalOnce || skippedOnboarding) return false;
    return computeOnboardingRequired(newsConfig, llmConfig);
  }, [configLoading, enteredTerminalOnce, newsConfig, llmConfig, skippedOnboarding]);

  useEffect(() => {
    if (!configLoading && !onboardingRequired && newsConfig) {
      setEnteredTerminalOnce(true);
    }
  }, [configLoading, onboardingRequired, newsConfig]);

  const hasCloudLlmReady = useMemo(() => {
    if (llmConfig) return hasConfiguredCloudLlm(llmConfig);
    return Boolean(newsConfig?.has_cloud_llm_ready);
  }, [llmConfig, newsConfig]);

  const loadFeed = useCallback(
    async (opts?: { append?: boolean; offset?: number }) => {
      const append = Boolean(opts?.append);
      const offset = opts?.offset ?? 0;
      const built = buildNewsItemsQueryParams({
        tab: activeTab,
        symbolFilter,
        searchQuery: debouncedQuery,
        watchlistSymbols,
        limit: PAGE_SIZE,
        offset,
      });

      if (built.emptyWatchlist) {
        setEmptyWatchlistMode(true);
        setItems([]);
        setTotalItems(0);
        setSelectedId(null);
        setHasLoadedList(true);
        setListLoading(false);
        return;
      }

      setEmptyWatchlistMode(false);
      const seq = ++requestSeqRef.current;
      if (append) setLoadingMore(true);
      else setListLoading(true);
      setError(null);

      try {
        const res = await fetchNewsItems(built.params);
        if (seq !== requestSeqRef.current) return;
        setTotalItems(res.total);
        setItems((prev) => {
          const next = append ? [...prev, ...res.items] : res.items;
          if (!append) {
            setSelectedId((cur) =>
              cur && next.some((it) => it.news_id === cur)
                ? cur
                : (next[0]?.news_id ?? null),
            );
          }
          return next;
        });
        setHasLoadedList(true);
      } catch (err) {
        if (seq !== requestSeqRef.current) return;
        setError(parseApiError(err, locale));
        setHasLoadedList(true);
      } finally {
        if (seq === requestSeqRef.current) {
          setListLoading(false);
          setLoadingMore(false);
        }
      }
    },
    [activeTab, symbolFilter, debouncedQuery, watchlistSymbols, locale],
  );

  // Trigger feed load once inside active terminal mode
  useEffect(() => {
    if (configLoading || onboardingRequired) return;
    void loadFeed({ append: false, offset: 0 });
  }, [configLoading, onboardingRequired, loadFeed]);

  const handleSyncNow = useCallback(async () => {
    setIsSyncing(true);
    setError(null);
    setSyncNotice(null);
    try {
      const res = await syncAuthoritativeNews({ limit_per_provider: 30, auto_prune: true });
      setSyncNotice(
        t('news.syncResultBanner', {
          fetched: res.fetched,
          inserted: res.inserted,
          deduplicated: res.deduplicated,
        }),
      );
      await loadFeed({ append: false, offset: 0 });
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setIsSyncing(false);
    }
  }, [loadFeed, locale, t]);

  const handleSkipOnboarding = useCallback(() => {
    setSkippedOnboarding(true);
    // Automatically pull keyless feeds on first visit if repository is empty
    void (async () => {
      try {
        const existing = await fetchNewsItems({ limit: 5, offset: 0 });
        if (existing.total === 0) {
          await handleSyncNow();
        }
      } catch {
        // loadFeed effect handles regular fetch gracefully
      }
    })();
  }, [handleSyncNow]);

  const selectedArticle = useMemo(
    () => items.find((it) => it.news_id === selectedId) ?? items[0] ?? null,
    [items, selectedId],
  );

  // If navigated from a K-line Chart event marker, auto-focus that news_id
  useEffect(() => {
    if (!focusedNewsId) return;
    setSkippedOnboarding(true);
    setActiveTab('all');
    setSymbolFilter('');
    setSearchInput('');
    setSelectedId(focusedNewsId);
    onConsumeFocusedNewsId?.();
  }, [focusedNewsId, onConsumeFocusedNewsId]);

  // Read-only cached AI analysis hydration whenever selected article changes (zero LLM tokens)
  useEffect(() => {
    const id = selectedArticle?.news_id;
    if (!id) return;
    if (analysisById[id]) {
      setAnalysisError(null);
      return;
    }
    let cancelled = false;
    setAnalysisLoading(true);
    setAnalysisError(null);
    void fetchNewsAnalysis(id)
      .then((res) => {
        if (cancelled) return;
        if (res.has_analysis && res.analysis) {
          const ana = res.analysis;
          setAnalysisById((prev) => ({ ...prev, [id]: ana }));
        }
      })
      .catch(() => {
        /* ignore passive lookup miss */
      })
      .finally(() => {
        if (!cancelled) setAnalysisLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [selectedArticle?.news_id, analysisById]);

  const handleRunAnalysis = useCallback(
    async (newsId: string, force: boolean) => {
      setAnalyzing(true);
      setAnalysisError(null);
      try {
        const res = await analyzeNewsItem(newsId, force);
        setAnalysisById((prev) => ({ ...prev, [newsId]: res }));
        setItems((prev) =>
          prev.map((it) =>
            it.news_id === newsId
              ? {
                  ...it,
                  has_analysis: true,
                  importance_level: res.importance_level,
                  sentiment_polarity: res.sentiment,
                  authenticity_score: res.credibility_score,
                }
              : it,
          ),
        );
      } catch (err) {
        setAnalysisError(parseApiError(err, locale));
      } finally {
        setAnalyzing(false);
      }
    },
    [locale],
  );

  const selectedAnalysis = selectedArticle ? (analysisById[selectedArticle.news_id] ?? null) : null;

  const openSettings = (tab: 'news' | 'llm' = 'news') => {
    setSettingsTab(tab);
    setSettingsOpen(true);
  };

  if (configLoading) {
    return (
      <section className="logs-page" aria-label={t('news.aria')}>
        <div className="logs-toolbar">
          <div className="flex items-center gap-2.5">
            <Newspaper size={15} style={{ color: 'var(--accent)' }} />
            <span className="text-[0.84rem] font-semibold text-[var(--ink)]">
              {t('news.title')}
            </span>
          </div>
        </div>
        <div className="flex flex-1 items-center justify-center">
          <span className="text-[0.78rem] text-[var(--ink-soft)]">{t('news.loadingList')}</span>
        </div>
      </section>
    );
  }

  return (
    <section className="logs-page" aria-label={t('news.aria')} data-testid="news-workspace">
      {/* Top Bar (primary sidebar page — no redundant Back button) */}
      <div className="logs-toolbar">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <div className="flex items-center gap-2 pr-1">
            <Newspaper size={15} style={{ color: 'var(--accent)' }} />
            <div className="flex flex-col leading-tight">
              <span className="eyebrow">{t('news.eyebrow')}</span>
              <span className="text-[0.82rem] font-semibold text-[var(--ink)]">
                {t('news.title')}
              </span>
            </div>
          </div>

          {!onboardingRequired && (
            <>
              <div
                className="seg seg--compact shrink-0"
                role="tablist"
                aria-label={t('news.title')}
                data-testid="news-topic-tabs"
              >
                {TOPIC_TABS.map((tab) => (
                  <button
                    key={tab.id}
                    type="button"
                    role="tab"
                    aria-selected={activeTab === tab.id}
                    data-testid={`news-tab-${tab.id}`}
                    className="seg__item whitespace-nowrap"
                    data-active={activeTab === tab.id}
                    onClick={() => setActiveTab(tab.id)}
                  >
                    {t(tab.labelKey)}
                  </button>
                ))}
              </div>

              <div className="relative flex items-center">
                <input
                  type="text"
                  data-testid="news-symbol-filter"
                  className="input h-7 w-[9.2rem] pr-6 font-mono text-[0.7rem] uppercase"
                  placeholder={t('news.symbolPlaceholder')}
                  value={symbolFilter}
                  onChange={(e) => setSymbolFilter(e.target.value)}
                />
                {symbolFilter && (
                  <button
                    type="button"
                    className="absolute right-1.5 text-[var(--ink-soft)] hover:text-[var(--ink)]"
                    onClick={() => setSymbolFilter('')}
                    title={t('news.clearSymbolTitle')}
                  >
                    <X size={11} />
                  </button>
                )}
              </div>

              <div className="relative flex items-center">
                <Search
                  size={12}
                  className="pointer-events-none absolute left-2 text-[var(--ink-faint)]"
                />
                <input
                  type="text"
                  data-testid="news-search-input"
                  className="input h-7 w-[12.5rem] pl-7 text-[0.7rem]"
                  placeholder={t('news.searchPlaceholder')}
                  value={searchInput}
                  onChange={(e) => setSearchInput(e.target.value)}
                />
              </div>
            </>
          )}
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {!onboardingRequired && (
            <>
              <span className="chip chip--quiet num" data-testid="news-total-chip">
                {t('news.countTotal', { total: totalItems })}
              </span>
              <button
                type="button"
                data-testid="news-brief-btn"
                className="btn btn--ghost h-7 px-2.5 text-[0.7rem] whitespace-nowrap"
                onClick={() => setBriefOpen(true)}
              >
                <FileText size={11} />
                <span>{t('news.briefBtn')}</span>
              </button>
              <button
                type="button"
                data-testid="news-refresh-btn"
                className="btn btn--primary h-7 px-3 text-[0.7rem]"
                onClick={() => void handleSyncNow()}
                disabled={isSyncing}
              >
                <RefreshCw size={11} className={isSyncing ? 'spin' : ''} />
                <span>{isSyncing ? t('news.refreshingBtn') : t('news.refreshBtn')}</span>
              </button>
            </>
          )}

          <button
            type="button"
            data-testid="news-settings-btn"
            className="btn btn--ghost h-7 px-2.5 text-[0.7rem]"
            onClick={() => openSettings('news')}
          >
            <Settings size={11} />
            <span>{t('news.settingsBtn')}</span>
          </button>
        </div>
      </div>

      {/* Sync progress bar & notices */}
      {showSyncBar && (
        <SmartProgressBar
          active={showSyncBar}
          variant="inline"
          label={t('news.syncProgressLabel')}
          testId="news-sync-progress"
        />
      )}

      {syncNotice && (
        <div
          className="flex items-center justify-between rounded-md border border-[var(--line)] bg-[var(--surface)] px-3 py-1.5 text-[0.72rem] text-[var(--ink)]"
          data-testid="news-sync-banner"
        >
          <span>{syncNotice}</span>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[0.64rem]"
            onClick={() => setSyncNotice(null)}
          >
            {t('news.dismissBanner')}
          </button>
        </div>
      )}

      {!onboardingRequired && !hasCloudLlmReady && !weakBannerDismissed && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--line)] bg-[var(--surface)] px-3 py-1.5 text-[0.7rem]"
          data-testid="news-llm-weak-banner"
        >
          <span className="text-[var(--ink-soft)]">{t('news.llmMissingWeakBanner')}</span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost h-6 px-2.5 text-[0.66rem]"
              onClick={() => openSettings('llm')}
            >
              <Cpu size={11} />
              <span>{t('news.llmMissingAction')}</span>
            </button>
            <button
              type="button"
              className="btn btn--quiet h-6 px-2 text-[0.64rem]"
              onClick={() => setWeakBannerDismissed(true)}
            >
              {t('news.dismissBanner')}
            </button>
          </div>
        </div>
      )}

      {error && (
        <div className="note note--danger flex items-center justify-between gap-2 text-[0.72rem]">
          <span>
            {error.title}: {error.message}
          </span>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[0.64rem]"
            onClick={() => setError(null)}
          >
            {t('news.dismissBanner')}
          </button>
        </div>
      )}

      {/* Scenario A: Zero-Friction 2-Step Onboarding Card */}
      {onboardingRequired ? (
        <div
          className="flex-1 min-h-0 overflow-y-auto py-1"
          data-testid="news-onboarding-guide"
        >
          <div className="moss-card mx-auto w-full max-w-[74rem] gap-4 p-5">
            <div className="border-b border-[var(--line)] pb-3">
              <span className="eyebrow" style={{ color: 'var(--accent)' }}>
                {t('news.onbEyebrow')}
              </span>
              <h1 className="display mt-1 text-[1.18rem] text-[var(--ink)]">
                {t('news.onbTitle')}
              </h1>
              <p className="mt-1 max-w-[60rem] text-[0.76rem] leading-relaxed text-[var(--ink-soft)]">
                {t('news.onbSubtitle')}
              </p>
            </div>

            <NewsLlmConfigForm
              mode="onboarding"
              newsConfig={newsConfig}
              llmConfig={llmConfig}
              onConfigUpdated={(nextN, nextL) => {
                setNewsConfig(nextN);
                setLlmConfig(nextL);
              }}
              onSaveAndSyncComplete={() => {
                setEnteredTerminalOnce(true);
                setSkippedOnboarding(true);
                void handleSyncNow();
              }}
              onSkipOnboarding={handleSkipOnboarding}
            />
          </div>
        </div>
      ) : (
        /* Scenario B: Dual-Pane Authoritative News Terminal */
        <div className="grid flex-1 min-h-0 grid-cols-1 gap-3 lg:grid-cols-12">
          {/* Left Pane: Structured Wire List */}
          <div
            className="moss-card flex min-h-0 flex-col overflow-hidden p-0 lg:col-span-5"
            data-testid="news-feed-list"
          >
            <div className="flex-1 min-h-0 overflow-y-auto divide-y divide-[var(--hairline)]">
              {listLoading && !hasLoadedList ? (
                <div className="flex flex-col gap-3 p-4">
                  {[0, 1, 2, 3].map((rowIdx) => (
                    <div
                      key={rowIdx}
                      className="flex flex-col gap-1.5 rounded-md border border-[var(--hairline)] bg-[var(--surface-sunk)] p-3"
                    >
                      <div className="h-3 w-28 rounded bg-[var(--line)]" />
                      <div className="h-4 w-full rounded bg-[var(--line)]" />
                      <div className="h-3 w-2/3 rounded bg-[var(--line)]" />
                    </div>
                  ))}
                  <span className="text-center text-[0.7rem] text-[var(--ink-soft)]">
                    {t('news.loadingList')}
                  </span>
                </div>
              ) : emptyWatchlistMode ? (
                <div
                  className="flex h-full flex-col items-center justify-center gap-2.5 p-6 text-center"
                  data-testid="news-empty-watchlist"
                >
                  <Newspaper size={22} className="text-[var(--ink-faint)]" />
                  <h3 className="text-[0.84rem] font-semibold text-[var(--ink)]">
                    {t('news.emptyWatchlistTitle')}
                  </h3>
                  <p className="max-w-[20rem] text-[0.72rem] text-[var(--ink-soft)]">
                    {t('news.emptyWatchlistDesc')}
                  </p>
                  <button
                    type="button"
                    className="btn btn--primary h-8 px-3.5 text-[0.72rem]"
                    onClick={onBackToMarket}
                  >
                    {t('news.emptyWatchlistBtn')}
                  </button>
                </div>
              ) : items.length === 0 ? (
                <div
                  className="flex h-full flex-col items-center justify-center gap-2 p-6 text-center"
                  data-testid="news-empty-list"
                >
                  <Newspaper size={22} className="text-[var(--ink-faint)]" />
                  <h3 className="text-[0.84rem] font-semibold text-[var(--ink)]">
                    {t('news.emptyListTitle')}
                  </h3>
                  <p className="max-w-[22rem] text-[0.72rem] text-[var(--ink-soft)]">
                    {t('news.emptyListDesc')}
                  </p>
                </div>
              ) : (
                items.map((item) => {
                  const isActive = selectedArticle?.news_id === item.news_id;
                  return (
                    <div
                      key={item.news_id}
                      role="button"
                      tabIndex={0}
                      data-testid={`news-list-item-${item.news_id}`}
                      data-active={isActive}
                      onClick={() => setSelectedId(item.news_id)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') {
                          e.preventDefault();
                          setSelectedId(item.news_id);
                        }
                      }}
                      className={`flex cursor-pointer flex-col gap-1.5 px-3.5 py-2.5 transition-colors ${
                        isActive
                          ? 'bg-[var(--accent-soft)]'
                          : 'hover:bg-[var(--surface-sunk)]'
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-1.5 text-[0.64rem]">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-mono text-[var(--ink-soft)] num">
                            {formatNewsLocalTime(item.published_at, locale)}
                          </span>
                          <span className="font-semibold text-[var(--ink)]">
                            {item.source_name}
                          </span>
                          <span className="chip chip--quiet">
                            {t(sourceTierLabelKey(item.source_tier))}
                          </span>
                          <span className="chip chip--quiet">
                            {t(categoryLabelKey(item.category))}
                          </span>
                        </div>
                        <div className="flex shrink-0 items-center gap-1">
                          {item.has_analysis && item.importance_level ? (
                            <>
                              <span
                                data-testid={`news-list-imp-${item.news_id}`}
                                className={`chip ${
                                  item.importance_level === 'P0'
                                    ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent)] font-semibold'
                                    : 'chip--quiet'
                                }`}
                              >
                                {item.importance_level}
                              </span>
                              {item.sentiment_polarity && (
                                <span
                                  className={`delta ${resolveNewsSentimentDeltaClass(item.sentiment_polarity)}`}
                                >
                                  {item.sentiment_polarity === 'bullish'
                                    ? t('news.sentBullish')
                                    : item.sentiment_polarity === 'bearish'
                                      ? t('news.sentBearish')
                                      : t('news.sentNeutral')}
                                </span>
                              )}
                            </>
                          ) : (
                            <span className="chip chip--quiet">{t('news.pendingAnalysisBadge')}</span>
                          )}
                        </div>
                      </div>

                      <div className="text-[0.78rem] font-medium leading-snug text-[var(--ink)]">
                        {item.title}
                      </div>

                      {item.related_symbols.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1">
                          {item.related_symbols.slice(0, 6).map((sym) => (
                            <button
                              key={sym}
                              type="button"
                              data-testid={`news-item-symbol-${sym}`}
                              className="rounded border border-[var(--line-strong)] bg-[var(--surface-sunk)] px-1.5 py-0.5 font-mono text-[0.6rem] text-[var(--accent)] hover:border-[var(--accent)]"
                              onClick={(e) => {
                                e.stopPropagation();
                                setSymbolFilter(sym);
                              }}
                            >
                              {sym}
                            </button>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>

            {items.length < totalItems && (
              <div className="flex justify-center border-t border-[var(--line)] bg-[var(--surface-sunk)] p-2">
                <button
                  type="button"
                  data-testid="news-load-more-btn"
                  className="btn btn--ghost h-7 px-4 text-[0.7rem]"
                  onClick={() => void loadFeed({ append: true, offset: items.length })}
                  disabled={loadingMore}
                >
                  {t('news.loadMoreBtn', { remaining: totalItems - items.length })}
                </button>
              </div>
            )}
          </div>

          {/* Right Pane: Reader + 0.7.4 Reserved AI Analysis Slots */}
          <div
            className="moss-card flex min-h-0 flex-col gap-4 overflow-y-auto p-5 lg:col-span-7"
            data-testid="news-detail-pane"
          >
            {selectedArticle ? (
              <>
                <div className="flex flex-col gap-2 border-b border-[var(--line)] pb-3.5">
                  <div className="flex flex-wrap items-center gap-1.5 text-[0.66rem]">
                    <span className="font-semibold text-[var(--accent)]">
                      {selectedArticle.source_name}
                    </span>
                    <span className="chip chip--quiet">
                      {t(sourceTierLabelKey(selectedArticle.source_tier))}
                    </span>
                    <span className="chip chip--quiet">
                      {t(categoryLabelKey(selectedArticle.category))}
                    </span>
                    <span className="font-mono text-[var(--ink-soft)] num">
                      {t('news.publishedAtLabel')}:{' '}
                      {formatNewsLocalTime(selectedArticle.published_at, locale)} (
                      {formatNewsUtcTime(selectedArticle.published_at)})
                    </span>
                  </div>

                  <h2
                    className="text-[1.06rem] font-semibold leading-snug text-[var(--ink)]"
                    data-testid="news-detail-title"
                  >
                    {selectedArticle.title}
                  </h2>

                  <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      {selectedArticle.related_symbols.length > 0 && (
                        <>
                          <span className="eyebrow">{t('news.relatedSymbolsLabel')}:</span>
                          {selectedArticle.related_symbols.map((sym) => (
                            <button
                              key={sym}
                              type="button"
                              data-testid={`news-detail-jump-${sym}`}
                              className="moss-pill inline-flex items-center gap-1 font-mono text-[0.66rem]"
                              onClick={() => onSelectMarketSymbol(sym)}
                            >
                              <LineChart size={11} style={{ color: 'var(--accent)' }} />
                              <span>{t('news.jumpToKlineBtn', { symbol: sym })}</span>
                            </button>
                          ))}
                        </>
                      )}
                    </div>

                    {isSafeHttpUrl(selectedArticle.raw_url) ? (
                      <a
                        href={selectedArticle.raw_url}
                        target="_blank"
                        rel="noopener noreferrer"
                        data-testid="news-open-original-link"
                        className="btn btn--ghost h-7 px-3 text-[0.7rem]"
                      >
                        <span>{t('news.openOriginalBtn')}</span>
                        <ExternalLink size={11} />
                      </a>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-[0.68rem] text-[var(--err-ink)]">
                        <ShieldAlert size={12} />
                        <span>{t('news.unsafeUrlNotice')}</span>
                      </span>
                    )}
                  </div>
                </div>

                <div
                  className="text-[0.82rem] leading-relaxed text-[var(--ink-soft)]"
                  data-testid="news-detail-summary"
                >
                  {selectedArticle.summary || selectedArticle.title}
                </div>

                {/* 0.7.4 Cloud AI Deep Analysis & Real Price-Volume Verification Panel */}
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
                        <span
                          className="chip chip--quiet"
                          data-testid="news-analysis-cache-badge"
                        >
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
                          className="btn btn--ghost h-7 px-2.5 text-[0.68rem]"
                          onClick={() => openSettings('llm')}
                        >
                          <Cpu size={11} />
                          <span>{t('news.aiPanelGoConfig')}</span>
                        </button>
                      )}
                      {selectedAnalysis ? (
                        <button
                          type="button"
                          data-testid="news-reanalyze-btn"
                          className="btn btn--ghost h-7 px-3 text-[0.7rem]"
                          disabled={analyzing}
                          onClick={() => void handleRunAnalysis(selectedArticle.news_id, true)}
                        >
                          <RefreshCw size={11} className={analyzing ? 'spin' : ''} />
                          <span>
                            {analyzing ? t('news.analyzingBtn') : t('news.reanalyzeBtn')}
                          </span>
                        </button>
                      ) : (
                        <button
                          type="button"
                          data-testid="news-analyze-btn"
                          className="btn btn--primary h-7 px-3 text-[0.7rem]"
                          disabled={analyzing || analysisLoading}
                          onClick={() => void handleRunAnalysis(selectedArticle.news_id, false)}
                        >
                          <Sparkles size={11} />
                          <span>
                            {analyzing ? t('news.analyzingBtn') : t('news.analyzeBtn')}
                          </span>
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
                      className="flex flex-wrap items-center justify-between gap-2.5 rounded border border-[var(--err-ink)] bg-[var(--surface)] px-3 py-2.5 text-[0.72rem]"
                      data-testid="news-analysis-error"
                    >
                      <div className="flex min-w-0 flex-1 items-start gap-2">
                        <TriangleAlert
                          size={14}
                          className="mt-0.5 shrink-0 text-[var(--err-ink)]"
                        />
                        <div className="flex flex-col gap-0.5">
                          <span
                            className="font-semibold text-[var(--err-ink)]"
                            data-testid="news-analysis-error-title"
                          >
                            {analysisError.title}
                          </span>
                          <span className="text-[var(--ink-soft)]">{analysisError.message}</span>
                          {analysisError.hint && (
                            <span className="text-[0.66rem] text-[var(--ink-faint)]">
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
                          className="btn btn--ghost h-7 shrink-0 px-2.5 text-[0.68rem]"
                          onClick={() => openSettings('llm')}
                        >
                          <Cpu size={11} />
                          <span>{t('news.aiPanelGoConfig')}</span>
                        </button>
                      )}
                    </div>
                  )}

                  {selectedAnalysis ? (
                    <div className="flex flex-col gap-3">
                      {/* Dimensions 1–3 Summary Row */}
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
                          <div className="text-[0.68rem] text-[var(--ink-soft)]">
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
                            <span className="text-[0.74rem] font-medium text-[var(--ink)]">
                              {selectedAnalysis.event_type}
                            </span>
                          </div>
                          <span className="font-mono text-[0.64rem] text-[var(--ink-faint)]">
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
                          <span className="text-[0.68rem] leading-snug text-[var(--ink-soft)]">
                            {selectedAnalysis.core_logic}
                          </span>
                        </div>
                      </div>

                      {/* Dimension 4: Affected Targets & Risk Warnings */}
                      <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--hairline)] bg-[var(--surface)] px-3 py-2">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="eyebrow">{t('news.affectedTargetsLabel')}:</span>
                          {selectedAnalysis.affected_symbols.map((sym) => (
                            <button
                              key={sym}
                              type="button"
                              data-testid={`news-analysis-jump-${sym}`}
                              className="moss-pill inline-flex items-center gap-1 font-mono text-[0.66rem]"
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
                          <div className="flex flex-wrap items-center gap-1.5 text-[0.68rem] text-[var(--warn-ink)]">
                            <ShieldAlert size={11} />
                            <span>{selectedAnalysis.risk_warnings.join(' · ')}</span>
                          </div>
                        )}
                      </div>

                      {/* Dimension 5: Market Price Reaction Comparison */}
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

                        <p className="text-[0.74rem] leading-snug text-[var(--ink-soft)]">
                          {selectedAnalysis.reaction_summary}
                        </p>

                        {selectedAnalysis.symbol_snapshots.length > 0 && (
                          <div className="flex flex-col gap-1.5">
                            {selectedAnalysis.symbol_snapshots.map((snap) => (
                              <div
                                key={snap.symbol}
                                className="rounded border border-[var(--hairline)] bg-[var(--surface-sunk)] px-2.5 py-2"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-1.5 pb-1.5 text-[0.66rem]">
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
                                  <div className="grid grid-cols-3 gap-2 text-[0.68rem]">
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
                                        <span className="font-mono text-[0.6rem] text-[var(--ink-faint)] num">
                                          {t('news.snapshotVolRatio')}:{' '}
                                          {formatVolumeRatioLabel(col.pt?.volume_ratio)}
                                        </span>
                                      </div>
                                    ))}
                                  </div>
                                ) : (
                                  <div className="text-[0.68rem] text-[var(--ink-faint)]">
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
                    <>
                      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                        <div className="rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-2">
                          <span className="eyebrow">{t('news.aiPanelSlotAuthenticity')}</span>
                          <div className="mt-1 font-mono text-[0.78rem] text-[var(--ink-faint)]">—</div>
                        </div>
                        <div className="rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-2">
                          <span className="eyebrow">{t('news.aiPanelSlotImportance')}</span>
                          <div className="mt-1 font-mono text-[0.78rem] text-[var(--ink-faint)]">—</div>
                        </div>
                        <div className="rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-2">
                          <span className="eyebrow">{t('news.aiPanelSlotSentiment')}</span>
                          <div className="mt-1 font-mono text-[0.78rem] text-[var(--ink-faint)]">—</div>
                        </div>
                        <div className="rounded border border-[var(--hairline)] bg-[var(--surface)] px-2.5 py-2">
                          <span className="eyebrow">{t('news.aiPanelSlotReaction')}</span>
                          <div className="mt-1 font-mono text-[0.78rem] text-[var(--ink-faint)]">—</div>
                        </div>
                      </div>
                      {!hasCloudLlmReady && (
                        <p className="text-[0.7rem] text-[var(--ink-soft)]">
                          {t('news.aiPanelNeedLlm')}
                        </p>
                      )}
                    </>
                  )}
                </div>
              </>
            ) : (
              <div className="flex h-full flex-col items-center justify-center gap-2 text-center">
                <Newspaper size={26} className="text-[var(--ink-faint)]" />
                <h3 className="text-[0.88rem] font-semibold text-[var(--ink)]">
                  {t('news.detailEmptyTitle')}
                </h3>
                <p className="max-w-[24rem] text-[0.74rem] text-[var(--ink-soft)]">
                  {t('news.detailEmptyDesc')}
                </p>
              </div>
            )}
          </div>
        </div>
      )}

      <NewsBriefModal
        isOpen={briefOpen}
        watchlistSymbols={watchlistSymbols}
        hasCloudLlmReady={hasCloudLlmReady}
        onClose={() => setBriefOpen(false)}
        onOpenLlmSettings={() => openSettings('llm')}
        onSelectMarketSymbol={onSelectMarketSymbol}
      />

      <NewsLlmSettingsModal
        isOpen={settingsOpen}
        initialTab={settingsTab}
        newsConfig={newsConfig}
        llmConfig={llmConfig}
        onClose={() => setSettingsOpen(false)}
        onConfigUpdated={(nextN, nextL) => {
          setNewsConfig(nextN);
          setLlmConfig(nextL);
          if (nextN.has_cloud_llm_ready) {
            setSkippedOnboarding(false);
          }
        }}
      />
    </section>
  );
};
