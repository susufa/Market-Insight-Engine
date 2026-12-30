import type {
  ColorScheme,
  LLMGatewayConfigSummary,
  MajorNewsEventDay,
  NewsCategory,
  NewsConfigResponse,
  NewsSentimentPolarity,
  NewsTopicTab,
} from '../types';
import { fmtDate, fmtIntradayTimestamp } from './format';

/**
 * Strictly validate an external article link: only `http:` or `https:` URLs pass.
 * Rejects `javascript:`, `data:`, `vbscript:`, file paths, and malformed strings.
 */
export function isSafeHttpUrl(rawUrl: string | null | undefined): boolean {
  const cleaned = String(rawUrl ?? '').trim();
  if (!cleaned) return false;
  try {
    const parsed = new URL(cleaned);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

/**
 * Determine whether the 2-step onboarding wizard is required on entering NewsPage.
 * Requires both an authoritative news readiness signal and a configured cloud LLM key.
 */
export function hasConfiguredCloudLlm(
  llmConfig: LLMGatewayConfigSummary | null | undefined,
): boolean {
  if (!llmConfig) return false;
  const primaryReady = Boolean(llmConfig.enabled && llmConfig.has_api_key);
  const fallbackReady = Boolean(llmConfig.fallback_enabled && llmConfig.fallback_has_api_key);
  return primaryReady || fallbackReady;
}

export function isPresetApiConfigured(
  savedConfig: LLMGatewayConfigSummary | null | undefined,
  presetId: string,
  slot: 'primary' | 'fallback' = 'primary',
): boolean {
  if (!savedConfig) return false;
  if (slot === 'fallback') {
    return Boolean(savedConfig.fallback_has_api_key && savedConfig.fallback_provider_preset === presetId);
  }
  return Boolean(savedConfig.has_api_key && savedConfig.provider_preset === presetId);
}

export function computeOnboardingRequired(
  newsConfig: NewsConfigResponse | null | undefined,
  llmConfig: LLMGatewayConfigSummary | null | undefined,
): boolean {
  if (!newsConfig) return true;
  if (typeof newsConfig.onboarding_required === 'boolean' && !llmConfig) {
    return newsConfig.onboarding_required;
  }
  const newsReady =
    newsConfig.has_authoritative_news_ready ??
    newsConfig.providers.some((p) => p.enabled && (!p.requires_api_key || p.has_api_key));
  const llmReady = llmConfig
    ? hasConfiguredCloudLlm(llmConfig)
    : Boolean(newsConfig.has_cloud_llm_ready);
  return !(newsReady && llmReady);
}

export interface BuiltNewsQuery {
  emptyWatchlist: boolean;
  params: {
    category?: NewsCategory;
    symbol?: string;
    symbols?: string[];
    q?: string;
    limit: number;
    offset: number;
  };
}

/**
 * Build deterministic server query parameters for `GET /api/v1/news/items` across
 * the 5 topic tabs (`all`, `finance`, `ai`, `geopolitics`, `watchlist`).
 */
export function buildNewsItemsQueryParams(opts: {
  tab: NewsTopicTab;
  symbolFilter?: string;
  searchQuery?: string;
  watchlistSymbols?: string[];
  limit?: number;
  offset?: number;
}): BuiltNewsQuery {
  const cleanSymbol = (opts.symbolFilter ?? '').trim().toUpperCase();
  const cleanQ = (opts.searchQuery ?? '').trim();
  const limit = opts.limit ?? 30;
  const offset = opts.offset ?? 0;

  if (opts.tab === 'watchlist') {
    const cleanedWatchlist = Array.from(
      new Set((opts.watchlistSymbols ?? []).map((s) => s.trim().toUpperCase()).filter(Boolean)),
    );
    if (cleanedWatchlist.length === 0) {
      return {
        emptyWatchlist: true,
        params: { limit, offset },
      };
    }
    return {
      emptyWatchlist: false,
      params: {
        symbols: cleanedWatchlist,
        ...(cleanSymbol ? { symbol: cleanSymbol } : {}),
        ...(cleanQ ? { q: cleanQ } : {}),
        limit,
        offset,
      },
    };
  }

  return {
    emptyWatchlist: false,
    params: {
      ...(opts.tab !== 'all' ? { category: opts.tab } : {}),
      ...(cleanSymbol ? { symbol: cleanSymbol } : {}),
      ...(cleanQ ? { q: cleanQ } : {}),
      limit,
      offset,
    },
  };
}

export function formatNewsLocalTime(iso: string | null | undefined, locale: string): string {
  const raw = String(iso ?? '').trim();
  if (!raw) return '—';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  try {
    return new Intl.DateTimeFormat(locale, {
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(d);
  } catch {
    return raw.slice(0, 16).replace('T', ' ');
  }
}

export function formatNewsUtcTime(iso: string | null | undefined): string {
  const raw = String(iso ?? '').trim();
  if (!raw) return '—';
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  const yyyy = d.getUTCFullYear();
  const mm = String(d.getUTCMonth() + 1).padStart(2, '0');
  const dd = String(d.getUTCDate()).padStart(2, '0');
  const hh = String(d.getUTCHours()).padStart(2, '0');
  const mi = String(d.getUTCMinutes()).padStart(2, '0');
  return `${yyyy}-${mm}-${dd} ${hh}:${mi} UTC`;
}

/**
 * Resolve a bar timestamp string to its exchange trade date `YYYY-MM-DD`.
 */
export function resolveBarTradeDate(
  ts: string | null | undefined,
  isIntraday: boolean,
  exchangeTz: string = 'Asia/Shanghai',
): string {
  if (!ts) return '';
  return isIntraday
    ? fmtIntradayTimestamp(ts, exchangeTz, false).slice(0, 10)
    : fmtDate(ts);
}

/**
 * Map major news event days (`YYYY-MM-DD`) onto visible chart bar indices.
 * Exact date match takes precedence; multiple events on the same visible day stay aggregated.
 */
export function mapMajorEventsToVisibleBars(
  visibleBars: Array<{ ts: string }>,
  eventDays: MajorNewsEventDay[],
  isIntraday: boolean,
  exchangeTz: string = 'Asia/Shanghai',
): Map<number, MajorNewsEventDay> {
  const out = new Map<number, MajorNewsEventDay>();
  if (visibleBars.length === 0 || eventDays.length === 0) return out;
  const byDate = new Map<string, MajorNewsEventDay>();
  for (const d of eventDays) {
    if (d.trade_date) byDate.set(d.trade_date, d);
  }
  visibleBars.forEach((bar, idx) => {
    const td = resolveBarTradeDate(bar.ts, isIntraday, exchangeTz);
    const hit = td ? byDate.get(td) : undefined;
    if (hit) out.set(idx, hit);
  });
  return out;
}

/**
 * Resolve CSS `.delta--*` class & color polarity aligned to user CN/INTL color scheme.
 * Note CSS `--up` is RED in `data-scheme="CN"` and GREEN in `data-scheme="INTL"`.
 */
export function resolveNewsSentimentDeltaClass(
  sentiment: NewsSentimentPolarity | string | null | undefined,
): 'delta--up' | 'delta--down' | 'delta--flat' {
  if (sentiment === 'bullish') return 'delta--up';
  if (sentiment === 'bearish') return 'delta--down';
  return 'delta--flat';
}

export function resolvePriceChangeColorVar(
  pct: number | null | undefined,
  _colorScheme?: ColorScheme,
): string {
  if (typeof pct !== 'number' || !Number.isFinite(pct) || pct === 0) {
    return 'var(--ink-soft)';
  }
  return pct > 0 ? 'var(--up)' : 'var(--down)';
}

export function formatSignedReactionPct(pct: number | null | undefined): string {
  if (typeof pct !== 'number' || !Number.isFinite(pct)) return '—';
  const sign = pct > 0 ? '+' : '';
  return `${sign}${pct.toFixed(2)}%`;
}

export function formatVolumeRatioLabel(ratio: number | null | undefined): string {
  if (typeof ratio !== 'number' || !Number.isFinite(ratio)) return '—';
  return `${ratio.toFixed(2)}x`;
}

export type NewsDateGroupKey = 'today' | 'yesterday' | 'earlier';

export interface NewsDateBucket<T extends { published_at: string }> {
  group: NewsDateGroupKey;
  items: T[];
}

export function resolveNewsDateGroup(
  isoTs: string,
  nowMs: number = Date.now(),
): NewsDateGroupKey {
  const parsed = Date.parse(isoTs);
  if (!Number.isFinite(parsed)) return 'earlier';
  const nowDate = new Date(nowMs);
  const startToday = new Date(
    nowDate.getFullYear(),
    nowDate.getMonth(),
    nowDate.getDate(),
  ).getTime();
  const startYesterday = startToday - 86_400_000;
  if (parsed >= startToday) return 'today';
  if (parsed >= startYesterday) return 'yesterday';
  return 'earlier';
}

export function groupNewsByDate<T extends { published_at: string }>(
  items: readonly T[],
  nowMs: number = Date.now(),
): NewsDateBucket<T>[] {
  const buckets: Record<NewsDateGroupKey, T[]> = {
    today: [],
    yesterday: [],
    earlier: [],
  };
  for (const item of items) {
    buckets[resolveNewsDateGroup(item.published_at, nowMs)].push(item);
  }
  const ordered: NewsDateBucket<T>[] = [];
  for (const key of ['today', 'yesterday', 'earlier'] as const) {
    if (buckets[key].length > 0) {
      ordered.push({ group: key, items: buckets[key] });
    }
  }
  return ordered;
}

export function formatNewsRelativeTime(
  isoTs: string,
  locale: string,
  nowMs: number = Date.now(),
): string {
  const parsed = Date.parse(isoTs);
  if (!Number.isFinite(parsed)) return fmtDate(isoTs);
  const diffMin = Math.floor((nowMs - parsed) / 60_000);
  if (diffMin >= 0 && diffMin < 2) {
    return locale === 'en-US' ? 'Just now' : locale === 'zh-TW' ? '剛剛' : '刚刚';
  }
  if (diffMin >= 2 && diffMin < 60) {
    return locale === 'en-US'
      ? `${diffMin}m ago`
      : locale === 'zh-TW'
        ? `${diffMin} 分鐘前`
        : `${diffMin} 分钟前`;
  }
  const diffHours = Math.floor(diffMin / 60);
  if (diffHours >= 1 && diffHours < 24 && resolveNewsDateGroup(isoTs, nowMs) === 'today') {
    return locale === 'en-US'
      ? `${diffHours}h ago`
      : locale === 'zh-TW'
        ? `${diffHours} 小時前`
        : `${diffHours} 小时前`;
  }
  return fmtIntradayTimestamp(isoTs, 'Asia/Shanghai', true);
}

export const NEWS_READ_IDS_KEY = 'mie.news.readIds';
export const NEWS_ONBOARDING_DISMISSED_KEY = 'mie.news.onboardingDismissed';
const MAX_READ_IDS = 300;
const BRACKET_HEADLINE_RE = /^【([^】]{2,80})】\s*/;

export interface NewsDisplayParts {
  /** Concise title for left wire list rows. */
  listTitle: string;
  /** Title shown in the right detail pane, or `null` when redundant with `detailBody`. */
  detailTitle: string | null;
  /** Full body text shown in the right detail pane (empty when article only has a title). */
  detailBody: string;
}

/**
 * Deduplicate wire-style news entries where `title` is identical to or a truncated
 * prefix of `summary`, and extract concise `【headline】` titles for list rows.
 */
export function formatNewsDisplayParts(
  title: string | null | undefined,
  summary: string | null | undefined,
): NewsDisplayParts {
  const cleanTitle = String(title ?? '').trim();
  const cleanSummary = String(summary ?? '').trim();
  const bracketMatch = BRACKET_HEADLINE_RE.exec(cleanTitle);
  const listTitle = bracketMatch ? bracketMatch[1].trim() : cleanTitle;

  if (!cleanSummary) {
    return { listTitle, detailTitle: cleanTitle || null, detailBody: '' };
  }

  const strippedTitle = cleanTitle.replace(/[….]+$/, '').trim();
  const isRedundant =
    cleanTitle === cleanSummary ||
    (cleanTitle.length >= 16 && cleanSummary.startsWith(cleanTitle)) ||
    (strippedTitle.length >= 16 && cleanSummary.startsWith(strippedTitle));

  if (isRedundant) {
    return { listTitle, detailTitle: null, detailBody: cleanSummary };
  }
  return { listTitle, detailTitle: cleanTitle || null, detailBody: cleanSummary };
}

export function readNewsOnboardingDismissed(): boolean {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return false;
    return window.localStorage.getItem(NEWS_ONBOARDING_DISMISSED_KEY) === 'true';
  } catch {
    return false;
  }
}

export function writeNewsOnboardingDismissed(dismissed: boolean): void {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    if (dismissed) {
      window.localStorage.setItem(NEWS_ONBOARDING_DISMISSED_KEY, 'true');
    } else {
      window.localStorage.removeItem(NEWS_ONBOARDING_DISMISSED_KEY);
    }
  } catch {
    /* ignore restricted storage */
  }
}

export function readStoredNewsReadIds(): string[] {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return [];
    const raw = window.localStorage.getItem(NEWS_READ_IDS_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? parsed.filter((v) => typeof v === 'string') : [];
  } catch {
    return [];
  }
}

export function markNewsIdAsRead(prev: readonly string[], newsId: string): string[] {
  if (!newsId) return [...prev];
  const filtered = prev.filter((id) => id !== newsId);
  const next = [...filtered, newsId];
  const bounded = next.length > MAX_READ_IDS ? next.slice(next.length - MAX_READ_IDS) : next;
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      window.localStorage.setItem(NEWS_READ_IDS_KEY, JSON.stringify(bounded));
    }
  } catch {
    /* ignore restricted storage */
  }
  return bounded;
}
