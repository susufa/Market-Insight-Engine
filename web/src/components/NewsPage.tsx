import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  BarChart3,
  Cpu,
  Database,
  ExternalLink,
  FileText,
  LineChart,
  Newspaper,
  RefreshCw,
  Search,
  Settings,
  ShieldAlert,
  X,
} from 'lucide-react';
import {
  analyzeNewsItem,
  fetchLlmConfig,
  fetchNewsAnalysis,
  fetchNewsConfig,
  fetchNewsItems,
  rebuildNewsSemanticIndex,
  searchNewsHybrid,
  syncAuthoritativeNews,
} from '../api';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { emitToast } from '../hooks/useToast';
import { isInputLikeTarget } from '../hooks/useWatchlistShortcuts';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import {
  getNewsSessionState,
  patchNewsSessionState,
} from '../lib/newsSessionState';
import {
  buildNewsItemsQueryParams,
  computeOnboardingRequired,
  formatNewsDisplayParts,
  formatNewsLocalTime,
  formatNewsRelativeTime,
  formatNewsUtcTime,
  groupNewsByDate,
  hasConfiguredCloudLlm,
  isSafeHttpUrl,
  markNewsIdAsRead,
  readNewsOnboardingDismissed,
  readStoredNewsReadIds,
  resolveNewsSentimentDeltaClass,
  writeNewsOnboardingDismissed,
} from '../lib/newsUtils';
import type {
  LLMGatewayConfigSummary,
  NewsAnalysisResult,
  NewsArticleItem,
  NewsCategory,
  NewsConfigResponse,
  NewsMatchType,
  NewsTopicTab,
  SettingsTabId,
} from '../types';
import { NewsBriefModal } from './NewsBriefModal';
import { NewsAiAnalysisPanel } from './NewsAiAnalysisPanel';
import { MacroCalendarPanel } from './MacroCalendarPanel';
import { NewsEventStudyView } from './NewsEventStudyView';
import { NewsLlmConfigForm } from './NewsLlmConfigForm';
import { SmartProgressBar } from './SmartProgressBar';

type NewsFeedRow = NewsArticleItem & {
  match_type?: NewsMatchType;
  relevance_score?: number;
  highlight_snippet?: string;
};

interface NewsPageProps {
  onBackToMarket: () => void;
  onSelectMarketSymbol: (symbol: string) => void;
  onOpenSettings?: (tab?: SettingsTabId) => void;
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
  onOpenSettings,
  watchlistSymbols,
  selectedMarketSymbol: _selectedMarketSymbol = '',
  focusedNewsId = null,
  onConsumeFocusedNewsId,
}) => {
  const { locale, t } = useI18n();

  const [configLoading, setConfigLoading] = useState(true);
  const [newsConfig, setNewsConfig] = useState<NewsConfigResponse | null>(null);
  const [llmConfig, setLlmConfig] = useState<LLMGatewayConfigSummary | null>(null);
  const [skippedOnboarding, setSkippedOnboarding] = useState(
    () => Boolean(focusedNewsId) || readNewsOnboardingDismissed(),
  );
  const [enteredTerminalOnce, setEnteredTerminalOnce] = useState(
    () => Boolean(focusedNewsId) || readNewsOnboardingDismissed(),
  );
  const [weakBannerDismissed, setWeakBannerDismissed] = useState(false);

  const [briefOpen, setBriefOpen] = useState(false);

  const savedSession = useMemo(() => getNewsSessionState(), []);
  const [activeTab, setActiveTab] = useState<NewsTopicTab>(
    () => (focusedNewsId ? 'all' : savedSession.activeTab),
  );
  const [newsSubView, setNewsSubView] = useState<'stream' | 'event_study' | 'calendar'>(
    () => (focusedNewsId ? 'stream' : savedSession.newsSubView),
  );
  const [symbolFilter, setSymbolFilter] = useState(() => (focusedNewsId ? '' : savedSession.symbolFilter));
  const [searchInput, setSearchInput] = useState(() => (focusedNewsId ? '' : savedSession.searchInput));
  const [debouncedQuery, setDebouncedQuery] = useState(() => (focusedNewsId ? '' : savedSession.searchInput.trim()));
  const [searchMode, setSearchMode] = useState<'exact' | 'hybrid'>(savedSession.searchMode);
  const [enteredFromChart, setEnteredFromChart] = useState(() => Boolean(focusedNewsId) || savedSession.enteredFromChart);
  const [missingFocusedId, setMissingFocusedId] = useState<string | null>(null);
  const [indexedCount, setIndexedCount] = useState<number | null>(null);
  const [rebuildingIndex, setRebuildingIndex] = useState(false);

  const [items, setItems] = useState<NewsFeedRow[]>([]);
  const [totalItems, setTotalItems] = useState(0);
  const [selectedId, setSelectedId] = useState<string | null>(focusedNewsId ?? savedSession.selectedId);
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
  const [readIds, setReadIds] = useState<string[]>(readStoredNewsReadIds);

  const showSyncBar = useDelayedLoading(isSyncing, 250, 280);
  const showAnalyzeBar = useDelayedLoading(analyzing, 250, 280);
  const requestSeqRef = useRef(0);
  const itemRefs = useRef<Record<string, HTMLDivElement | null>>({});
  const listScrollRef = useRef<HTMLDivElement | null>(null);
  const scrollRestoredRef = useRef(false);
  const pendingFocusedIdRef = useRef<string | null>(focusedNewsId ?? null);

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
        let fetchedItems: NewsFeedRow[];
        let fetchedTotal: number;
        if (debouncedQuery && searchMode === 'hybrid') {
          const cleanSym = symbolFilter.trim().toUpperCase();
          const res = await searchNewsHybrid({
            q: debouncedQuery,
            mode: 'hybrid',
            symbol: cleanSym || undefined,
            category:
              activeTab !== 'all' && activeTab !== 'watchlist'
                ? (activeTab as NewsCategory)
                : undefined,
            limit: activeTab === 'watchlist' && !cleanSym ? 100 : PAGE_SIZE,
            offset,
          });
          setIndexedCount(res.indexed_count);
          if (activeTab === 'watchlist' && !cleanSym) {
            const watchSet = new Set(watchlistSymbols.map((s) => s.trim().toUpperCase()));
            fetchedItems = res.items.filter((it) =>
              it.related_symbols.some((s) => watchSet.has(s.toUpperCase())),
            );
            fetchedTotal = fetchedItems.length;
          } else {
            fetchedItems = res.items;
            fetchedTotal = res.total;
          }
        } else {
          const res = await fetchNewsItems(built.params);
          fetchedItems = res.items;
          fetchedTotal = res.total;
        }
        if (seq !== requestSeqRef.current) return;
        setTotalItems(fetchedTotal);
        setItems((prev) => {
          const next = append ? [...prev, ...fetchedItems] : fetchedItems;
          if (!append) {
            const pendingTarget = pendingFocusedIdRef.current;
            if (pendingTarget) {
              const found = next.some((it) => it.news_id === pendingTarget);
              if (found) {
                setMissingFocusedId(null);
                setSelectedId(pendingTarget);
              } else {
                setMissingFocusedId(pendingTarget);
                setSelectedId((cur) =>
                  cur && next.some((it) => it.news_id === cur) ? cur : (next[0]?.news_id ?? null),
                );
              }
              pendingFocusedIdRef.current = null;
            } else {
              setSelectedId((cur) =>
                cur && next.some((it) => it.news_id === cur)
                  ? cur
                  : (next[0]?.news_id ?? null),
              );
            }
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
    [activeTab, symbolFilter, debouncedQuery, searchMode, watchlistSymbols, locale],
  );

  // Hydrate offline semantic index count quietly once inside terminal mode
  useEffect(() => {
    if (configLoading || onboardingRequired) return;
    let cancelled = false;
    void searchNewsHybrid({ q: '', mode: 'hybrid', limit: 1 })
      .then((res) => {
        if (!cancelled) setIndexedCount(res.indexed_count);
      })
      .catch(() => {
        /* non-fatal status lookup */
      });
    return () => {
      cancelled = true;
    };
  }, [configLoading, onboardingRequired]);

  const handleRebuildSemanticIndex = useCallback(async () => {
    setRebuildingIndex(true);
    try {
      const res = await rebuildNewsSemanticIndex(true);
      setIndexedCount(res.indexed_count);
      emitToast({
        message: t('news.indexRebuiltToast', {
          count: res.indexed_count,
          backend: res.backend,
        }),
        variant: 'success',
      });
      if (debouncedQuery && searchMode === 'hybrid') {
        await loadFeed({ append: false, offset: 0 });
      }
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setRebuildingIndex(false);
    }
  }, [debouncedQuery, loadFeed, locale, searchMode, t]);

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
    writeNewsOnboardingDismissed(true);
    setEnteredTerminalOnce(true);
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

  // Persist news session state across tab/page navigation (UI20)
  useEffect(() => {
    patchNewsSessionState({
      activeTab,
      newsSubView,
      symbolFilter,
      searchInput,
      searchMode,
      selectedId,
      enteredFromChart,
    });
  }, [activeTab, newsSubView, symbolFilter, searchInput, searchMode, selectedId, enteredFromChart]);

  // Restore scroll anchor once list hydrates after returning to NewsPage
  useEffect(() => {
    if (!hasLoadedList || scrollRestoredRef.current) return;
    scrollRestoredRef.current = true;
    const node = listScrollRef.current;
    if (!node) return;
    if (selectedId && itemRefs.current[selectedId]) {
      itemRefs.current[selectedId]?.scrollIntoView({ block: 'nearest' });
    } else if (savedSession.listScrollTop > 0) {
      node.scrollTop = savedSession.listScrollTop;
    }
  }, [hasLoadedList, selectedId, savedSession.listScrollTop]);

  // If navigated from a K-line Chart event marker, auto-focus that news_id
  useEffect(() => {
    if (!focusedNewsId) return;
    pendingFocusedIdRef.current = focusedNewsId;
    setMissingFocusedId(null);
    setEnteredFromChart(true);
    setSkippedOnboarding(true);
    setNewsSubView('stream');
    setActiveTab('all');
    setSymbolFilter('');
    setSearchInput('');
    setDebouncedQuery('');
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

  useEffect(() => {
    if (!selectedArticle?.news_id || onboardingRequired) return;
    setReadIds((prev) => markNewsIdAsRead(prev, selectedArticle.news_id));
  }, [selectedArticle?.news_id, onboardingRequired]);

  const groupedItems = useMemo(() => groupNewsByDate(items), [items]);
  const readSet = useMemo(() => new Set(readIds), [readIds]);

  useEffect(() => {
    if (onboardingRequired || briefOpen || newsSubView !== 'stream' || items.length === 0) {
      return undefined;
    }
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (isInputLikeTarget(e.target)) return;
      const curIdx = selectedArticle ? items.findIndex((i) => i.news_id === selectedArticle.news_id) : -1;
      if (e.key === 'ArrowDown' || e.key === 'j') {
        e.preventDefault();
        const nextItem = items[curIdx < 0 ? 0 : Math.min(items.length - 1, curIdx + 1)];
        if (nextItem) {
          setSelectedId(nextItem.news_id);
          itemRefs.current[nextItem.news_id]?.scrollIntoView({ block: 'nearest' });
        }
        return;
      }
      if (e.key === 'ArrowUp' || e.key === 'k') {
        e.preventDefault();
        const prevItem = items[curIdx <= 0 ? 0 : curIdx - 1];
        if (prevItem) {
          setSelectedId(prevItem.news_id);
          itemRefs.current[prevItem.news_id]?.scrollIntoView({ block: 'nearest' });
        }
        return;
      }
      if (e.key === 'Enter' && selectedArticle) {
        if (document.activeElement && document.activeElement.tagName === 'BUTTON') return;
        e.preventDefault();
        if (!selectedAnalysis && !analyzing && !analysisLoading) {
          void handleRunAnalysis(selectedArticle.news_id, false);
        }
        return;
      }
      if ((e.key === 'o' || e.key === 'O') && selectedArticle && isSafeHttpUrl(selectedArticle.raw_url)) {
        e.preventDefault();
        window.open(selectedArticle.raw_url, '_blank', 'noopener,noreferrer');
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [
    onboardingRequired,
    briefOpen,
    newsSubView,
    items,
    selectedArticle,
    selectedAnalysis,
    analyzing,
    analysisLoading,
    handleRunAnalysis,
  ]);

  const openSettings = (_tab: 'news' | 'llm' = 'news') => {
    onOpenSettings?.('news_llm');
  };

  if (configLoading) {
    return (
      <section className="logs-page" aria-label={t('news.aria')}>
        <div className="logs-toolbar">
          <span className="text-[0.95rem] font-semibold text-[var(--ink)]">
            {t('news.title')}
          </span>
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
        <div className="flex min-w-0 flex-wrap items-center gap-2.5">
          <h1 className="pr-1 text-[0.95rem] font-semibold text-[var(--ink)]">
            {t('news.title')}
          </h1>

          {enteredFromChart && (
            <button
              type="button"
              data-testid="news-return-origin-btn"
              className="btn btn--quiet h-7 px-2 text-[length:var(--text-xs)] whitespace-nowrap"
              onClick={onBackToMarket}
            >
              {t('news.returnToChartBtn')}
            </button>
          )}

          {!onboardingRequired && (
            <div
              className="seg seg--compact shrink-0"
              role="tablist"
              aria-label={t('news.title')}
              data-testid="news-subview-tabs"
            >
              <button
                type="button"
                role="tab"
                aria-selected={newsSubView === 'stream'}
                data-testid="news-subview-stream"
                className="seg__item whitespace-nowrap"
                data-active={newsSubView === 'stream'}
                onClick={() => setNewsSubView('stream')}
              >
                {t('news.viewStream')}
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={newsSubView === 'event_study'}
                data-testid="news-subview-event-study"
                className="seg__item flex items-center gap-1 whitespace-nowrap"
                data-active={newsSubView === 'event_study'}
                onClick={() => setNewsSubView('event_study')}
              >
                <BarChart3 size={11} />
                <span>{t('news.viewEventStudy')}</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={newsSubView === 'calendar'}
                data-testid="news-subview-calendar"
                className="seg__item flex items-center gap-1 whitespace-nowrap"
                data-active={newsSubView === 'calendar'}
                onClick={() => setNewsSubView('calendar')}
              >
                <span>{t('news.viewCalendar')}</span>
              </button>
            </div>
          )}

          {!onboardingRequired && newsSubView === 'stream' && (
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
                  className="input h-7 w-[8.5rem] pr-6 font-mono text-[length:var(--text-xs)] uppercase"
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

              <div className="flex items-center gap-1.5">
                <div className="relative flex items-center">
                  <Search
                    size={12}
                    className="pointer-events-none absolute left-2 text-[var(--ink-faint)]"
                  />
                  <input
                    type="text"
                    data-testid="news-search-input"
                    className="input h-7 w-[11.5rem] pl-7 text-[length:var(--text-xs)]"
                    placeholder={t('news.searchPlaceholder')}
                    value={searchInput}
                    onChange={(e) => setSearchInput(e.target.value)}
                  />
                </div>
                <div
                  className="seg seg--compact shrink-0"
                  role="group"
                  aria-label={t('news.searchModeHybrid')}
                  data-testid="news-search-mode-toggle"
                >
                  <button
                    type="button"
                    data-testid="news-search-mode-exact"
                    className="seg__item whitespace-nowrap"
                    data-active={searchMode === 'exact'}
                    onClick={() => setSearchMode('exact')}
                  >
                    {t('news.searchModeExact')}
                  </button>
                  <button
                    type="button"
                    data-testid="news-search-mode-hybrid"
                    className="seg__item whitespace-nowrap"
                    data-active={searchMode === 'hybrid'}
                    onClick={() => setSearchMode('hybrid')}
                  >
                    {t('news.searchModeHybrid')}
                  </button>
                </div>
                {indexedCount !== null && (
                  <span
                    className="chip chip--quiet font-mono num whitespace-nowrap"
                    data-testid="news-index-count"
                  >
                    <Database size={11} />
                    <span>{t('news.indexCountChip', { count: indexedCount })}</span>
                  </span>
                )}
                <button
                  type="button"
                  data-testid="news-rebuild-index-btn"
                  className="btn btn--ghost h-7 px-2 text-[length:var(--text-xs)] whitespace-nowrap"
                  disabled={rebuildingIndex}
                  onClick={() => void handleRebuildSemanticIndex()}
                >
                  <RefreshCw size={11} className={rebuildingIndex ? 'spin' : ''} />
                  <span>
                    {rebuildingIndex ? t('news.indexRebuildingBtn') : t('news.indexRebuildBtn')}
                  </span>
                </button>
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
                className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)] whitespace-nowrap"
                onClick={() => setBriefOpen(true)}
              >
                <FileText size={11} />
                <span>{t('news.briefBtn')}</span>
              </button>
              <button
                type="button"
                data-testid="news-refresh-btn"
                className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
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
            className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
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
          className="flex items-center justify-between rounded-md border border-[var(--line)] bg-[var(--surface)] px-3 py-1.5 text-[length:var(--text-xs)] text-[var(--ink)]"
          data-testid="news-sync-banner"
        >
          <span>{syncNotice}</span>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
            onClick={() => setSyncNotice(null)}
          >
            {t('news.dismissBanner')}
          </button>
        </div>
      )}

      {!onboardingRequired && !hasCloudLlmReady && !weakBannerDismissed && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--line)] bg-[var(--surface)] px-3 py-1.5 text-[length:var(--text-xs)]"
          data-testid="news-llm-weak-banner"
        >
          <span className="text-[var(--ink-soft)]">{t('news.llmMissingWeakBanner')}</span>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost h-6 px-2.5 text-[length:var(--text-xs)]"
              onClick={() => openSettings('llm')}
            >
              <Cpu size={11} />
              <span>{t('news.llmMissingAction')}</span>
            </button>
            <button
              type="button"
              className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
              onClick={() => setWeakBannerDismissed(true)}
            >
              {t('news.dismissBanner')}
            </button>
          </div>
        </div>
      )}

      {missingFocusedId && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--warn-ink)] bg-[var(--surface)] px-3 py-1.5 text-[length:var(--text-xs)] text-[var(--warn-ink)]"
          data-testid="news-focused-missing-banner"
          role="status"
        >
          <span>{t('news.focusedMissingNotice', { id: missingFocusedId })}</span>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
            onClick={() => setMissingFocusedId(null)}
          >
            {t('news.dismissBanner')}
          </button>
        </div>
      )}

      {error && (
        <div className="note note--danger flex items-center justify-between gap-2 text-[length:var(--text-xs)]">
          <span>
            {error.title}: {error.message}
          </span>
          <button
            type="button"
            className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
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
              configError={error}
              onRetryConfig={() => void loadConfigs()}
              onConfigUpdated={(nextN, nextL) => {
                setNewsConfig(nextN);
                setLlmConfig(nextL);
              }}
              onSaveAndSyncComplete={() => {
                writeNewsOnboardingDismissed(true);
                setEnteredTerminalOnce(true);
                setSkippedOnboarding(true);
                void handleSyncNow();
              }}
              onSkipOnboarding={handleSkipOnboarding}
            />
          </div>
        </div>
      ) : newsSubView === 'event_study' ? (
        <NewsEventStudyView onSelectMarketSymbol={onSelectMarketSymbol} />
      ) : newsSubView === 'calendar' ? (
        <MacroCalendarPanel onSelectMarketSymbol={onSelectMarketSymbol} />
      ) : (
        /* Scenario B: Dual-Pane Authoritative News Terminal */
        <div className="grid flex-1 min-h-0 grid-cols-1 gap-3 lg:grid-cols-12">
          {/* Left Pane: Structured Wire List */}
          <div
            className="moss-card flex min-h-0 flex-col overflow-hidden p-0 lg:col-span-5"
            data-testid="news-feed-list"
          >
            <div
              ref={listScrollRef}
              onScroll={(e) => {
                patchNewsSessionState({ listScrollTop: e.currentTarget.scrollTop });
              }}
              className="flex-1 min-h-0 overflow-y-auto divide-y divide-[var(--hairline)]"
            >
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
                  <span className="text-center text-[length:var(--text-xs)] text-[var(--ink-soft)]">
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
                  <p className="max-w-[20rem] text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                    {t('news.emptyWatchlistDesc')}
                  </p>
                  <button
                    type="button"
                    className="btn btn--primary h-8 px-3.5 text-[length:var(--text-xs)]"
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
                  <p className="max-w-[22rem] text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                    {t('news.emptyListDesc')}
                  </p>
                </div>
              ) : (
                groupedItems.map((bucket) => (
                  <div key={bucket.group} data-testid={`news-group-${bucket.group}`}>
                    <div className="sticky top-0 z-[1] border-b border-[var(--hairline)] bg-[var(--surface-sunk)] px-3.5 py-1.5 text-[length:var(--text-xs)] font-semibold text-[var(--ink-soft)]">
                      {bucket.group === 'today'
                        ? t('news.groupToday')
                        : bucket.group === 'yesterday'
                          ? t('news.groupYesterday')
                          : t('news.groupEarlier')}
                    </div>
                    {bucket.items.map((item) => {
                      const isActive = selectedArticle?.news_id === item.news_id;
                      const isRead = readSet.has(item.news_id);
                      return (
                        <div
                          key={item.news_id}
                          ref={(node) => {
                            itemRefs.current[item.news_id] = node;
                          }}
                          role="button"
                          tabIndex={0}
                          data-testid={`news-list-item-${item.news_id}`}
                          data-active={isActive}
                          data-read={isRead}
                          onClick={() => setSelectedId(item.news_id)}
                          onKeyDown={(e) => {
                            if (e.key === 'Enter' || e.key === ' ') {
                              e.preventDefault();
                              setSelectedId(item.news_id);
                            }
                          }}
                          className={`flex cursor-pointer flex-col gap-1.5 border-b border-[var(--hairline)] px-3.5 py-2.5 transition-colors ${
                            isActive
                              ? 'bg-[var(--accent-soft)]'
                              : isRead
                                ? 'news-card--read hover:bg-[var(--surface-sunk)]'
                                : 'hover:bg-[var(--surface-sunk)]'
                          }`}
                        >
                          <div className="flex items-center justify-between gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                            <span className="truncate font-semibold text-[var(--ink)]">
                              {item.source_name}
                            </span>
                            <span className="shrink-0 font-mono num text-[var(--ink-faint)]">
                              {formatNewsRelativeTime(item.published_at, locale)}
                            </span>
                          </div>

                          <div className="line-clamp-2 text-[length:var(--text-sm)] font-medium leading-snug text-[var(--ink)]">
                            {formatNewsDisplayParts(item.title, item.summary).listTitle}
                          </div>

                          {item.match_type && item.highlight_snippet && (
                            <div
                              className="line-clamp-1 text-[length:var(--text-xs)] text-[var(--ink-soft)]"
                              data-testid={`news-match-snippet-${item.news_id}`}
                            >
                              {item.highlight_snippet}
                            </div>
                          )}

                          <div className="flex flex-wrap items-center justify-between gap-1.5 text-[length:var(--text-xs)]">
                            <div className="flex flex-wrap items-center gap-1">
                              {item.match_type && (
                                <span
                                  data-testid={`news-match-badge-${item.news_id}`}
                                  className={`chip ${
                                    item.match_type === 'hybrid'
                                      ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)] font-semibold'
                                      : item.match_type === 'semantic'
                                        ? 'border-[var(--info-tint)] bg-[var(--surface-sunk)] text-[var(--info-ink)]'
                                        : 'chip--quiet'
                                  }`}
                                >
                                  {item.match_type === 'hybrid'
                                    ? t('news.matchHybrid')
                                    : item.match_type === 'semantic'
                                      ? t('news.matchSemantic')
                                      : t('news.matchExact')}
                                  {typeof item.relevance_score === 'number' && (
                                    <span className="ml-1 font-mono num">
                                      {item.relevance_score.toFixed(2)}
                                    </span>
                                  )}
                                </span>
                              )}
                              {item.has_analysis && item.importance_level && (
                                <span
                                  data-testid={`news-list-imp-${item.news_id}`}
                                  className={`chip ${
                                    item.importance_level === 'P0'
                                      ? 'border-[var(--accent)] bg-[var(--accent-soft)] text-[var(--accent-text)] font-semibold'
                                      : 'chip--quiet'
                                  }`}
                                >
                                  {item.importance_level}
                                </span>
                              )}
                              {item.has_analysis && item.sentiment_polarity ? (
                                <span
                                  className={`delta ${resolveNewsSentimentDeltaClass(item.sentiment_polarity)}`}
                                >
                                  {item.sentiment_polarity === 'bullish'
                                    ? `▲ ${t('news.sentBullish')}`
                                    : item.sentiment_polarity === 'bearish'
                                      ? `▼ ${t('news.sentBearish')}`
                                      : `— ${t('news.sentNeutral')}`}
                                </span>
                              ) : (
                                <span className="chip chip--quiet">{t('news.pendingAnalysisBadge')}</span>
                              )}
                            </div>
                            {item.related_symbols.length > 0 && (
                              <div className="flex flex-wrap items-center gap-1">
                                {item.related_symbols.slice(0, 3).map((sym) => (
                                  <button
                                    key={sym}
                                    type="button"
                                    data-testid={`news-item-symbol-${sym}`}
                                    className="rounded border border-[var(--line-strong)] bg-[var(--surface-sunk)] px-1.5 py-0.5 font-mono text-[length:var(--text-xs)] text-[var(--accent-text)] hover:border-[var(--accent)]"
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
                        </div>
                      );
                    })}
                  </div>
                ))
              )}
            </div>

            {items.length < totalItems && (
              <div className="flex justify-center border-t border-[var(--line)] bg-[var(--surface-sunk)] p-2">
                <button
                  type="button"
                  data-testid="news-load-more-btn"
                  className="btn btn--ghost h-7 px-4 text-[length:var(--text-xs)]"
                  onClick={() => void loadFeed({ append: true, offset: items.length })}
                  disabled={loadingMore}
                >
                  {t('news.loadMoreBtn', { remaining: totalItems - items.length })}
                </button>
              </div>
            )}
          </div>

          {/* Right Pane: Reader + AI Analysis */}
          <div
            className="moss-card selectable flex min-h-0 flex-col gap-4 overflow-y-auto p-5 lg:col-span-7"
            data-testid="news-detail-pane"
          >
            {selectedArticle ? (() => {
              const display = formatNewsDisplayParts(
                selectedArticle.title,
                selectedArticle.summary,
              );
              return (
              <>
                <div className="flex flex-col gap-2 border-b border-[var(--line)] pb-3.5">
                  <div className="flex flex-wrap items-center gap-1.5 text-[length:var(--text-xs)]">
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

                  {display.detailTitle && (
                    <h2
                      className="text-[1.06rem] font-semibold leading-snug text-[var(--ink)]"
                      data-testid="news-detail-title"
                    >
                      {display.detailTitle}
                    </h2>
                  )}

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
                              className="moss-pill inline-flex items-center gap-1 font-mono text-[length:var(--text-xs)]"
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
                        className="btn btn--ghost h-7 px-3 text-[length:var(--text-xs)]"
                      >
                        <span>{t('news.openOriginalBtn')}</span>
                        <ExternalLink size={11} />
                      </a>
                    ) : (
                      <span className="inline-flex items-center gap-1 text-[length:var(--text-xs)] text-[var(--err-ink)]">
                        <ShieldAlert size={12} />
                        <span>{t('news.unsafeUrlNotice')}</span>
                      </span>
                    )}
                  </div>
                </div>

                {display.detailBody && (
                  <div
                    className={
                      display.detailTitle
                        ? 'text-[0.82rem] leading-relaxed text-[var(--ink-soft)]'
                        : 'text-[0.92rem] leading-relaxed text-[var(--ink)]'
                    }
                    data-testid="news-detail-summary"
                  >
                    {display.detailBody}
                  </div>
                )}

                <NewsAiAnalysisPanel
                  newsId={selectedArticle.news_id}
                  selectedAnalysis={selectedAnalysis}
                  hasCloudLlmReady={hasCloudLlmReady}
                  analyzing={analyzing}
                  analysisLoading={analysisLoading}
                  showAnalyzeBar={showAnalyzeBar}
                  analysisError={analysisError}
                  onRunAnalysis={(id, force) => void handleRunAnalysis(id, force)}
                  onOpenLlmSettings={() => openSettings('llm')}
                  onSelectMarketSymbol={onSelectMarketSymbol}
                />
              </>
              );
            })() : (
              <div className="flex h-full flex-col items-center justify-center gap-2 text-center">
                <Newspaper size={26} className="text-[var(--ink-faint)]" />
                <h3 className="text-[0.88rem] font-semibold text-[var(--ink)]">
                  {t('news.detailEmptyTitle')}
                </h3>
                <p className="max-w-[24rem] text-[length:var(--text-xs)] text-[var(--ink-soft)]">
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
    </section>
  );
};
