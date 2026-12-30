import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  KeyRound,
  Newspaper,
  PlugZap,
  RefreshCw,
  RotateCcw,
  Save,
  ShieldCheck,
  Trash2,
  TriangleAlert,
  XCircle,
} from 'lucide-react';
import {
  clearLlmConfig,
  testLlmConnection,
  testNewsSource,
  updateLlmConfig,
  updateNewsConfig,
} from '../api';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { hasConfiguredCloudLlm, isPresetApiConfigured } from '../lib/newsUtils';
import type { TranslationKey } from '../i18n/types';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { LlmFallbackExtension } from './LlmFallbackExtension';
import type {
  LLMGatewayConfigSummary,
  LLMPresetInfo,
  LLMProviderPreset,
  LLMTestConnectionResult,
  NewsConfigResponse,
  NewsProviderInfo,
  NewsSourceTestResult,
} from '../types';

const FALLBACK_PRESETS: LLMPresetInfo[] = [
  {
    preset_id: 'deepseek',
    display_name: 'DeepSeek',
    default_base_url: 'https://api.deepseek.com/v1',
    default_model_name: 'deepseek-chat',
    recommended_models: ['deepseek-chat', 'deepseek-reasoner'],
    notes: 'DeepSeek OpenAI-compatible API',
  },
  {
    preset_id: 'dashscope',
    display_name: 'Qwen (DashScope)',
    default_base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
    default_model_name: 'qwen-plus',
    recommended_models: ['qwen-plus', 'qwen-max', 'qwen-turbo'],
    notes: 'Alibaba Bailian / DashScope',
  },
  {
    preset_id: 'gemini_compat',
    display_name: 'Gemini (Compat)',
    default_base_url: 'https://generativelanguage.googleapis.com/v1beta/openai',
    default_model_name: 'gemini-2.5-flash',
    recommended_models: ['gemini-2.5-flash', 'gemini-2.5-pro'],
    notes: 'Google Gemini OpenAI-compat',
  },
  {
    preset_id: 'openai',
    display_name: 'OpenAI',
    default_base_url: 'https://api.openai.com/v1',
    default_model_name: 'gpt-4o-mini',
    recommended_models: ['gpt-4o-mini', 'gpt-4.1-mini'],
    notes: 'OpenAI Chat Completions',
  },
  {
    preset_id: 'zhipu',
    display_name: 'Zhipu GLM',
    default_base_url: 'https://open.bigmodel.cn/api/paas/v4',
    default_model_name: 'glm-4-flash',
    recommended_models: ['glm-4-flash', 'glm-4-plus'],
    notes: 'Zhipu BigModel v4',
  },
  {
    preset_id: 'custom',
    display_name: 'Custom',
    default_base_url: 'https://api.openai.com/v1',
    default_model_name: 'gpt-4o-mini',
    recommended_models: [],
    notes: 'Any HTTPS OpenAI-compat endpoint',
  },
];

function providerGuideKey(providerId: string): TranslationKey | null {
  if (providerId === 'finnhub') return 'news.cfgGuideFinnhub';
  if (providerId === 'alphavantage') return 'news.cfgGuideAlphavantage';
  if (providerId === 'marketaux') return 'news.cfgGuideMarketaux';
  return null;
}

interface NewsLlmConfigFormProps {
  mode: 'onboarding' | 'modal' | 'page';
  activeTab?: 'news' | 'llm';
  newsConfig: NewsConfigResponse | null;
  llmConfig: LLMGatewayConfigSummary | null;
  configError?: FriendlyError | null;
  onRetryConfig?: () => void;
  onConfigUpdated: (nextNews: NewsConfigResponse, nextLlm: LLMGatewayConfigSummary) => void;
  onSaveAndSyncComplete?: (nextNews: NewsConfigResponse, nextLlm: LLMGatewayConfigSummary) => void;
  onSkipOnboarding?: () => void;
  onDirtyChange?: (dirty: boolean) => void;
}

export const NewsLlmConfigForm: React.FC<NewsLlmConfigFormProps> = ({
  mode,
  activeTab = 'news',
  newsConfig,
  llmConfig,
  configError = null,
  onRetryConfig,
  onConfigUpdated,
  onSaveAndSyncComplete,
  onSkipOnboarding,
  onDirtyChange,
}) => {
  const { locale, t } = useI18n();

  // News providers draft state (volatile only — never persisted to localStorage/sessionStorage)
  const [providerEnabled, setProviderEnabled] = useState<Record<string, boolean>>({});
  const [providerKeyInputs, setProviderKeyInputs] = useState<Record<string, string>>({});
  const [providerClearKeys, setProviderClearKeys] = useState<Record<string, boolean>>({});
  const [retentionDays, setRetentionDays] = useState<number>(90);
  const [testingNewsId, setTestingNewsId] = useState<string | null>(null);
  const [newsTestResults, setNewsTestResults] = useState<Record<string, NewsSourceTestResult>>({});

  // Cloud LLM draft state (cloud-only in 0.7.x; local options strictly omitted)
  const [llmPreset, setLlmPreset] = useState<LLMProviderPreset>('deepseek');
  const [llmBaseUrl, setLlmBaseUrl] = useState('https://api.deepseek.com/v1');
  const [llmModelName, setLlmModelName] = useState('deepseek-chat');
  const [llmEnabled, setLlmEnabled] = useState(false);
  const [llmKeyInput, setLlmKeyInput] = useState('');
  const [clearLlmKey, setClearLlmKey] = useState(false);
  const [testingLlm, setTestingLlm] = useState(false);
  const [llmTestResult, setLlmTestResult] = useState<LLMTestConnectionResult | null>(null);
  const [confirmClearAll, setConfirmClearAll] = useState(false);

  // Dual Cloud LLM Failover draft state (extends inline right below primary panel)
  const [fallbackExpanded, setFallbackExpanded] = useState(false);
  const [fallbackEnabled, setFallbackEnabled] = useState(false);
  const [fallbackPreset, setFallbackPreset] = useState<LLMProviderPreset>('deepseek');
  const [fallbackBaseUrl, setFallbackBaseUrl] = useState('https://api.deepseek.com/v1');
  const [fallbackModelName, setFallbackModelName] = useState('deepseek-chat');
  const [fallbackKeyInput, setFallbackKeyInput] = useState('');
  const [clearFallbackKey, setClearFallbackKey] = useState(false);
  const [failoverTimeoutSec, setFailoverTimeoutSec] = useState<number>(15);
  const [testingFallback, setTestingFallback] = useState(false);
  const [fallbackTestResult, setFallbackTestResult] = useState<LLMTestConnectionResult | null>(null);
  const [confirmClearFallback, setConfirmClearFallback] = useState(false);

  const [saving, setSaving] = useState(false);
  const [saveNotice, setSaveNotice] = useState<string | null>(null);
  const [error, setError] = useState<FriendlyError | null>(null);
  const [initialSnap, setInitialSnap] = useState('');
  const hydratedOnceRef = useRef(false);
  const dirtyRef = useRef(false);

  const hydrateFromServer = useCallback(
    (nc: NewsConfigResponse | null, lc: LLMGatewayConfigSummary | null) => {
      const nextEn: Record<string, boolean> = {};
      if (nc) {
        for (const p of nc.providers) nextEn[p.provider_id] = p.enabled;
        setProviderEnabled(nextEn);
        setRetentionDays(nc.retention_days || 90);
      }
      const nextRet = nc?.retention_days || 90;
      const activeLlm = lc ?? nc?.llm_gateway ?? null;
      if (activeLlm) {
        setLlmPreset(activeLlm.provider_preset);
        setLlmBaseUrl(activeLlm.base_url);
        setLlmModelName(activeLlm.model_name);
        setLlmEnabled(activeLlm.enabled);
        setFallbackEnabled(Boolean(activeLlm.fallback_enabled));
        setFallbackPreset(activeLlm.fallback_provider_preset ?? 'deepseek');
        setFallbackBaseUrl(activeLlm.fallback_base_url ?? 'https://api.deepseek.com/v1');
        setFallbackModelName(activeLlm.fallback_model_name ?? 'deepseek-chat');
        setFailoverTimeoutSec(
          Math.max(1, Number(activeLlm.primary_failover_timeout_seconds ?? 15)),
        );
        if (activeLlm.fallback_enabled || activeLlm.fallback_has_api_key) {
          setFallbackExpanded(true);
        }
      }
      setProviderKeyInputs({});
      setProviderClearKeys({});
      setLlmKeyInput('');
      setClearLlmKey(false);
      setConfirmClearAll(false);
      setFallbackKeyInput('');
      setClearFallbackKey(false);
      setConfirmClearFallback(false);
      setInitialSnap(
        JSON.stringify([
          nextEn,
          nextRet,
          activeLlm?.provider_preset ?? 'deepseek',
          activeLlm?.base_url ?? 'https://api.deepseek.com/v1',
          activeLlm?.model_name ?? 'deepseek-chat',
          activeLlm?.enabled ?? false,
          Boolean(activeLlm?.fallback_enabled),
          activeLlm?.fallback_provider_preset ?? 'deepseek',
          activeLlm?.fallback_base_url ?? 'https://api.deepseek.com/v1',
          activeLlm?.fallback_model_name ?? 'deepseek-chat',
          Math.max(1, Number(activeLlm?.primary_failover_timeout_seconds ?? 15)),
        ]),
      );
    },
    [],
  );

  useEffect(() => {
    // Late server config refreshes must never wipe unsaved user edits or secret key drafts.
    if (!hydratedOnceRef.current || !dirtyRef.current) {
      hydrateFromServer(newsConfig, llmConfig);
      if (newsConfig || llmConfig) {
        hydratedOnceRef.current = true;
      }
    }
  }, [newsConfig, llmConfig, hydrateFromServer]);

  const newsSnap = JSON.stringify([providerEnabled, retentionDays]);
  const llmSnap = JSON.stringify([
    llmPreset,
    llmBaseUrl,
    llmModelName,
    llmEnabled,
    fallbackEnabled,
    fallbackPreset,
    fallbackBaseUrl,
    fallbackModelName,
    failoverTimeoutSec,
  ]);
  const currentSnap = JSON.stringify([
    providerEnabled,
    retentionDays,
    llmPreset,
    llmBaseUrl,
    llmModelName,
    llmEnabled,
    fallbackEnabled,
    fallbackPreset,
    fallbackBaseUrl,
    fallbackModelName,
    failoverTimeoutSec,
  ]);
  const hasNewsSecretEdits =
    Object.values(providerKeyInputs).some((v) => v.trim() !== '') ||
    Object.values(providerClearKeys).some(Boolean);
  const hasLlmSecretEdits =
    llmKeyInput.trim() !== '' ||
    clearLlmKey ||
    fallbackKeyInput.trim() !== '' ||
    clearFallbackKey;
  const hasSecretEdits = hasNewsSecretEdits || hasLlmSecretEdits;
  const parsedInit = (() => {
    try {
      const arr = JSON.parse(initialSnap || '[]') as unknown[];
      if (Array.isArray(arr) && arr.length === 11) {
        return {
          news: JSON.stringify(arr.slice(0, 2)),
          llm: JSON.stringify(arr.slice(2)),
        };
      }
    } catch { /* ignore */ }
    return null;
  })();
  const newsDirty = Boolean(parsedInit && (newsSnap !== parsedInit.news || hasNewsSecretEdits));
  const llmDirty = Boolean(parsedInit && (llmSnap !== parsedInit.llm || hasLlmSecretEdits));
  const isDirty = Boolean(initialSnap && (currentSnap !== initialSnap || hasSecretEdits));
  dirtyRef.current = isDirty;

  useEffect(() => {
    onDirtyChange?.(isDirty);
    return () => onDirtyChange?.(false);
  }, [isDirty, onDirtyChange]);

  const presetNoteKeyMap: Record<string, TranslationKey> = {
    deepseek: 'news.presetNoteDeepseek',
    dashscope: 'news.presetNoteDashscope',
    gemini_compat: 'news.presetNoteGemini',
    openai: 'news.presetNoteOpenai',
    zhipu: 'news.presetNoteZhipu',
    custom: 'news.presetNoteCustom',
  };

  const rawPresets: LLMPresetInfo[] =
    llmConfig?.presets && llmConfig.presets.length > 0
      ? llmConfig.presets
      : newsConfig?.llm_gateway?.presets && newsConfig.llm_gateway.presets.length > 0
        ? newsConfig.llm_gateway.presets
        : FALLBACK_PRESETS;

  const presets: LLMPresetInfo[] = rawPresets.map((p) => {
    const key = presetNoteKeyMap[p.preset_id];
    return key ? { ...p, notes: t(key) } : p;
  });

  const providers: NewsProviderInfo[] = newsConfig?.providers ?? [];
  const keylessProviders = providers.filter((p) => !p.requires_api_key);
  const keyedProviders = providers.filter((p) => p.requires_api_key);
  const activeLlm = llmConfig ?? newsConfig?.llm_gateway ?? null;

  const handleSelectPreset = (preset: LLMPresetInfo) => {
    setLlmPreset(preset.preset_id);
    setLlmBaseUrl(preset.default_base_url);
    setLlmModelName(preset.default_model_name);
    setLlmTestResult(null);
  };

  const handleSelectFallbackPreset = (preset: LLMPresetInfo) => {
    setFallbackPreset(preset.preset_id);
    setFallbackBaseUrl(preset.default_base_url);
    setFallbackModelName(preset.default_model_name);
    setFallbackTestResult(null);
  };

  const handleTestNewsSource = async (providerId: string) => {
    setTestingNewsId(providerId);
    setError(null);
    try {
      const draftKey = (providerKeyInputs[providerId] ?? '').trim();
      const res = await testNewsSource({
        provider_id: providerId,
        ...(draftKey ? { api_key: draftKey } : {}),
      });
      setNewsTestResults((prev) => ({ ...prev, [providerId]: res }));
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setTestingNewsId(null);
    }
  };

  const handleTestLlm = async (slot: 'primary' | 'fallback' = 'primary') => {
    if (slot === 'fallback') setTestingFallback(true);
    else setTestingLlm(true);
    setError(null);
    try {
      if (slot === 'fallback') {
        const draftKey = fallbackKeyInput.trim();
        const res = await testLlmConnection({
          slot: 'fallback',
          provider_type: 'cloud',
          provider_preset: fallbackPreset,
          base_url: fallbackBaseUrl.trim(),
          model_name: fallbackModelName.trim(),
          ...(draftKey ? { api_key: draftKey } : {}),
        });
        setFallbackTestResult(res);
      } else {
        const draftKey = llmKeyInput.trim();
        const res = await testLlmConnection({
          slot: 'primary',
          provider_type: 'cloud',
          provider_preset: llmPreset,
          base_url: llmBaseUrl.trim(),
          model_name: llmModelName.trim(),
          ...(draftKey ? { api_key: draftKey } : {}),
        });
        setLlmTestResult(res);
      }
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      if (slot === 'fallback') setTestingFallback(false);
      else setTestingLlm(false);
    }
  };

  const handleClearLlmSlot = async (slot: 'all' | 'fallback') => {
    setSaving(true);
    setSaveNotice(null);
    setError(null);
    try {
      const clearedLlm = await clearLlmConfig(slot);
      const nextNews: NewsConfigResponse = newsConfig
        ? {
            ...newsConfig,
            llm_gateway: clearedLlm,
            has_cloud_llm_ready: hasConfiguredCloudLlm(clearedLlm),
            onboarding_required: !(
              newsConfig.has_authoritative_news_ready && hasConfiguredCloudLlm(clearedLlm)
            ),
          }
        : {
            providers: [],
            retention_days: retentionDays,
            llm_gateway: clearedLlm,
            has_authoritative_news_ready: false,
            has_keyed_news_ready: false,
            has_cloud_llm_ready: hasConfiguredCloudLlm(clearedLlm),
            onboarding_required: true,
          };
      hydrateFromServer(nextNews, clearedLlm);
      if (slot === 'all') {
        setLlmTestResult(null);
        setFallbackTestResult(null);
      } else {
        setFallbackTestResult(null);
      }
      onConfigUpdated(nextNews, clearedLlm);
      setSaveNotice(t('news.cfgLlmClearedOk'));
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setSaving(false);
    }
  };

  const persistAll = async (triggerComplete: boolean, forceEnableAllKeyless = false) => {
    setSaving(true);
    setSaveNotice(null);
    setError(null);
    try {
      const newsUpdates = providers.map((p) => {
        const draftKey = (providerKeyInputs[p.provider_id] ?? '').trim();
        const shouldClear = Boolean(providerClearKeys[p.provider_id]);
        const nextEn =
          forceEnableAllKeyless && !p.requires_api_key
            ? true
            : draftKey && !shouldClear
              ? true
              : (providerEnabled[p.provider_id] ?? p.enabled);
        return {
          provider_id: p.provider_id,
          enabled: nextEn,
          ...(draftKey && !shouldClear ? { api_key: draftKey } : {}),
          ...(shouldClear ? { clear_api_key: true } : {}),
        };
      });

      const savedNews = await updateNewsConfig({
        providers: newsUpdates,
        retention_days: Math.max(1, Math.min(3650, Math.round(retentionDays || 90))),
      });

      const draftLlmKey = llmKeyInput.trim();
      const draftFbKey = fallbackKeyInput.trim();
      const clampedTimeout = Math.max(1, Math.min(120, Number(failoverTimeoutSec || 15)));

      const savedLlm = await updateLlmConfig({
        provider_type: 'cloud',
        provider_preset: llmPreset,
        base_url: llmBaseUrl.trim(),
        model_name: llmModelName.trim(),
        enabled: clearLlmKey ? false : draftLlmKey ? true : llmEnabled,
        ...(draftLlmKey && !clearLlmKey ? { api_key: draftLlmKey } : {}),
        ...(clearLlmKey ? { clear_api_key: true } : {}),
        fallback_enabled: clearFallbackKey ? false : draftFbKey ? true : fallbackEnabled,
        fallback_provider_preset: fallbackPreset,
        fallback_base_url: fallbackBaseUrl.trim(),
        fallback_model_name: fallbackModelName.trim(),
        primary_failover_timeout_seconds: clampedTimeout,
        ...(draftFbKey && !clearFallbackKey ? { fallback_api_key: draftFbKey } : {}),
        ...(clearFallbackKey ? { clear_fallback_api_key: true } : {}),
      });

      const syncedNews: NewsConfigResponse = {
        ...savedNews,
        llm_gateway: savedLlm,
        has_cloud_llm_ready: hasConfiguredCloudLlm(savedLlm),
      };
      hydrateFromServer(syncedNews, savedLlm);
      onConfigUpdated(syncedNews, savedLlm);
      setSaveNotice(t('news.cfgSavedOk'));
      emitToast({ message: t('news.cfgSavedOk'), variant: 'success' });
      if (triggerComplete && onSaveAndSyncComplete) {
        onSaveAndSyncComplete(syncedNews, savedLlm);
      }
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setSaving(false);
    }
  };

  const persistNewsOnly = async () => {
    setSaving(true);
    setSaveNotice(null);
    setError(null);
    try {
      const newsUpdates = providers.map((p) => {
        const draftKey = (providerKeyInputs[p.provider_id] ?? '').trim();
        const shouldClear = Boolean(providerClearKeys[p.provider_id]);
        const nextEn =
          draftKey && !shouldClear ? true : (providerEnabled[p.provider_id] ?? p.enabled);
        return {
          provider_id: p.provider_id,
          enabled: nextEn,
          ...(draftKey && !shouldClear ? { api_key: draftKey } : {}),
          ...(shouldClear ? { clear_api_key: true } : {}),
        };
      });
      const savedNews = await updateNewsConfig({
        providers: newsUpdates,
        retention_days: Math.max(1, Math.min(3650, Math.round(retentionDays || 90))),
      });
      const mergedLlm = llmConfig ?? savedNews.llm_gateway;
      const syncedNews: NewsConfigResponse = {
        ...savedNews,
        llm_gateway: mergedLlm,
        has_cloud_llm_ready: hasConfiguredCloudLlm(mergedLlm),
      };
      hydrateFromServer(syncedNews, mergedLlm);
      onConfigUpdated(syncedNews, mergedLlm);
      setSaveNotice(t('news.cfgSavedOk'));
      emitToast({ message: t('news.cfgSavedOk'), variant: 'success' });
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setSaving(false);
    }
  };

  const persistLlmOnly = async () => {
    setSaving(true);
    setSaveNotice(null);
    setError(null);
    try {
      const draftLlmKey = llmKeyInput.trim();
      const draftFbKey = fallbackKeyInput.trim();
      const clampedTimeout = Math.max(1, Math.min(120, Number(failoverTimeoutSec || 15)));
      const savedLlm = await updateLlmConfig({
        provider_type: 'cloud',
        provider_preset: llmPreset,
        base_url: llmBaseUrl.trim(),
        model_name: llmModelName.trim(),
        enabled: clearLlmKey ? false : draftLlmKey ? true : llmEnabled,
        ...(draftLlmKey && !clearLlmKey ? { api_key: draftLlmKey } : {}),
        ...(clearLlmKey ? { clear_api_key: true } : {}),
        fallback_enabled: clearFallbackKey ? false : draftFbKey ? true : fallbackEnabled,
        fallback_provider_preset: fallbackPreset,
        fallback_base_url: fallbackBaseUrl.trim(),
        fallback_model_name: fallbackModelName.trim(),
        primary_failover_timeout_seconds: clampedTimeout,
        ...(draftFbKey && !clearFallbackKey ? { fallback_api_key: draftFbKey } : {}),
        ...(clearFallbackKey ? { clear_fallback_api_key: true } : {}),
      });
      const syncedNews: NewsConfigResponse = {
        providers: newsConfig?.providers ?? providers,
        retention_days: newsConfig?.retention_days ?? retentionDays,
        has_authoritative_news_ready: newsConfig?.has_authoritative_news_ready ?? false,
        has_keyed_news_ready: newsConfig?.has_keyed_news_ready ?? false,
        onboarding_required: newsConfig?.onboarding_required ?? false,
        llm_gateway: savedLlm,
        has_cloud_llm_ready: hasConfiguredCloudLlm(savedLlm),
      };
      hydrateFromServer(syncedNews, savedLlm);
      onConfigUpdated(syncedNews, savedLlm);
      setSaveNotice(t('news.cfgSavedOk'));
      emitToast({ message: t('news.cfgSavedOk'), variant: 'success' });
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setSaving(false);
    }
  };

  const showNewsSection = mode === 'onboarding' || mode === 'page' || activeTab === 'news';
  const showLlmSection = mode === 'onboarding' || mode === 'page' || activeTab === 'llm';

  const renderNewsBlock = () => (
    <div className="flex flex-col gap-3" data-testid="news-config-section">
      <div className="flex items-start gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
        <ShieldCheck size={14} className="mt-0.5 shrink-0" style={{ color: 'var(--ok-ink)' }} />
        <span>{t('news.cfgNewsPolicyNote')}</span>
      </div>

      {/* Keyless direct channels: spacious full-width horizontal cards (#11) */}
      <div className="flex flex-col gap-1.5">
        <span className="eyebrow">{t('news.cfgKeylessGroup')}</span>
        {providers.length === 0 ? (
          <div
            className="flex flex-wrap items-center justify-between gap-2.5 rounded-md border border-[var(--line)] bg-[var(--surface-sunk)] px-3 py-3 text-[length:var(--text-xs)]"
            data-testid="news-providers-empty-retry"
          >
            <span className="text-[var(--ink-soft)]">
              {configError ? `${configError.title}: ${configError.message}` : t('news.providersLoadError')}
            </span>
            {onRetryConfig && (
              <button
                type="button"
                className="btn btn--primary h-7 px-3 text-[length:var(--text-xs)]"
                data-testid="news-retry-providers-btn"
                onClick={onRetryConfig}
              >
                <RefreshCw size={11} />
                <span>{t('news.retryConfigBtn')}</span>
              </button>
            )}
          </div>
        ) : (
        <div
          className="flex flex-col gap-2.5"
          data-testid="news-keyless-grid"
        >
          {keylessProviders.map((p) => {
            const enabled = providerEnabled[p.provider_id] ?? p.enabled;
            const probe = newsTestResults[p.provider_id];
            return (
              <div
                key={p.provider_id}
                className="flex w-full flex-col gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-sunk)] px-3 py-2.5"
                data-testid={`news-keyless-card-${p.provider_id}`}
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex min-w-0 flex-wrap items-center gap-2">
                    <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                      {p.provider_id === 'aihot'
                        ? t('news.cfgProviderAihotTitle')
                        : p.display_name}
                    </span>
                    <span className="chip chip--ok">{t('news.cfgKeylessReady')}</span>
                  </div>
                  <label className="flex shrink-0 cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--ink)]">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={enabled}
                      onChange={(e) =>
                        setProviderEnabled((prev) => ({
                          ...prev,
                          [p.provider_id]: e.target.checked,
                        }))
                      }
                    />
                    <span>{t('news.cfgEnabledLabel')}</span>
                  </label>
                </div>

                <p className="text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-soft)]">
                  {p.provider_id === 'aihot'
                    ? t('news.cfgProviderAihotDesc')
                    : p.description}
                </p>

                <div className="flex flex-wrap items-center justify-between gap-2">
                  <button
                    type="button"
                    data-testid={`test-news-${p.provider_id}`}
                    className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
                    onClick={() => void handleTestNewsSource(p.provider_id)}
                    disabled={testingNewsId === p.provider_id}
                  >
                    <PlugZap size={11} className={testingNewsId === p.provider_id ? 'spin' : ''} />
                    <span>
                      {testingNewsId === p.provider_id
                        ? t('news.cfgTestingBtn')
                        : t('news.cfgTestBtn')}
                    </span>
                  </button>
                  {probe && (
                    <span
                      className={`inline-flex items-center gap-1 text-[length:var(--text-xs)] ${
                        probe.ok ? 'text-[var(--info-ink)]' : 'text-[var(--err-ink)]'
                      }`}
                    >
                      {probe.ok ? <CheckCircle2 size={11} /> : <XCircle size={11} />}
                      <span>
                        {probe.ok
                          ? t('news.cfgTestNewsOk', {
                              latency: Math.round(probe.latency_ms),
                              count: probe.sample_count,
                            })
                          : probe.message}
                      </span>
                    </span>
                  )}
                </div>
              </div>
            );
          })}
        </div>
        )}
      </div>

      {/* Free-tier keyed providers */}
      <div className="flex flex-col gap-1.5">
        <span className="eyebrow">{t('news.cfgKeyedGroup')}</span>
        <div className="flex flex-col gap-2">
          {keyedProviders.map((p) => {
            const enabled = providerEnabled[p.provider_id] ?? p.enabled;
            const probe = newsTestResults[p.provider_id];
            const guideKey = providerGuideKey(p.provider_id);
            const isClearing = Boolean(providerClearKeys[p.provider_id]);
            return (
              <div
                key={p.provider_id}
                className="flex flex-col gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-sunk)] p-2.5"
              >
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-[0.76rem] font-semibold text-[var(--ink)]">
                      {p.display_name}
                    </span>
                    {p.has_api_key && p.masked_key && !isClearing && (
                      <span className="chip chip--ok num">
                        {t('news.cfgMaskedSaved', { mask: p.masked_key })}
                      </span>
                    )}
                  </div>
                  <label className="flex cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--ink)]">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={enabled}
                      onChange={(e) =>
                        setProviderEnabled((prev) => ({
                          ...prev,
                          [p.provider_id]: e.target.checked,
                        }))
                      }
                    />
                    <span>{t('news.cfgEnabledLabel')}</span>
                  </label>
                </div>

                {guideKey && (
                  <p className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">{t(guideKey)}</p>
                )}

                <div className="flex flex-wrap items-center gap-2">
                  <input
                    type="password"
                    autoComplete="off"
                    data-testid={`news-key-input-${p.provider_id}`}
                    className="input h-8 min-w-[14rem] flex-1 font-mono text-[length:var(--text-xs)]"
                    placeholder={t('news.cfgApiKeyPlaceholder')}
                    value={providerKeyInputs[p.provider_id] ?? ''}
                    onChange={(e) => {
                      const val = e.target.value;
                      setProviderKeyInputs((prev) => ({ ...prev, [p.provider_id]: val }));
                      if (val.trim()) {
                        setProviderClearKeys((prev) => ({ ...prev, [p.provider_id]: false }));
                      }
                    }}
                  />
                  <button
                    type="button"
                    data-testid={`test-news-${p.provider_id}`}
                    className="btn btn--ghost h-8 px-2.5 text-[length:var(--text-xs)]"
                    onClick={() => void handleTestNewsSource(p.provider_id)}
                    disabled={testingNewsId === p.provider_id}
                  >
                    <PlugZap size={11} className={testingNewsId === p.provider_id ? 'spin' : ''} />
                    <span>
                      {testingNewsId === p.provider_id
                        ? t('news.cfgTestingBtn')
                        : t('news.cfgTestBtn')}
                    </span>
                  </button>
                  {p.has_api_key && (
                    <button
                      type="button"
                      className="btn btn--quiet h-8 px-2 text-[length:var(--text-xs)]"
                      onClick={() => {
                        setProviderKeyInputs((prev) => ({ ...prev, [p.provider_id]: '' }));
                        setProviderClearKeys((prev) => ({ ...prev, [p.provider_id]: !isClearing }));
                      }}
                    >
                      <Trash2 size={11} />
                      <span>{t('news.cfgClearKeyBtn')}</span>
                    </button>
                  )}
                </div>

                {probe && (
                  <div
                    className={`flex items-center gap-1.5 text-[length:var(--text-xs)] ${
                      probe.ok ? 'text-[var(--info-ink)]' : 'text-[var(--err-ink)]'
                    }`}
                  >
                    {probe.ok ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
                    <span>
                      {probe.ok
                        ? t('news.cfgTestNewsOk', {
                            latency: Math.round(probe.latency_ms),
                            count: probe.sample_count,
                          })
                        : probe.message}
                    </span>
                  </div>
                )}
              </div>
            );
          })}
        </div>
      </div>

      {/* Retention days setting in modal or settings-page mode */}
      {(mode === 'modal' || mode === 'page') && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-sunk)] px-3 py-2">
          <div>
            <div className="text-[length:var(--text-xs)] font-medium text-[var(--ink)]">
              {t('news.cfgRetentionLabel')}
            </div>
            <div className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('news.cfgRetentionHint')}
            </div>
          </div>
          <input
            type="number"
            min={1}
            max={3650}
            className="input h-8 w-24 num text-right text-[length:var(--text-xs)]"
            value={retentionDays}
            onChange={(e) => setRetentionDays(Number(e.target.value) || 90)}
          />
        </div>
      )}
    </div>
  );

  const renderPresetGrid = (
    slot: 'primary' | 'fallback',
    selectedPreset: LLMProviderPreset,
    onSelect: (preset: LLMPresetInfo) => void,
  ) => (
    <div
      className="grid grid-cols-2 gap-1.5 sm:grid-cols-3"
      data-testid={slot === 'fallback' ? 'llm-fallback-preset-buttons' : 'llm-preset-buttons'}
    >
      {presets.map((preset) => {
        const isSavedPreset = isPresetApiConfigured(activeLlm, preset.preset_id, slot);
        return (
          <button
            key={preset.preset_id}
            type="button"
            data-testid={
              slot === 'fallback'
                ? `llm-fallback-preset-${preset.preset_id}`
                : `llm-preset-${preset.preset_id}`
            }
            className="mode-chip flex-wrap justify-between gap-1 px-2.5 py-1.5 text-[length:var(--text-xs)]"
            data-active={selectedPreset === preset.preset_id}
            onClick={() => onSelect(preset)}
          >
            <span className="truncate font-medium">{preset.display_name}</span>
            {isSavedPreset && (
              <span
                data-testid={
                  slot === 'fallback'
                    ? `llm-fallback-preset-configured-${preset.preset_id}`
                    : `llm-preset-configured-${preset.preset_id}`
                }
                className="rounded px-1.5 py-0.5 text-[0.75rem] font-semibold leading-none"
                style={{
                  border: '1px solid var(--accent)',
                  background: 'var(--accent-soft)',
                  color: 'var(--accent)',
                }}
              >
                {t('news.cfgPresetConfiguredBadge')}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );

  const renderLlmBlock = () => {
    const fbPresetLabel =
      presets.find((p) => p.preset_id === (activeLlm?.fallback_provider_preset ?? fallbackPreset))
        ?.display_name ?? fallbackPreset;

    return (
      <div className="flex flex-col gap-3" data-testid="llm-config-section">
        {/* Cloud-only notice banner — local models strictly excluded in UI */}
        <div
          className="flex items-start gap-2 rounded-md border border-[var(--line)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]"
          data-testid="llm-cloud-only-notice"
        >
          <Cpu size={14} className="mt-0.5 shrink-0" style={{ color: 'var(--accent)' }} />
          <span>{t('news.cfgLlmCloudOnlyNotice')}</span>
        </div>

        <div className="flex flex-col gap-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="eyebrow">{t('news.cfgLlmPresetsLabel')}</span>
            <div className="flex flex-wrap items-center gap-1.5">
              <span className={`chip ${activeLlm?.has_api_key ? 'chip--ok' : 'chip--quiet'}`}>
                {activeLlm?.has_api_key ? t('news.cfgLlmReadyBadge') : t('news.cfgLlmNotReadyBadge')}
              </span>
              {!confirmClearAll ? (
                <button
                  type="button"
                  data-testid="llm-clear-all-btn"
                  className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                  disabled={saving}
                  onClick={() => setConfirmClearAll(true)}
                >
                  <Trash2 size={11} />
                  <span>{t('news.cfgLlmClearAllBtn')}</span>
                </button>
              ) : (
                <div className="flex items-center gap-1">
                  <button
                    type="button"
                    data-testid="llm-clear-all-confirm-btn"
                    className="btn btn--ghost h-6 border-[var(--err-ink)] px-2 text-[length:var(--text-xs)] text-[var(--err-ink)]"
                    disabled={saving}
                    onClick={() => void handleClearLlmSlot('all')}
                  >
                    <Trash2 size={11} />
                    <span>{t('news.cfgLlmClearAllConfirmBtn')}</span>
                  </button>
                  <button
                    type="button"
                    className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                    onClick={() => setConfirmClearAll(false)}
                  >
                    <span>{t('news.cfgLlmClearCancelBtn')}</span>
                  </button>
                </div>
              )}
            </div>
          </div>
          {renderPresetGrid('primary', llmPreset, handleSelectPreset)}
        </div>

        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
          <label className="flex flex-col gap-1">
            <span className="eyebrow">{t('news.cfgLlmBaseUrlLabel')}</span>
            <input
              type="text"
              data-testid="llm-base-url-input"
              className="input h-8 font-mono text-[length:var(--text-xs)]"
              value={llmBaseUrl}
              onChange={(e) => setLlmBaseUrl(e.target.value)}
            />
          </label>
          <label className="flex flex-col gap-1">
            <span className="eyebrow">{t('news.cfgLlmModelLabel')}</span>
            <input
              type="text"
              data-testid="llm-model-name-input"
              className="input h-8 font-mono text-[length:var(--text-xs)]"
              value={llmModelName}
              onChange={(e) => setLlmModelName(e.target.value)}
            />
          </label>
        </div>

        <div className="flex flex-col gap-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="eyebrow">{t('news.cfgLlmKeyLabel')}</span>
            {activeLlm?.has_api_key && activeLlm?.masked_key && !clearLlmKey && (
              <span className="chip chip--ok num">
                {t('news.cfgMaskedSaved', { mask: activeLlm.masked_key })}
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <input
              type="password"
              autoComplete="off"
              data-testid="llm-api-key-input"
              className="input h-8 min-w-[14rem] flex-1 font-mono text-[length:var(--text-xs)]"
              placeholder={t('news.cfgApiKeyPlaceholder')}
              value={llmKeyInput}
              onChange={(e) => {
                setLlmKeyInput(e.target.value);
                if (e.target.value.trim()) {
                  setClearLlmKey(false);
                  setLlmEnabled(true);
                }
              }}
            />
            <button
              type="button"
              data-testid="test-llm-btn"
              className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
              onClick={() => void handleTestLlm('primary')}
              disabled={testingLlm}
            >
              <PlugZap size={12} className={testingLlm ? 'spin' : ''} />
              <span>{testingLlm ? t('news.cfgTestingBtn') : t('news.cfgTestBtn')}</span>
            </button>
            {activeLlm?.has_api_key && (
              <button
                type="button"
                className="btn btn--quiet h-8 px-2 text-[length:var(--text-xs)]"
                onClick={() => {
                  setLlmKeyInput('');
                  setClearLlmKey((prev) => !prev);
                }}
              >
                <Trash2 size={11} />
                <span>{t('news.cfgClearKeyBtn')}</span>
              </button>
            )}
          </div>
        </div>

        <label className="flex cursor-pointer items-center gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
          <input
            type="checkbox"
            className="checkbox"
            checked={llmEnabled}
            onChange={(e) => setLlmEnabled(e.target.checked)}
          />
          <span>{t('news.cfgLlmEnableToggle')}</span>
        </label>

        {llmTestResult && (
          <div
            className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[length:var(--text-xs)] ${
              llmTestResult.ok
                ? 'border-[var(--ok-ink)]/40 bg-[var(--surface-sunk)] text-[var(--info-ink)]'
                : 'border-[var(--err-ink)]/40 bg-[var(--surface-sunk)] text-[var(--err-ink)]'
            }`}
            data-testid="llm-test-result"
          >
            {llmTestResult.ok ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
            <span>
              {llmTestResult.ok
                ? t('news.cfgTestLlmOk', {
                    latency: Math.round(llmTestResult.latency_ms),
                    model: llmTestResult.model_name,
                    preview: llmTestResult.response_preview || 'ok',
                  })
                : llmTestResult.error || 'Connection test failed'}
            </span>
          </div>
        )}

        {/* Dual Cloud LLM Inline Extension Box */}
        <LlmFallbackExtension
          activeLlm={activeLlm}
          fbPresetLabel={fbPresetLabel}
          fallbackExpanded={fallbackExpanded}
          onToggleExpanded={() => setFallbackExpanded((prev) => !prev)}
          fallbackEnabled={fallbackEnabled}
          onFallbackEnabledChange={setFallbackEnabled}
          confirmClearFallback={confirmClearFallback}
          onConfirmClearFallbackChange={setConfirmClearFallback}
          saving={saving}
          onClearFallback={() => void handleClearLlmSlot('fallback')}
          failoverTimeoutSec={failoverTimeoutSec}
          onFailoverTimeoutChange={setFailoverTimeoutSec}
          fallbackPreset={fallbackPreset}
          onSelectFallbackPreset={handleSelectFallbackPreset}
          renderPresetGrid={renderPresetGrid}
          fallbackBaseUrl={fallbackBaseUrl}
          onFallbackBaseUrlChange={setFallbackBaseUrl}
          fallbackModelName={fallbackModelName}
          onFallbackModelNameChange={setFallbackModelName}
          clearFallbackKey={clearFallbackKey}
          fallbackKeyInput={fallbackKeyInput}
          onFallbackKeyInputChange={(val) => {
            setFallbackKeyInput(val);
            if (val.trim()) {
              setClearFallbackKey(false);
              setFallbackEnabled(true);
            }
          }}
          testingFallback={testingFallback}
          onTestFallback={() => void handleTestLlm('fallback')}
          fallbackTestResult={fallbackTestResult}
        />
      </div>
    );
  };

  if (mode === 'modal') {
    return (
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <div
          className="flex flex-1 min-h-0 flex-col gap-3 overflow-y-auto px-4 py-3"
          data-testid="news-cfg-scroll-body"
        >
          {error && (
            <div className="note note--danger flex items-center gap-2 text-[length:var(--text-xs)]">
              <TriangleAlert size={13} className="shrink-0" />
              <span>
                {error.title}: {error.message}
              </span>
            </div>
          )}

          {saveNotice && (
            <div className="note flex items-center gap-2 text-[length:var(--text-xs)] text-[var(--info-ink)]">
              <CheckCircle2 size={13} className="shrink-0" />
              <span>{saveNotice}</span>
            </div>
          )}

          {showNewsSection && renderNewsBlock()}
          {showLlmSection && renderLlmBlock()}
        </div>

        <div
          className="dialog__foot shrink-0 bg-[var(--surface)]"
          data-testid="news-cfg-footer"
        >
          <button
            type="button"
            data-testid="news-cfg-save-btn"
            className="btn btn--primary h-8 px-4 text-[length:var(--text-xs)]"
            onClick={() => void persistAll(false)}
            disabled={saving}
          >
            {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
            <span>{saving ? t('news.cfgSavingBtn') : t('news.cfgSaveBtn')}</span>
          </button>
        </div>
      </div>
    );
  }

  if (mode === 'page') {
    return (
      <div className="flex flex-col gap-3" data-testid="news-llm-settings-page-form">
        {error && (
          <div className="note note--danger flex items-center gap-2 text-[length:var(--text-xs)]">
            <TriangleAlert size={13} className="shrink-0" />
            <span>
              {error.title}: {error.message}
            </span>
          </div>
        )}

        {saveNotice && (
          <div className="note flex items-center gap-2 text-[length:var(--text-xs)] text-[var(--info-ink)]">
            <CheckCircle2 size={13} className="shrink-0" />
            <span>{saveNotice}</span>
          </div>
        )}

        <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
          <div className="moss-card p-4 gap-3">
            <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
              <div className="flex items-center gap-2">
                <Newspaper size={15} style={{ color: 'var(--accent)' }} />
                <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                  {t('news.cfgTabNews')}
                </span>
              </div>
              <button
                type="button"
                data-testid="news-only-save-btn"
                className={`btn h-7 px-3 text-[length:var(--text-xs)] ${newsDirty ? 'btn--primary' : 'btn--ghost'}`}
                onClick={() => void persistNewsOnly()}
                disabled={saving}
              >
                <Save size={11} />
                <span>{t('news.cfgSaveBtn')}</span>
              </button>
            </div>
            {renderNewsBlock()}
          </div>

          <div className="moss-card p-4 gap-3">
            <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
              <div className="flex items-center gap-2">
                <KeyRound size={15} style={{ color: 'var(--accent)' }} />
                <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
                  {t('news.cfgTabLlm')}
                </span>
              </div>
              <button
                type="button"
                data-testid="llm-only-save-btn"
                className={`btn h-7 px-3 text-[length:var(--text-xs)] ${llmDirty ? 'btn--primary' : 'btn--ghost'}`}
                onClick={() => void persistLlmOnly()}
                disabled={saving}
              >
                <Save size={11} />
                <span>{t('news.cfgSaveBtn')}</span>
              </button>
            </div>
            {renderLlmBlock()}
          </div>
        </div>

        {isDirty ? (
          <div className="settings-dirty-bar" data-testid="news-llm-dirty-bar">
            <span className="text-[length:var(--text-xs)] font-semibold text-[var(--warn-ink)]">
              {t('settings.dirtyBanner')}
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                className="btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]"
                data-testid="news-cfg-reset-btn"
                onClick={() => hydrateFromServer(newsConfig, llmConfig)}
                disabled={saving}
              >
                <RotateCcw size={12} />
                <span>{t('settings.dirtyResetBtn')}</span>
              </button>
              <button
                type="button"
                data-testid="news-cfg-save-btn"
                className="btn btn--primary h-8 px-4 text-[length:var(--text-xs)]"
                onClick={() => void persistAll(false)}
                disabled={saving}
              >
                {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
                <span>{saving ? t('news.cfgSavingBtn') : t('news.cfgSaveBtn')}</span>
              </button>
            </div>
          </div>
        ) : (
          <div className="flex items-center justify-end border-t border-[var(--line)] pt-3">
            <button
              type="button"
              data-testid="news-cfg-save-btn"
              className="btn btn--primary h-9 px-4 text-[length:var(--text-xs)]"
              onClick={() => void persistAll(false)}
              disabled={saving}
            >
              {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
              <span>{saving ? t('news.cfgSavingBtn') : t('news.cfgSaveBtn')}</span>
            </button>
          </div>
        )}
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-3">
      {error && (
        <div className="note note--danger selectable flex items-center gap-2 text-[length:var(--text-xs)]">
          <TriangleAlert size={13} className="shrink-0" />
          <span>
            {error.title}: {error.message}
          </span>
        </div>
      )}

      {saveNotice && (
        <div className="note flex items-center gap-2 text-[length:var(--text-xs)] text-[var(--info-ink)]">
          <CheckCircle2 size={13} className="shrink-0" />
          <span>{saveNotice}</span>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[var(--accent)] bg-[var(--surface-sunk)] px-4 py-3.5">
        <div className="flex flex-col gap-1">
          <span className="eyebrow" style={{ color: 'var(--accent-text)' }}>
            {t('news.onbStep1Tag')}
          </span>
          <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
            {t('news.onbQuickStartTitle')}
          </span>
          <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
            {t('news.onbQuickStartDesc')}
          </span>
        </div>
        <button
          type="button"
          data-testid="news-onb-quick-start-btn"
          className="btn btn--primary h-9 shrink-0 px-4 text-[length:var(--text-xs)]"
          disabled={saving}
          onClick={() => void persistAll(true, true)}
        >
          {saving ? <RefreshCw size={13} className="spin" /> : <Newspaper size={13} />}
          <span>{saving ? t('news.cfgSavingBtn') : t('news.onbQuickStartBtn')}</span>
        </button>
      </div>

      <details className="rounded-lg border border-[var(--line)] bg-[var(--surface)]" data-testid="news-onb-advanced-details">
        <summary
          className="cursor-pointer px-4 py-2.5 text-[length:var(--text-xs)] font-semibold text-[var(--ink-soft)] hover:text-[var(--ink)]"
          data-testid="news-onb-advanced-toggle"
        >
          {t('news.onbAdvancedToggle')}
        </summary>
        <div className="grid grid-cols-1 gap-4 border-t border-[var(--line)] p-4 xl:grid-cols-2">
          <div className="moss-card p-4 gap-3">
            <div className="flex items-center gap-2 border-b border-[var(--line)] pb-2.5">
              <Newspaper size={15} style={{ color: 'var(--accent)' }} />
              <div className="flex flex-col">
                <span className="eyebrow" style={{ color: 'var(--accent-text)' }}>
                  {t('news.onbStep1Tag')}
                </span>
                <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                  {t('news.onbStep1Title')}
                </span>
              </div>
            </div>
            <p className="text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-soft)]">
              {t('news.onbStep1Desc')}
            </p>
            {renderNewsBlock()}
          </div>

          <div className="moss-card p-4 gap-3">
            <div className="flex items-center gap-2 border-b border-[var(--line)] pb-2.5">
              <KeyRound size={15} style={{ color: 'var(--accent)' }} />
              <div className="flex flex-col">
                <span className="eyebrow" style={{ color: 'var(--accent-text)' }}>
                  {t('news.onbStep2Tag')}
                </span>
                <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                  {t('news.onbStep2Title')}
                </span>
              </div>
            </div>
            <p className="text-[length:var(--text-xs)] leading-relaxed text-[var(--ink-soft)]">
              {t('news.onbStep2Desc')}
            </p>
            {renderLlmBlock()}
          </div>
        </div>
      </details>

      <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
        <button
          type="button"
          data-testid="news-onb-skip-btn"
          className="btn btn--quiet h-9 px-3.5 text-[length:var(--text-xs)]"
          onClick={onSkipOnboarding}
          disabled={saving}
        >
          <span>{t('news.onbSkipBtn')}</span>
        </button>

        <button
          type="button"
          data-testid="news-onb-save-sync-btn"
          className="btn btn--ghost h-9 px-4 text-[length:var(--text-xs)]"
          onClick={() => void persistAll(true)}
          disabled={saving}
        >
          {saving ? <RefreshCw size={13} className="spin" /> : <Save size={13} />}
          <span>{saving ? t('news.cfgSavingBtn') : t('news.onbSaveAndSyncBtn')}</span>
        </button>
      </div>
    </div>
  );
};
