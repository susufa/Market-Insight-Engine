import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  Activity,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  PlugZap,
  RefreshCw,
  RotateCcw,
  Save,
  Shield,
  Trash2,
  TriangleAlert,
  XCircle,
} from 'lucide-react';
import {
  fetchProviderConfig,
  fetchProvidersHealth,
  resetProviderCircuit,
  testProviderConnection,
  updateProviderConfig,
  updateProvidersRouting,
} from '../api';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { createRequestGuard } from '../lib/requestGuard';
import type {
  ProviderConfigPublicView,
  ProviderHealthItem,
  ProviderTestResult,
} from '../types';

export type ProviderId = 'akshare' | 'yahoo' | 'tushare' | 'custom';

export interface ProviderSettingsFormProps {
  mode: 'page' | 'modal';
  active?: boolean;
  onCancel?: () => void;
  onConfigSaved?: (view: ProviderConfigPublicView) => void;
  onDirtyChange?: (dirty: boolean) => void;
}

/**
 * Reusable masked data-provider & network proxy configuration form used by
 * SettingsPage (`mode="page"`).
 */
export const ProviderSettingsForm: React.FC<ProviderSettingsFormProps> = ({
  mode,
  active = true,
  onCancel,
  onConfigSaved,
  onDirtyChange,
}) => {
  const { locale, t } = useI18n();
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [testingId, setTestingId] = useState<ProviderId | null>(null);
  const [loadError, setLoadError] = useState<FriendlyError | null>(null);
  const [saveMessage, setSaveMessage] = useState<string | null>(null);
  const [probeResults, setProbeResults] = useState<Partial<Record<ProviderId, ProviderTestResult>>>(
    {},
  );

  // Stored masked views (never hold raw persisted secrets in browser storage)
  const [akshareEnabled, setAkshareEnabled] = useState(true);
  const [yahooEnabled, setYahooEnabled] = useState(true);
  const [yahooProxy, setYahooProxy] = useState('');
  const [tushareEnabled, setTushareEnabled] = useState(false);
  const [tushareConfigured, setTushareConfigured] = useState(false);
  const [tushareMasked, setTushareMasked] = useState<string | null>(null);
  const [tushareTokenInput, setTushareTokenInput] = useState('');
  const [clearTushareToken, setClearTushareToken] = useState(false);

  const [customEnabled, setCustomEnabled] = useState(false);
  const [customBaseUrl, setCustomBaseUrl] = useState('');
  const [customUrlTemplate, setCustomUrlTemplate] = useState('');
  const [customResponseFormat, setCustomResponseFormat] = useState<'json' | 'csv'>('json');
  const [customDataPath, setCustomDataPath] = useState('');
  const [customFieldMapText, setCustomFieldMapText] = useState('');
  const [customHeadersInput, setCustomHeadersInput] = useState('');
  const [customHeaderKeys, setCustomHeaderKeys] = useState<string[]>([]);
  const [customConfigured, setCustomConfigured] = useState(false);
  const [customMasked, setCustomMasked] = useState<string | null>(null);
  const [customTokenInput, setCustomTokenInput] = useState('');
  const [clearCustomToken, setClearCustomToken] = useState(false);

  const [healthItems, setHealthItems] = useState<ProviderHealthItem[]>([]);
  const [marketRouting, setMarketRouting] = useState<Record<string, string[]>>({});
  const [routingBusy, setRoutingBusy] = useState(false);
  const [resettingProvider, setResettingProvider] = useState<string | null>(null);

  const [httpProxy, setHttpProxy] = useState('');
  const [httpsProxy, setHttpsProxy] = useState('');
  const [caBundlePath, setCaBundlePath] = useState('');
  const [loadedView, setLoadedView] = useState<ProviderConfigPublicView | null>(null);
  const [initialSnap, setInitialSnap] = useState('');
  const loadGuardRef = useRef(createRequestGuard());
  const hydratedOnceRef = useRef(false);
  const dirtyRef = useRef(false);

  useEffect(() => {
    const guard = loadGuardRef.current;
    return () => guard.abort();
  }, []);

  const applyPublicView = useCallback((view: ProviderConfigPublicView) => {
    const akEn = view.akshare.enabled;
    const yhEn = view.yahoo?.enabled ?? true;
    const yhPr = view.yahoo?.proxy_url ?? '';
    const tsEn = view.tushare.enabled;
    const cuEn = view.custom.enabled;
    const cuUrl = view.custom.base_url ?? '';
    const cuTpl = view.custom.url_template ?? '';
    const cuFmt: 'json' | 'csv' = view.custom.response_format === 'csv' ? 'csv' : 'json';
    const cuPath = view.custom.data_path ?? '';
    const cuFmap = view.custom.field_map && Object.keys(view.custom.field_map).length > 0
      ? JSON.stringify(view.custom.field_map)
      : '';
    const hp = view.network.http_proxy ?? '';
    const hps = view.network.https_proxy ?? '';
    const ca = view.network.ca_bundle_path ?? '';
    setLoadedView(view);
    setAkshareEnabled(akEn);
    setYahooEnabled(yhEn);
    setYahooProxy(yhPr);
    setTushareEnabled(tsEn);
    setTushareConfigured(view.tushare.token_configured);
    setTushareMasked(view.tushare.token_masked ?? null);
    setCustomEnabled(cuEn);
    setCustomBaseUrl(cuUrl);
    setCustomUrlTemplate(cuTpl);
    setCustomResponseFormat(cuFmt);
    setCustomDataPath(cuPath);
    setCustomFieldMapText(cuFmap);
    setCustomHeaderKeys(view.custom.custom_header_keys ?? []);
    setCustomConfigured(view.custom.token_configured);
    setCustomMasked(view.custom.token_masked ?? null);
    setHttpProxy(hp);
    setHttpsProxy(hps);
    setCaBundlePath(ca);
    if (view.governance?.market_routing) {
      setMarketRouting(view.governance.market_routing);
    }
    setInitialSnap(
      JSON.stringify([akEn, yhEn, yhPr, tsEn, cuEn, cuUrl, cuTpl, cuFmt, cuPath, cuFmap, hp, hps, ca]),
    );
  }, []);

  const clearVolatileInputs = useCallback(() => {
    setTushareTokenInput('');
    setCustomTokenInput('');
    setCustomHeadersInput('');
    setClearTushareToken(false);
    setClearCustomToken(false);
  }, []);

  const loadHealth = useCallback(async () => {
    try {
      const h = await fetchProvidersHealth();
      setHealthItems(h.providers);
      setMarketRouting(h.market_routing);
    } catch {
      /* ignore transient telemetry failure */
    }
  }, []);

  const loadConfig = useCallback(async () => {
    const ticket = loadGuardRef.current.next('provider-config');
    setLoading(true);
    setLoadError(null);
    try {
      const view = await fetchProviderConfig();
      if (!loadGuardRef.current.isCurrent(ticket.token, 'provider-config')) return;
      // Preserve active user edits if a late config refresh arrives mid-edit.
      if (!hydratedOnceRef.current || !dirtyRef.current) {
        applyPublicView(view);
        hydratedOnceRef.current = true;
      } else {
        setLoadedView(view);
      }
      void loadHealth();
    } catch (err) {
      if (!loadGuardRef.current.isCurrent(ticket.token, 'provider-config')) return;
      setLoadError(parseApiError(err, locale));
    } finally {
      if (loadGuardRef.current.isCurrent(ticket.token, 'provider-config')) {
        setLoading(false);
      }
    }
  }, [applyPublicView, loadHealth, locale]);

  useEffect(() => {
    if (!active) {
      clearVolatileInputs();
      setProbeResults({});
      setSaveMessage(null);
      return;
    }
    void loadConfig();
  }, [active, loadConfig, clearVolatileInputs]);

  const currentSnap = JSON.stringify([
    akshareEnabled,
    yahooEnabled,
    yahooProxy,
    tushareEnabled,
    customEnabled,
    customBaseUrl,
    customUrlTemplate,
    customResponseFormat,
    customDataPath,
    customFieldMapText,
    httpProxy,
    httpsProxy,
    caBundlePath,
    marketRouting,
  ]);
  const isDirty = Boolean(
    initialSnap &&
      (currentSnap !== initialSnap ||
        tushareTokenInput.trim() !== '' ||
        customTokenInput.trim() !== '' ||
        customHeadersInput.trim() !== '' ||
        clearTushareToken ||
        clearCustomToken),
  );
  dirtyRef.current = isDirty;

  useEffect(() => {
    onDirtyChange?.(isDirty);
    return () => onDirtyChange?.(false);
  }, [isDirty, onDirtyChange]);

  const handleReset = () => {
    if (loadedView) {
      applyPublicView(loadedView);
    }
    clearVolatileInputs();
    setSaveMessage(null);
    setLoadError(null);
  };

  const saveSettings = async (event: React.FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setLoadError(null);
    setSaveMessage(null);
    try {
      let parsedFieldMap: Record<string, string> | undefined;
      if (customFieldMapText.trim()) {
        parsedFieldMap = JSON.parse(customFieldMapText) as Record<string, string>;
      }
      let parsedHeaders: Record<string, string> | undefined;
      if (customHeadersInput.trim()) {
        parsedHeaders = JSON.parse(customHeadersInput) as Record<string, string>;
      }
      const updated = await updateProviderConfig({
        akshare: { enabled: akshareEnabled },
        yahoo: {
          enabled: yahooEnabled,
          proxy_url: yahooProxy.trim(),
        },
        tushare: {
          enabled: tushareEnabled,
          token: clearTushareToken
            ? ''
            : tushareTokenInput.trim()
              ? tushareTokenInput.trim()
              : undefined,
        },
        custom: {
          enabled: customEnabled,
          base_url: customBaseUrl.trim(),
          url_template: customUrlTemplate.trim(),
          response_format: customResponseFormat,
          data_path: customDataPath.trim(),
          field_map: parsedFieldMap,
          custom_headers: parsedHeaders,
          token: clearCustomToken
            ? ''
            : customTokenInput.trim()
              ? customTokenInput.trim()
              : undefined,
        },
        network: {
          http_proxy: httpProxy.trim(),
          https_proxy: httpsProxy.trim(),
          ca_bundle_path: caBundlePath.trim(),
        },
      });
      applyPublicView(updated);
      clearVolatileInputs();
      void loadHealth();
      setSaveMessage(t('prov.saveOk'));
      emitToast({ message: t('prov.saveOk'), variant: 'success' });
      onConfigSaved?.(updated);
    } catch (err) {
      setLoadError(parseApiError(err, locale));
    } finally {
      setSaving(false);
    }
  };

  const runProbe = async (providerId: ProviderId) => {
    setTestingId(providerId);
    setLoadError(null);
    try {
      const res = await testProviderConnection({
        provider_id: providerId,
        base_url: providerId === 'custom' ? customBaseUrl.trim() || null : null,
        timeout_seconds: 8.0,
      });
      setProbeResults((prev) => ({ ...prev, [providerId]: res }));
    } catch (err) {
      setLoadError(parseApiError(err, locale));
    } finally {
      setTestingId(null);
    }
  };

  const renderProbeStatus = (pid: ProviderId) => {
    const res = probeResults[pid];
    if (!res) return null;
    if (res.ok) {
      return (
        <div className="note note--ok mt-1.5">
          <CheckCircle2 size={12} className="mt-0.5 shrink-0" />
          <span>
            {t('prov.probeOk')}
            {res.latency_ms !== null && res.latency_ms !== undefined
              ? t('prov.probeLatency', { ms: res.latency_ms.toFixed(0) })
              : ''}
          </span>
        </div>
      );
    }
    const friendly = parseApiError(
      {
        code: res.error_code || 'DATA_SOURCE_UNAVAILABLE',
        detail: res.detail,
      },
      locale,
    );
    return (
      <div className="note note--warn mt-1.5 flex-col gap-1">
        <div className="flex items-center gap-1.5 font-medium">
          <XCircle size={12} className="shrink-0" />
          <span>{friendly.title}</span>
        </div>
        <span>{friendly.message}</span>
        {friendly.hint && <span className="opacity-85">{friendly.hint}</span>}
      </div>
    );
  };

  const bodyContent = (
    <>
      {loadError && (
        <div className="note note--warn justify-between gap-2">
          <div className="flex items-start gap-2">
            <TriangleAlert size={13} className="mt-0.5 shrink-0" />
            <div className="flex flex-col gap-0.5">
              <span className="font-medium">{loadError.title}</span>
              <span>{loadError.message}</span>
              {loadError.hint && <span className="opacity-85">{loadError.hint}</span>}
            </div>
          </div>
        </div>
      )}

      {saveMessage && (
        <div className="note note--ok">
          <CheckCircle2 size={12} className="mt-0.5 shrink-0" />
          <span>{saveMessage}</span>
        </div>
      )}

      {loading ? (
        <div className="flex items-center gap-2 py-4 text-[0.75rem] text-warm-500">
          <RefreshCw size={13} className="spin" />
          <span>{t('prov.loadingMsg')}</span>
        </div>
      ) : (
        <>
          <div className="provider-card">
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-col gap-0.5">
                <div className="flex items-center gap-2">
                  <span className="text-[0.8rem] font-semibold text-warm-900">
                    {t('prov.akTitle')}
                  </span>
                  <span className="chip chip--ok">{t('prov.akBadge')}</span>
                </div>
                <span className="text-[length:var(--text-xs)] text-warm-500">
                  {t('prov.akDesc')}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <label className="flex cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-warm-600">
                  <input
                    type="checkbox"
                    className="checkbox"
                    checked={akshareEnabled}
                    onChange={(e) => setAkshareEnabled(e.target.checked)}
                  />
                  {t('prov.enableLabel')}
                </label>
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={testingId !== null}
                  onClick={() => void runProbe('akshare')}
                >
                  {testingId === 'akshare' ? (
                    <RefreshCw size={11} className="spin" />
                  ) : (
                    <PlugZap size={11} />
                  )}
                  {t('prov.testBtn')}
                </button>
              </div>
            </div>
            {renderProbeStatus('akshare')}
          </div>

          <div className="provider-card">
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-col gap-0.5">
                <div className="flex items-center gap-2">
                  <span className="text-[0.8rem] font-semibold text-warm-900">
                    {t('prov.yahooTitle')}
                  </span>
                  <span className="chip chip--ok">{t('prov.yahooBadge')}</span>
                </div>
                <span className="text-[length:var(--text-xs)] text-warm-500">
                  {t('prov.yahooDesc')}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <label className="flex cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-warm-600">
                  <input
                    type="checkbox"
                    className="checkbox"
                    checked={yahooEnabled}
                    onChange={(e) => setYahooEnabled(e.target.checked)}
                  />
                  {t('prov.enableLabel')}
                </label>
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={testingId !== null}
                  onClick={() => void runProbe('yahoo')}
                >
                  {testingId === 'yahoo' ? (
                    <RefreshCw size={11} className="spin" />
                  ) : (
                    <PlugZap size={11} />
                  )}
                  {t('prov.testBtn')}
                </button>
              </div>
            </div>
            <label className="field mt-2">
              <span className="eyebrow">{t('prov.yahooProxyLabel')}</span>
              <input
                type="text"
                className="input"
                value={yahooProxy}
                onChange={(e) => setYahooProxy(e.target.value)}
                placeholder="http://127.0.0.1:7890"
              />
            </label>
            {renderProbeStatus('yahoo')}
          </div>

          <div className="provider-card">
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-col gap-0.5">
                <div className="flex items-center gap-2">
                  <span className="text-[0.8rem] font-semibold text-warm-900">
                    {t('prov.tsTitle')}
                  </span>
                  <span className={'chip ' + (tushareConfigured ? 'chip--ok' : 'chip--quiet')}>
                    {tushareConfigured
                      ? t('prov.tsConfigured', { masked: tushareMasked ?? '****' })
                      : t('prov.tsUnconfigured')}
                  </span>
                </div>
                <span className="text-[length:var(--text-xs)] text-warm-500">
                  {t('prov.tsDesc')}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <label className="flex cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-warm-600">
                  <input
                    type="checkbox"
                    className="checkbox"
                    checked={tushareEnabled}
                    onChange={(e) => setTushareEnabled(e.target.checked)}
                  />
                  {t('prov.enableLabel')}
                </label>
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={testingId !== null}
                  onClick={() => void runProbe('tushare')}
                >
                  {testingId === 'tushare' ? (
                    <RefreshCw size={11} className="spin" />
                  ) : (
                    <PlugZap size={11} />
                  )}
                  {t('prov.testBtn')}
                </button>
              </div>
            </div>

            <div className="mt-2 flex items-center gap-2">
              <input
                type="password"
                className="input flex-1"
                autoComplete="new-password"
                value={tushareTokenInput}
                disabled={clearTushareToken}
                onChange={(e) => setTushareTokenInput(e.target.value)}
                placeholder={
                  clearTushareToken
                    ? t('prov.tsClearHint')
                    : tushareConfigured
                      ? t('prov.tsReplaceHint')
                      : t('prov.tsInputHint')
                }
              />
              {tushareConfigured && (
                <button
                  type="button"
                  className="btn btn--ghost shrink-0"
                  onClick={() => {
                    setClearTushareToken((v) => !v);
                    setTushareTokenInput('');
                  }}
                >
                  <Trash2 size={11} />
                  {clearTushareToken ? t('prov.undoClear') : t('prov.clearSavedKey')}
                </button>
              )}
            </div>
            {renderProbeStatus('tushare')}
          </div>

          <div className="provider-card">
            <div className="flex items-center justify-between gap-2">
              <div className="flex flex-col gap-0.5">
                <div className="flex items-center gap-2">
                  <span className="text-[0.8rem] font-semibold text-warm-900">
                    {t('prov.customTitle')}
                  </span>
                  <span className={'chip ' + (customConfigured ? 'chip--ok' : 'chip--quiet')}>
                    {customConfigured
                      ? t('prov.tsConfigured', { masked: customMasked ?? '****' })
                      : t('prov.customNoKey')}
                  </span>
                </div>
                <span className="text-[length:var(--text-xs)] text-warm-500">
                  {t('prov.customDesc')}
                </span>
              </div>
              <div className="flex items-center gap-2">
                <label className="flex cursor-pointer items-center gap-1.5 text-[length:var(--text-xs)] text-warm-600">
                  <input
                    type="checkbox"
                    className="checkbox"
                    checked={customEnabled}
                    onChange={(e) => setCustomEnabled(e.target.checked)}
                  />
                  {t('prov.enableLabel')}
                </label>
                <button
                  type="button"
                  className="btn btn--ghost"
                  disabled={testingId !== null}
                  onClick={() => void runProbe('custom')}
                >
                  {testingId === 'custom' ? (
                    <RefreshCw size={11} className="spin" />
                  ) : (
                    <PlugZap size={11} />
                  )}
                  {t('prov.testBtn')}
                </button>
              </div>
            </div>

            <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <input
                type="url"
                className="input"
                value={customBaseUrl}
                onChange={(e) => setCustomBaseUrl(e.target.value)}
                placeholder="https://api.example.com/v1"
              />
              <div className="flex items-center gap-1.5">
                <input
                  type="password"
                  className="input flex-1"
                  autoComplete="new-password"
                  value={customTokenInput}
                  disabled={clearCustomToken}
                  onChange={(e) => setCustomTokenInput(e.target.value)}
                  placeholder={
                    clearCustomToken
                      ? t('prov.customClearHint')
                      : customConfigured
                        ? t('prov.customReplaceHint')
                        : t('prov.customInputHint')
                  }
                />
                {customConfigured && (
                  <button
                    type="button"
                    className="btn btn--ghost shrink-0"
                    onClick={() => {
                      setClearCustomToken((v) => !v);
                      setCustomTokenInput('');
                    }}
                    title={clearCustomToken ? t('prov.undoClear') : t('prov.clearSavedKey')}
                  >
                    <Trash2 size={11} />
                  </button>
                )}
              </div>
            </div>
            <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
              <label className="field sm:col-span-2">
                <span className="eyebrow">{t('prov.customUrlTemplateLabel')}</span>
                <input
                  type="url"
                  className="input"
                  value={customUrlTemplate}
                  onChange={(e) => setCustomUrlTemplate(e.target.value)}
                  placeholder="https://api.example.com/bars?symbol={symbol}&start={start_date}&end={end_date}"
                />
              </label>
              <label className="field">
                <span className="eyebrow">{t('prov.customFormatLabel')}</span>
                <select
                  className="select"
                  value={customResponseFormat}
                  onChange={(e) =>
                    setCustomResponseFormat(e.target.value === 'csv' ? 'csv' : 'json')
                  }
                >
                  <option value="json">JSON</option>
                  <option value="csv">CSV</option>
                </select>
              </label>
              <label className="field">
                <span className="eyebrow">{t('prov.customDataPathLabel')}</span>
                <input
                  type="text"
                  className="input"
                  value={customDataPath}
                  onChange={(e) => setCustomDataPath(e.target.value)}
                  placeholder="data.items"
                />
              </label>
              <label className="field sm:col-span-2">
                <span className="eyebrow">{t('prov.customFieldMapLabel')}</span>
                <input
                  type="text"
                  className="input num"
                  value={customFieldMapText}
                  onChange={(e) => setCustomFieldMapText(e.target.value)}
                  placeholder='{"date":"t","open":"o","high":"h","low":"l","close":"c","volume":"v"}'
                />
              </label>
              <label className="field sm:col-span-2">
                <span className="eyebrow">
                  {t('prov.customHeadersLabel')}
                  {customHeaderKeys.length > 0 ? ` (${customHeaderKeys.join(', ')})` : ''}
                </span>
                <input
                  type="password"
                  className="input num"
                  autoComplete="new-password"
                  value={customHeadersInput}
                  onChange={(e) => setCustomHeadersInput(e.target.value)}
                  placeholder={t('prov.customHeadersHint')}
                />
              </label>
            </div>
            {renderProbeStatus('custom')}
          </div>

          <div className="provider-card" data-testid="provider-health-card">
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="flex flex-col gap-0.5">
                <div className="flex items-center gap-1.5">
                  <Activity size={13} className="text-warm-500" />
                  <span className="text-[0.8rem] font-semibold text-warm-900">
                    {t('prov.healthTitle')}
                  </span>
                </div>
                <span className="text-[length:var(--text-xs)] text-warm-500">
                  {t('prov.healthDesc')}
                </span>
              </div>
              <button
                type="button"
                className="btn btn--ghost h-[1.6rem] px-2 text-[length:var(--text-xs)]"
                onClick={() => void loadHealth()}
              >
                <RefreshCw size={11} />
                {t('prov.testBtn')}
              </button>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {healthItems.map((h) => {
                const chipClass =
                  h.circuit_state === 'open'
                    ? 'chip chip--danger'
                    : h.circuit_state === 'half_open'
                      ? 'chip chip--warn'
                      : 'chip chip--ok';
                const stateText =
                  h.circuit_state === 'open'
                    ? t('prov.circuitOpen')
                    : h.circuit_state === 'half_open'
                      ? t('prov.circuitHalfOpen')
                      : t('prov.circuitClosed');
                return (
                  <div
                    key={h.provider_id}
                    className="flex flex-col gap-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-soft)] px-2.5 py-2"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-1.5">
                        <span className="text-[length:var(--text-xs)] font-semibold uppercase text-[var(--ink)]">
                          {h.provider_id}
                        </span>
                        <span className={chipClass}>{stateText}</span>
                      </div>
                      {h.circuit_state !== 'closed' && (
                        <button
                          type="button"
                          className="btn btn--ghost h-[1.4rem] px-2 text-[length:var(--text-xs)]"
                          disabled={resettingProvider === h.provider_id}
                          onClick={async () => {
                            setResettingProvider(h.provider_id);
                            try {
                              await resetProviderCircuit(h.provider_id);
                              await loadHealth();
                              emitToast({
                                variant: 'success',
                                message: t('prov.circuitResetToast', { provider: h.provider_id }),
                              });
                            } catch (err) {
                              setLoadError(parseApiError(err, locale));
                            } finally {
                              setResettingProvider(null);
                            }
                          }}
                        >
                          {t('prov.resetCircuitBtn')}
                        </button>
                      )}
                    </div>
                    <div className="num flex flex-wrap items-center gap-x-3 gap-y-0.5 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                      <span>
                        {t('prov.successRateLabel')}: {h.success_rate_pct.toFixed(1)}%
                      </span>
                      <span>
                        {t('prov.latencyLabel')}: {h.avg_latency_ms.toFixed(0)}ms
                      </span>
                      {h.cooldown_remaining_seconds > 0 && (
                        <span>
                          {t('prov.cooldownRemaining', {
                            sec: Math.ceil(h.cooldown_remaining_seconds),
                          })}
                        </span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="provider-card" data-testid="provider-routing-card">
            <div className="mb-2 flex items-center justify-between gap-2">
              <div className="flex flex-col gap-0.5">
                <span className="text-[0.8rem] font-semibold text-warm-900">
                  {t('prov.routingTitle')}
                </span>
                <span className="text-[length:var(--text-xs)] text-warm-500">
                  {t('prov.routingDesc')}
                </span>
              </div>
              <button
                type="button"
                className="btn btn--primary h-[1.65rem] shrink-0 px-2.5 text-[length:var(--text-xs)]"
                disabled={routingBusy || Object.keys(marketRouting).length === 0}
                onClick={async () => {
                  setRoutingBusy(true);
                  try {
                    const res = await updateProvidersRouting(marketRouting);
                    setMarketRouting(res.market_routing);
                    emitToast({ variant: 'success', message: t('prov.routingSavedToast') });
                  } catch (err) {
                    setLoadError(parseApiError(err, locale));
                  } finally {
                    setRoutingBusy(false);
                  }
                }}
              >
                {t('prov.routingSaveBtn')}
              </button>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
              {(['CN', 'US', 'HK', 'TW', 'JP', 'KR'] as const).map((mkt) => {
                const order = marketRouting[mkt] ?? [];
                const moveItem = (idx: number, delta: -1 | 1) => {
                  const nextIdx = idx + delta;
                  if (nextIdx < 0 || nextIdx >= order.length) return;
                  const copy = [...order];
                  [copy[idx], copy[nextIdx]] = [copy[nextIdx], copy[idx]];
                  setMarketRouting((prev) => ({ ...prev, [mkt]: copy }));
                };
                return (
                  <div
                    key={mkt}
                    className="rounded-lg border border-[var(--line)] bg-[var(--surface-soft)] p-2"
                  >
                    <div className="eyebrow mb-1.5 font-semibold">{mkt}</div>
                    <ol className="flex flex-col gap-1">
                      {order.map((pid, idx) => (
                        <li
                          key={`${mkt}-${pid}`}
                          className="flex items-center justify-between gap-1 rounded border border-[var(--line)] bg-[var(--surface-elevated)] px-2 py-1 text-[length:var(--text-xs)]"
                        >
                          <span className="num font-medium">
                            {idx + 1}. {pid}
                          </span>
                          <div className="flex items-center gap-0.5">
                            <button
                              type="button"
                              className="icon-btn h-5 w-5"
                              disabled={idx === 0}
                              aria-label={t('prov.moveUpAria', { provider: pid })}
                              onClick={() => moveItem(idx, -1)}
                            >
                              <ArrowUp size={11} />
                            </button>
                            <button
                              type="button"
                              className="icon-btn h-5 w-5"
                              disabled={idx === order.length - 1}
                              aria-label={t('prov.moveDownAria', { provider: pid })}
                              onClick={() => moveItem(idx, 1)}
                            >
                              <ArrowDown size={11} />
                            </button>
                          </div>
                        </li>
                      ))}
                    </ol>
                  </div>
                );
              })}
            </div>
          </div>

          <div className="provider-card">
            <div className="mb-2 flex items-center gap-1.5">
              <Shield size={12} className="text-warm-500" />
              <span className="text-[0.76rem] font-semibold text-warm-900">
                {t('prov.netTitle')}
              </span>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              <label className="field">
                <span className="eyebrow">{t('prov.httpProxyLabel')}</span>
                <input
                  type="text"
                  className="input"
                  value={httpProxy}
                  onChange={(e) => setHttpProxy(e.target.value)}
                  placeholder="http://127.0.0.1:7890"
                />
              </label>
              <label className="field">
                <span className="eyebrow">{t('prov.httpsProxyLabel')}</span>
                <input
                  type="text"
                  className="input"
                  value={httpsProxy}
                  onChange={(e) => setHttpsProxy(e.target.value)}
                  placeholder="http://127.0.0.1:7890"
                />
              </label>
            </div>
            <label className="field mt-2">
              <span className="eyebrow">{t('prov.caBundleLabel')}</span>
              <input
                type="text"
                className="input"
                value={caBundlePath}
                onChange={(e) => setCaBundlePath(e.target.value)}
                placeholder={t('prov.caBundlePlaceholder')}
              />
            </label>
          </div>
        </>
      )}
    </>
  );

  if (mode === 'modal') {
    return (
      <form className="flex min-h-0 flex-1 flex-col overflow-hidden" onSubmit={saveSettings}>
        <div className="dialog__body">{bodyContent}</div>
        <div className="dialog__foot">
          {onCancel && (
            <button type="button" className="btn btn--quiet" onClick={onCancel} disabled={saving}>
              {t('prov.closeBtn')}
            </button>
          )}
          <button type="submit" className="btn btn--primary" disabled={loading || saving}>
            {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
            {saving ? t('prov.savingBtn') : t('prov.saveBtn')}
          </button>
        </div>
      </form>
    );
  }

  return (
    <form className="flex flex-col gap-2" data-testid="provider-settings-form-page" onSubmit={saveSettings}>
      {bodyContent}
      {isDirty ? (
        <div className="settings-dirty-bar" data-testid="providers-dirty-bar">
          <span className="text-[length:var(--text-xs)] font-semibold text-[var(--warn-ink)]">
            {t('settings.dirtyBanner')}
          </span>
          <div className="flex items-center gap-2">
            <button
              type="button"
              className="btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]"
              onClick={handleReset}
              disabled={saving}
              data-testid="providers-page-reset-btn"
            >
              <RotateCcw size={12} />
              <span>{t('settings.dirtyResetBtn')}</span>
            </button>
            <button
              type="submit"
              data-testid="providers-page-save-btn"
              className="btn btn--primary h-8 px-4 text-[length:var(--text-xs)]"
              disabled={loading || saving}
            >
              {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
              <span>{saving ? t('prov.savingBtn') : t('prov.saveBtn')}</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="flex items-center justify-end border-t border-[var(--line)] pt-2.5 pb-1">
          <button
            type="submit"
            data-testid="providers-page-save-btn"
            className="btn btn--primary h-9 px-4 text-[length:var(--text-xs)]"
            disabled={loading || saving}
          >
            {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
            <span>{saving ? t('prov.savingBtn') : t('prov.saveBtn')}</span>
          </button>
        </div>
      )}
    </form>
  );
};
