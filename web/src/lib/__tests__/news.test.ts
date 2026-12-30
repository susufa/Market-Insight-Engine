// Consolidated domain test suite: news.test.ts
// Sources: newsAnalysisAndMarkers.test.ts, newsPage.test.ts, newsUxPolish0755.test.ts

import { describe, expect, it } from 'vitest';
import { DICTIONARIES, loadLocaleDictionary, translate } from '../../i18n/I18nContext';
import { SUPPORTED_LOCALES } from '../../i18n/types';
import { formatSignedReactionPct, formatVolumeRatioLabel, mapMajorEventsToVisibleBars, resolveBarTradeDate, resolveNewsSentimentDeltaClass, resolvePriceChangeColorVar, buildNewsItemsQueryParams, computeOnboardingRequired, formatNewsDisplayParts, isSafeHttpUrl, NEWS_ONBOARDING_DISMISSED_KEY, readNewsOnboardingDismissed, writeNewsOnboardingDismissed, hasConfiguredCloudLlm, isPresetApiConfigured } from '../newsUtils';
import type { MajorNewsEventDay, LLMGatewayConfigSummary, NewsConfigResponse } from '../../types';
import { buildApiClientError, parseApiError } from '../errorMessages';

// --- Merged from newsAnalysisAndMarkers.test.ts ---
describe('News AI analysis formatting, chart markers & i18n parity (0.7.4)', () => {
  it('loads trilingual news keys cleanly on demand', async () => {
    await Promise.all(SUPPORTED_LOCALES.map((loc) => loadLocaleDictionary(loc)));
    expect(DICTIONARIES['zh-TW']).toBeTruthy();
    expect(DICTIONARIES['en-US']).toBeTruthy();
  });
  it('maps major P0/P1 events cleanly onto visible chart bars across exchange dates', () => {
    const bars = [
      { ts: '2026-03-09T07:00:00Z' },
      { ts: '2026-03-10T07:00:00Z' },
      { ts: '2026-03-11T07:00:00Z' },
    ];
    const events: MajorNewsEventDay[] = [
      {
        trade_date: '2026-03-10',
        highest_importance: 'P0',
        dominant_sentiment: 'bullish',
        event_count: 1,
        events: [
          {
            news_id: 'news_1',
            title: 'Dividend hike announcement',
            source_name: 'SSE',
            published_at: '2026-03-10T02:30:00Z',
            trade_date: '2026-03-10',
            importance_level: 'P0',
            credibility_score: 95,
            sentiment: 'bullish',
            reaction_regime: 'capital_resonance',
          },
        ],
      },
      {
        trade_date: '2026-03-20',
        highest_importance: 'P1',
        dominant_sentiment: 'neutral',
        event_count: 1,
        events: [],
      },
    ];

    const mapped = mapMajorEventsToVisibleBars(bars, events, false, 'Asia/Shanghai');
    expect(mapped.size).toBe(1);
    expect(mapped.get(1)?.trade_date).toBe('2026-03-10');
    expect(mapped.get(1)?.highest_importance).toBe('P0');

    // Intraday timestamp resolution converts UTC to target exchange calendar day
    expect(resolveBarTradeDate('2026-03-10T01:30:00Z', true, 'America/New_York')).toBe('2026-03-09');
    expect(resolveBarTradeDate('2026-03-10T01:30:00Z', true, 'Asia/Shanghai')).toBe('2026-03-10');
  });

  it('aligns sentiment delta classes & reaction metrics with CN/INTL schemes', () => {
    expect(resolveNewsSentimentDeltaClass('bullish')).toBe('delta--up');
    expect(resolveNewsSentimentDeltaClass('bearish')).toBe('delta--down');
    expect(resolveNewsSentimentDeltaClass('neutral')).toBe('delta--flat');

    expect(resolvePriceChangeColorVar(3.25)).toBe('var(--up)');
    expect(resolvePriceChangeColorVar(-1.8)).toBe('var(--down)');
    expect(resolvePriceChangeColorVar(0)).toBe('var(--ink-soft)');

    expect(formatSignedReactionPct(5.0)).toBe('+5.00%');
    expect(formatSignedReactionPct(-2.345)).toBe('-2.35%');
    expect(formatSignedReactionPct(null)).toBe('—');
    expect(formatVolumeRatioLabel(2.08)).toBe('2.08x');
    expect(formatVolumeRatioLabel(undefined)).toBe('—');
  });

  it('verifies all 0.7.4 news analysis, brief, and chart.events* keys across zh-CN/zh-TW/en-US', async () => {
    const keys074 = [
      'news.briefBtn',
      'news.analyzeBtn',
      'news.reanalyzeBtn',
      'news.cachedZeroTokenBadge',
      'news.regimePricedIn',
      'news.regimeResonance',
      'news.regimeDivergence',
      'news.regimePending',
      'chart.eventsToggle',
      'chart.eventsJumpBtn',
    ] as const;

    for (const loc of SUPPORTED_LOCALES) {
      const dict = DICTIONARIES[loc] ?? (await loadLocaleDictionary(loc));
      for (const k of keys074) {
        expect(dict[k].trim().length, `${loc}.${k} empty`).toBeGreaterThan(0);
      }
    }
  });
});

// --- Merged from newsPage.test.ts ---
describe('NewsPage helpers, URL guard, and trilingual i18n parity (0.7.3)', () => {
  it('validates external article URLs strictly against http/https protocols', () => {
    expect(isSafeHttpUrl('https://www.reuters.com/markets/nvda')).toBe(true);
    expect(isSafeHttpUrl('http://example.org/news?id=1')).toBe(true);
    expect(isSafeHttpUrl('javascript:alert(1)')).toBe(false);
    expect(isSafeHttpUrl('data:text/html,<script>alert(1)</script>')).toBe(false);
    expect(isSafeHttpUrl('vbscript:msgbox(1)')).toBe(false);
    expect(isSafeHttpUrl('/relative/path')).toBe(false);
    expect(isSafeHttpUrl('')).toBe(false);
    expect(isSafeHttpUrl(null)).toBe(false);
  });

  it('computes dual-API onboarding state accurately', () => {
    const baseProviders = [
      {
        provider_id: 'cn_finance_wire',
        display_name: 'CN Wire',
        enabled: true,
        requires_api_key: false,
        has_api_key: false,
        key_source: 'none',
        supported_categories: ['finance'],
        source_tiers: ['tier1_wire'],
        description: '',
        enabled_subfeeds: [],
      },
    ];
    const llmUnready: LLMGatewayConfigSummary = {
      provider_type: 'cloud',
      local_mode_supported: false,
      local_mode_notice: 'cloud only',
      provider_preset: 'deepseek',
      base_url: 'https://api.deepseek.com/v1',
      model_name: 'deepseek-chat',
      timeout_seconds: 45,
      max_concurrency: 2,
      min_interval_seconds: 0.2,
      enabled: false,
      has_api_key: false,
      key_source: 'none',
    };
    const newsMissingLlm: NewsConfigResponse = {
      providers: baseProviders as NewsConfigResponse['providers'],
      retention_days: 90,
      llm_gateway: llmUnready,
      has_authoritative_news_ready: true,
      has_keyed_news_ready: false,
      has_cloud_llm_ready: false,
      onboarding_required: true,
    };

    expect(computeOnboardingRequired(newsMissingLlm, llmUnready)).toBe(true);

    const llmReady: LLMGatewayConfigSummary = {
      ...llmUnready,
      enabled: true,
      has_api_key: true,
      masked_key: 'sk-****1234',
      key_source: 'local_store',
    };
    expect(computeOnboardingRequired(newsMissingLlm, llmReady)).toBe(false);

    const allNewsDisabled: NewsConfigResponse = {
      ...newsMissingLlm,
      has_authoritative_news_ready: false,
      providers: [{ ...baseProviders[0], enabled: false }] as NewsConfigResponse['providers'],
    };
    expect(computeOnboardingRequired(allNewsDisabled, llmReady)).toBe(true);
  });

  it('builds topic, search, and watchlist query parameters cleanly', () => {
    const emptyWatch = buildNewsItemsQueryParams({
      tab: 'watchlist',
      watchlistSymbols: [],
    });
    expect(emptyWatch.emptyWatchlist).toBe(true);

    const popWatch = buildNewsItemsQueryParams({
      tab: 'watchlist',
      watchlistSymbols: ['nvda.us', ' 600519.SH ', 'NVDA.US'],
      searchQuery: 'blackwell',
    });
    expect(popWatch.emptyWatchlist).toBe(false);
    expect(popWatch.params.symbols).toEqual(['NVDA.US', '600519.SH']);
    expect(popWatch.params.q).toBe('blackwell');

    const aiTab = buildNewsItemsQueryParams({
      tab: 'ai',
      symbolFilter: 'ant.us',
    });
    expect(aiTab.params.category).toBe('ai');
    expect(aiTab.params.symbol).toBe('ANT.US');
  });

  it('keeps all news.* i18n keys present across zh-CN, zh-TW, and en-US', async () => {
    await Promise.all(SUPPORTED_LOCALES.map((loc) => loadLocaleDictionary(loc)));
    const newsKeys = Object.keys(DICTIONARIES['zh-CN']).filter((k) => k.startsWith('news.'));
    expect(newsKeys.length).toBeGreaterThanOrEqual(50);
    for (const loc of SUPPORTED_LOCALES) {
      const dict = DICTIONARIES[loc]!;
      for (const k of newsKeys) {
        const val = dict[k as keyof typeof dict];
        expect(typeof val).toBe('string');
        expect(val.trim().length, `${loc}.${k} missing`).toBeGreaterThan(0);
      }
    }
  });

  it('deduplicates redundant wire titles and extracts concise bracket headlines', () => {
    const wireTitle =
      '【康华生物：拟斥5000万-1亿元回购股份用于股权激励】康华生物公告称，公司拟以集中竞价方式回购部分A股非限售股票';
    const wireSummary =
      '【康华生物：拟斥5000万-1亿元回购股份用于股权激励】康华生物公告称，公司拟以集中竞价方式回购部分A股非限售股票，用于股权激励或员工持股计划。';
    const parts = formatNewsDisplayParts(wireTitle, wireSummary);
    expect(parts.listTitle).toBe('康华生物：拟斥5000万-1亿元回购股份用于股权激励');
    expect(parts.detailTitle).toBeNull();
    expect(parts.detailBody).toBe(wireSummary);

    const exact = formatNewsDisplayParts(wireSummary, wireSummary);
    expect(exact.detailTitle).toBeNull();
    expect(exact.detailBody).toBe(wireSummary);

    const distinct = formatNewsDisplayParts(
      'An update on safety cases',
      'OpenAI uses safety cases to evaluate deployments.',
    );
    expect(distinct.listTitle).toBe('An update on safety cases');
    expect(distinct.detailTitle).toBe('An update on safety cases');
    expect(distinct.detailBody).toBe('OpenAI uses safety cases to evaluate deployments.');

    const titleOnly = formatNewsDisplayParts('HKMA welcomes official linkage', '');
    expect(titleOnly.detailTitle).toBe('HKMA welcomes official linkage');
    expect(titleOnly.detailBody).toBe('');
  });

  it('persists onboarding dismissal safely in localStorage', () => {
    const store = new Map<string, string>();
    const prevWin = (globalThis as { window?: unknown }).window;
    (globalThis as { window?: unknown }).window = {
      localStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => void store.set(k, v),
        removeItem: (k: string) => void store.delete(k),
      },
    };
    try {
      expect(readNewsOnboardingDismissed()).toBe(false);
      writeNewsOnboardingDismissed(true);
      expect(store.get(NEWS_ONBOARDING_DISMISSED_KEY)).toBe('true');
      expect(readNewsOnboardingDismissed()).toBe(true);
      writeNewsOnboardingDismissed(false);
      expect(readNewsOnboardingDismissed()).toBe(false);
    } finally {
      if (prevWin === undefined) {
        delete (globalThis as { window?: unknown }).window;
      } else {
        (globalThis as { window?: unknown }).window = prevWin;
      }
    }
  });
});

// --- Merged from newsUxPolish0755.test.ts ---
describe('0.7.5.5 news AI error triage, configured preset badges & failover utils', () => {
  it('maps llm_network_proxy_required & llm_invalid_api cleanly across all 3 locales', () => {
    const proxyErr = buildApiClientError(
      503,
      JSON.stringify({
        code: 'llm_network_proxy_required',
        error_code: 'llm_network_proxy_required',
        detail: 'ConnectTimeout',
      }),
    );
    expect(proxyErr.code).toBe('LLM_NETWORK_PROXY_REQUIRED');

    const proxyCn = parseApiError(proxyErr, 'zh-CN');
    const proxyTw = parseApiError(proxyErr, 'zh-TW');
    const proxyEn = parseApiError(proxyErr, 'en-US');
    expect(proxyCn.title).toContain('需要开启代理');
    expect(proxyTw.title).toContain('需要開啟代理');
    expect(proxyEn.title).toContain('Proxy Required');
    expect(proxyCn.actionKind).toBe('open_provider_settings');

    const apiErr = buildApiClientError(
      422,
      JSON.stringify({
        code: 'llm_invalid_api',
        error_code: 'llm_invalid_api',
        detail: 'Missing API key',
      }),
    );
    expect(apiErr.code).toBe('LLM_INVALID_API');
    const apiCn = parseApiError(apiErr, 'zh-CN');
    const apiTw = parseApiError(apiErr, 'zh-TW');
    const apiEn = parseApiError(apiErr, 'en-US');
    expect(apiCn.title).toContain('请配置正确 API');
    expect(apiTw.title).toContain('請配置正確 API');
    expect(apiEn.title).toContain('Configure Valid API');
    expect(apiCn.actionKind).toBe('open_provider_settings');
  });

  it('tracks saved preset badges and cloud LLM readiness for primary & fallback slots', () => {
    const cfg: LLMGatewayConfigSummary = {
      provider_type: 'cloud',
      local_mode_supported: false,
      local_mode_notice: '',
      provider_preset: 'gemini_compat',
      base_url: 'https://generativelanguage.googleapis.com/v1beta/openai',
      model_name: 'gemini-2.5-flash',
      timeout_seconds: 45,
      max_concurrency: 2,
      min_interval_seconds: 0.2,
      enabled: true,
      has_api_key: true,
      masked_key: 'AIza****8811',
      key_source: 'local_store',
      fallback_enabled: true,
      fallback_provider_preset: 'deepseek',
      fallback_base_url: 'https://api.deepseek.com/v1',
      fallback_model_name: 'deepseek-chat',
      fallback_has_api_key: true,
      fallback_masked_key: 'sk-****9922',
      fallback_key_source: 'local_store',
      primary_failover_timeout_seconds: 15,
    };

    expect(isPresetApiConfigured(cfg, 'gemini_compat', 'primary')).toBe(true);
    expect(isPresetApiConfigured(cfg, 'deepseek', 'primary')).toBe(false);
    expect(isPresetApiConfigured(cfg, 'deepseek', 'fallback')).toBe(true);
    expect(isPresetApiConfigured(cfg, 'openai', 'fallback')).toBe(false);
    expect(hasConfiguredCloudLlm(cfg)).toBe(true);

    const cleared: LLMGatewayConfigSummary = {
      ...cfg,
      enabled: false,
      has_api_key: false,
      fallback_enabled: false,
      fallback_has_api_key: false,
    };
    expect(isPresetApiConfigured(cleared, 'gemini_compat', 'primary')).toBe(false);
    expect(isPresetApiConfigured(cleared, 'deepseek', 'fallback')).toBe(false);
    expect(hasConfiguredCloudLlm(cleared)).toBe(false);
  });

  it('includes trilingual 0.7.5.5 UX polish strings', () => {
    for (const loc of SUPPORTED_LOCALES) {
      expect(translate(loc, 'news.cfgPresetConfiguredBadge').trim().length).toBeGreaterThan(0);
      expect(translate(loc, 'news.cfgLlmClearAllBtn').trim().length).toBeGreaterThan(0);
      expect(translate(loc, 'news.cfgFallbackTriggerLabel').trim().length).toBeGreaterThan(0);
      expect(translate(loc, 'news.failoverUsedBadge', { provider: 'deepseek' })).toContain('deepseek');
    }
  });
});
