import { describe, expect, it } from 'vitest';
import { translate } from '../../i18n/I18nContext';
import { SUPPORTED_LOCALES } from '../../i18n/types';
import { buildApiClientError, parseApiError } from '../errorMessages';
import { hasConfiguredCloudLlm, isPresetApiConfigured } from '../newsUtils';
import type { LLMGatewayConfigSummary } from '../../types';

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
