import { describe, expect, it } from 'vitest';
import {
  buildNewsItemsQueryParams,
  computeOnboardingRequired,
  isSafeHttpUrl,
} from '../newsUtils';
import { DICTIONARIES } from '../../i18n/I18nContext';
import { SUPPORTED_LOCALES } from '../../i18n/types';
import type { LLMGatewayConfigSummary, NewsConfigResponse } from '../../types';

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

  it('keeps all news.* i18n keys present across zh-CN, zh-TW, and en-US', () => {
    const newsKeys = Object.keys(DICTIONARIES['zh-CN']).filter((k) => k.startsWith('news.'));
    expect(newsKeys.length).toBeGreaterThanOrEqual(50);
    for (const loc of SUPPORTED_LOCALES) {
      const dict = DICTIONARIES[loc];
      for (const k of newsKeys) {
        const val = dict[k as keyof typeof dict];
        expect(typeof val).toBe('string');
        expect(val.trim().length, `${loc}.${k} missing`).toBeGreaterThan(0);
      }
    }
  });
});
