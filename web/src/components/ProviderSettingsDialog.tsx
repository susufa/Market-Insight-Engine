import React, { useCallback, useEffect, useState } from 'react';
import {
  X,
  PlugZap,
  CheckCircle2,
  XCircle,
  TriangleAlert,
  RefreshCw,
  Shield,
  Trash2,
  Save,
} from 'lucide-react';
import { fetchProviderConfig, testProviderConnection, updateProviderConfig } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type { ProviderConfigPublicView, ProviderTestResult } from '../types';
import { useI18n } from '../i18n/I18nContext';

interface ProviderSettingsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onConfigSaved?: (view: ProviderConfigPublicView) => void;
}

type ProviderId = 'akshare' | 'yahoo' | 'tushare' | 'custom';

export const ProviderSettingsDialog: React.FC<ProviderSettingsDialogProps> = ({
  isOpen,
  onClose,
  onConfigSaved,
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
  const [customConfigured, setCustomConfigured] = useState(false);
  const [customMasked, setCustomMasked] = useState<string | null>(null);
  const [customTokenInput, setCustomTokenInput] = useState('');
  const [clearCustomToken, setClearCustomToken] = useState(false);

  const [httpProxy, setHttpProxy] = useState('');
  const [httpsProxy, setHttpsProxy] = useState('');
  const [caBundlePath, setCaBundlePath] = useState('');

  const applyPublicView = useCallback((view: ProviderConfigPublicView) => {
    setAkshareEnabled(view.akshare.enabled);
    setYahooEnabled(view.yahoo?.enabled ?? true);
    setYahooProxy(view.yahoo?.proxy_url ?? '');
    setTushareEnabled(view.tushare.enabled);
    setTushareConfigured(view.tushare.token_configured);
    setTushareMasked(view.tushare.token_masked ?? null);
    setCustomEnabled(view.custom.enabled);
    setCustomBaseUrl(view.custom.base_url ?? '');
    setCustomConfigured(view.custom.token_configured);
    setCustomMasked(view.custom.token_masked ?? null);
    setHttpProxy(view.network.http_proxy ?? '');
    setHttpsProxy(view.network.https_proxy ?? '');
    setCaBundlePath(view.network.ca_bundle_path ?? '');
  }, []);

  const clearVolatileInputs = useCallback(() => {
    setTushareTokenInput('');
    setCustomTokenInput('');
    setClearTushareToken(false);
    setClearCustomToken(false);
  }, []);

  const handleClose = useCallback(() => {
    clearVolatileInputs();
    onClose();
  }, [clearVolatileInputs, onClose]);

  useModalBehavior(isOpen, handleClose);

  const loadConfig = useCallback(async () => {
    setLoading(true);
    setLoadError(null);
    try {
      const view = await fetchProviderConfig();
      applyPublicView(view);
    } catch (err) {
      setLoadError(parseApiError(err, locale));
    } finally {
      setLoading(false);
    }
  }, [applyPublicView, locale]);

  useEffect(() => {
    if (!isOpen) {
      clearVolatileInputs();
      setProbeResults({});
      setSaveMessage(null);
      return;
    }
    void loadConfig();
  }, [isOpen, loadConfig, clearVolatileInputs]);

  if (!isOpen) return null;

  const saveSettings = async (event: React.FormEvent) => {
    event.preventDefault();
    setSaving(true);
    setLoadError(null);
    setSaveMessage(null);
    try {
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
      setSaveMessage(t('prov.saveOk'));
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

  return (
    <div
      className="scrim"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) handleClose();
      }}
    >
      <form
        className="dialog dialog--wide"
        role="dialog"
        aria-modal="true"
        aria-labelledby="provider-settings-title"
        onSubmit={saveSettings}
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="dialog__head">
          <div className="flex flex-col gap-1">
            <span className="eyebrow">{t('prov.eyebrow')}</span>
            <h2 id="provider-settings-title" className="display text-[1.05rem] text-warm-900">
              {t('prov.title')}
            </h2>
          </div>
          <button type="button" className="icon-btn" onClick={handleClose} aria-label={t('prov.closeAria')}>
            <X size={14} />
          </button>
        </div>

        <div className="dialog__body">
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
                    <span className="text-[0.68rem] text-warm-500">
                      {t('prov.akDesc')}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <label className="flex cursor-pointer items-center gap-1.5 text-[0.7rem] text-warm-600">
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
                    <span className="text-[0.68rem] text-warm-500">
                      {t('prov.yahooDesc')}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <label className="flex cursor-pointer items-center gap-1.5 text-[0.7rem] text-warm-600">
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
                    <span className="text-[0.68rem] text-warm-500">
                      {t('prov.tsDesc')}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <label className="flex cursor-pointer items-center gap-1.5 text-[0.7rem] text-warm-600">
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
                    <span className="text-[0.68rem] text-warm-500">
                      {t('prov.customDesc')}
                    </span>
                  </div>
                  <div className="flex items-center gap-2">
                    <label className="flex cursor-pointer items-center gap-1.5 text-[0.7rem] text-warm-600">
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
                {renderProbeStatus('custom')}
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
        </div>

        <div className="dialog__foot">
          <button type="button" className="btn btn--quiet" onClick={handleClose} disabled={saving}>
            {t('prov.closeBtn')}
          </button>
          <button
            type="submit"
            className="btn btn--primary"
            disabled={loading || saving}
          >
            {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
            {saving ? t('prov.savingBtn') : t('prov.saveBtn')}
          </button>
        </div>
      </form>
    </div>
  );
};
