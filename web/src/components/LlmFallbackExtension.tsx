import React from 'react';
import {
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  PlugZap,
  Trash2,
  XCircle,
} from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type {
  LLMGatewayConfigSummary,
  LLMPresetInfo,
  LLMProviderPreset,
  LLMTestConnectionResult,
} from '../types';

export interface LlmFallbackExtensionProps {
  activeLlm: LLMGatewayConfigSummary | null;
  fbPresetLabel: string;
  fallbackExpanded: boolean;
  onToggleExpanded: () => void;
  fallbackEnabled: boolean;
  onFallbackEnabledChange: (checked: boolean) => void;
  confirmClearFallback: boolean;
  onConfirmClearFallbackChange: (confirm: boolean) => void;
  saving: boolean;
  onClearFallback: () => void;
  failoverTimeoutSec: number;
  onFailoverTimeoutChange: (sec: number) => void;
  fallbackPreset: LLMProviderPreset;
  onSelectFallbackPreset: (preset: LLMPresetInfo) => void;
  renderPresetGrid: (
    slot: 'primary' | 'fallback',
    selected: LLMProviderPreset,
    onSelect: (p: LLMPresetInfo) => void,
  ) => React.ReactNode;
  fallbackBaseUrl: string;
  onFallbackBaseUrlChange: (val: string) => void;
  fallbackModelName: string;
  onFallbackModelNameChange: (val: string) => void;
  clearFallbackKey: boolean;
  fallbackKeyInput: string;
  onFallbackKeyInputChange: (val: string) => void;
  testingFallback: boolean;
  onTestFallback: () => void;
  fallbackTestResult: LLMTestConnectionResult | null;
}

export const LlmFallbackExtension: React.FC<LlmFallbackExtensionProps> = ({
  activeLlm,
  fbPresetLabel,
  fallbackExpanded,
  onToggleExpanded,
  fallbackEnabled,
  onFallbackEnabledChange,
  confirmClearFallback,
  onConfirmClearFallbackChange,
  saving,
  onClearFallback,
  failoverTimeoutSec,
  onFailoverTimeoutChange,
  fallbackPreset,
  onSelectFallbackPreset,
  renderPresetGrid,
  fallbackBaseUrl,
  onFallbackBaseUrlChange,
  fallbackModelName,
  onFallbackModelNameChange,
  clearFallbackKey,
  fallbackKeyInput,
  onFallbackKeyInputChange,
  testingFallback,
  onTestFallback,
  fallbackTestResult,
}) => {
  const { t } = useI18n();

  return (
    <div
      className="rounded-md border border-[var(--line)] bg-[var(--surface-sunk)]"
      data-testid="llm-fallback-box"
    >
      <button
        type="button"
        data-testid="llm-fallback-toggle-box"
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition-colors hover:bg-[var(--surface)]"
        aria-expanded={fallbackExpanded}
        onClick={onToggleExpanded}
      >
        <span className="text-[length:var(--text-xs)] font-medium text-[var(--ink)]">
          {t('news.cfgFallbackTriggerLabel')}
        </span>
        <div className="flex items-center gap-2">
          {activeLlm?.fallback_enabled && activeLlm?.fallback_has_api_key && (
            <span className="chip chip--ok" data-testid="llm-fallback-ready-pill">
              {t('news.cfgFallbackReadyStatus', { preset: fbPresetLabel })}
            </span>
          )}
          {fallbackExpanded ? (
            <ChevronUp size={13} className="text-[var(--ink-soft)]" />
          ) : (
            <ChevronDown size={13} className="text-[var(--ink-soft)]" />
          )}
        </div>
      </button>

      {fallbackExpanded && (
        <div
          className="flex flex-col gap-3 border-t border-[var(--line)] px-3 py-3"
          data-testid="llm-fallback-extension"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <label className="flex cursor-pointer items-center gap-2 text-[length:var(--text-xs)] font-medium text-[var(--ink)]">
              <input
                type="checkbox"
                className="checkbox"
                data-testid="llm-fallback-enable-checkbox"
                checked={fallbackEnabled}
                onChange={(e) => onFallbackEnabledChange(e.target.checked)}
              />
              <span>{t('news.cfgFallbackEnableToggle')}</span>
            </label>

            <div className="flex items-center gap-1.5">
              {!confirmClearFallback ? (
                <button
                  type="button"
                  data-testid="llm-clear-fallback-btn"
                  className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                  disabled={saving}
                  onClick={() => onConfirmClearFallbackChange(true)}
                >
                  <Trash2 size={11} />
                  <span>{t('news.cfgFallbackClearBtn')}</span>
                </button>
              ) : (
                <>
                  <button
                    type="button"
                    data-testid="llm-clear-fallback-confirm-btn"
                    className="btn btn--ghost h-6 border-[var(--err-ink)] px-2 text-[length:var(--text-xs)] text-[var(--err-ink)]"
                    disabled={saving}
                    onClick={onClearFallback}
                  >
                    <Trash2 size={11} />
                    <span>{t('news.cfgFallbackClearConfirmBtn')}</span>
                  </button>
                  <button
                    type="button"
                    className="btn btn--quiet h-6 px-2 text-[length:var(--text-xs)]"
                    onClick={() => onConfirmClearFallbackChange(false)}
                  >
                    <span>{t('news.cfgLlmClearCancelBtn')}</span>
                  </button>
                </>
              )}
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--line)] bg-[var(--surface)] px-2.5 py-2">
            <div className="min-w-0">
              <div className="text-[length:var(--text-xs)] font-medium text-[var(--ink)]">
                {t('news.cfgFallbackTimeoutLabel')}
              </div>
              <div className="text-[0.75rem] text-[var(--ink-soft)]">
                {t('news.cfgFallbackTimeoutHint')}
              </div>
            </div>
            <input
              type="number"
              min={1}
              max={120}
              step={1}
              data-testid="llm-failover-timeout-input"
              className="input h-7 w-20 num text-right text-[length:var(--text-xs)]"
              value={failoverTimeoutSec}
              onChange={(e) => onFailoverTimeoutChange(Math.max(1, Number(e.target.value) || 15))}
            />
          </div>

          <div className="flex flex-col gap-1.5">
            <span className="eyebrow">{t('news.cfgFallbackPresetsLabel')}</span>
            {renderPresetGrid('fallback', fallbackPreset, onSelectFallbackPreset)}
          </div>

          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            <label className="flex flex-col gap-1">
              <span className="eyebrow">{t('news.cfgFallbackBaseUrlLabel')}</span>
              <input
                type="text"
                data-testid="llm-fallback-base-url-input"
                className="input h-8 font-mono text-[length:var(--text-xs)]"
                value={fallbackBaseUrl}
                onChange={(e) => onFallbackBaseUrlChange(e.target.value)}
              />
            </label>
            <label className="flex flex-col gap-1">
              <span className="eyebrow">{t('news.cfgFallbackModelLabel')}</span>
              <input
                type="text"
                data-testid="llm-fallback-model-name-input"
                className="input h-8 font-mono text-[length:var(--text-xs)]"
                value={fallbackModelName}
                onChange={(e) => onFallbackModelNameChange(e.target.value)}
              />
            </label>
          </div>

          <div className="flex flex-col gap-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="eyebrow">{t('news.cfgFallbackKeyLabel')}</span>
              {activeLlm?.fallback_has_api_key &&
                activeLlm?.fallback_masked_key &&
                !clearFallbackKey && (
                  <span className="chip chip--ok num">
                    {t('news.cfgMaskedSaved', { mask: activeLlm.fallback_masked_key })}
                  </span>
                )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <input
                type="password"
                autoComplete="off"
                data-testid="llm-fallback-api-key-input"
                className="input h-8 min-w-[14rem] flex-1 font-mono text-[length:var(--text-xs)]"
                placeholder={t('news.cfgApiKeyPlaceholder')}
                value={fallbackKeyInput}
                onChange={(e) => onFallbackKeyInputChange(e.target.value)}
              />
              <button
                type="button"
                data-testid="test-llm-fallback-btn"
                className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
                onClick={onTestFallback}
                disabled={testingFallback}
              >
                <PlugZap size={12} className={testingFallback ? 'spin' : ''} />
                <span>
                  {testingFallback ? t('news.cfgTestingBtn') : t('news.cfgFallbackTestBtn')}
                </span>
              </button>
            </div>
          </div>

          {fallbackTestResult && (
            <div
              className={`flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-[length:var(--text-xs)] ${
                fallbackTestResult.ok
                  ? 'border-[var(--ok-ink)]/40 bg-[var(--surface)] text-[var(--info-ink)]'
                  : 'border-[var(--err-ink)]/40 bg-[var(--surface)] text-[var(--err-ink)]'
              }`}
              data-testid="llm-fallback-test-result"
            >
              {fallbackTestResult.ok ? <CheckCircle2 size={12} /> : <XCircle size={12} />}
              <span>
                {fallbackTestResult.ok
                  ? t('news.cfgTestLlmOk', {
                      latency: Math.round(fallbackTestResult.latency_ms),
                      model: fallbackTestResult.model_name,
                      preview: fallbackTestResult.response_preview || 'ok',
                    })
                  : fallbackTestResult.error || 'Fallback connection test failed'}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
