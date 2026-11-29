import React, { useCallback, useEffect, useState } from 'react';
import {
  X,
  KeyRound,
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

interface ProviderSettingsDialogProps {
  isOpen: boolean;
  onClose: () => void;
  hasApiToken: boolean;
  onOpenAuth: () => void;
  onConfigSaved?: (view: ProviderConfigPublicView) => void;
}

type ProviderId = 'akshare' | 'tushare' | 'custom';

export const ProviderSettingsDialog: React.FC<ProviderSettingsDialogProps> = ({
  isOpen,
  onClose,
  hasApiToken,
  onOpenAuth,
  onConfigSaved,
}) => {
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
    if (!hasApiToken) {
      setLoadError(parseApiError({ code: 'AUTH_REQUIRED', detail: '' }));
      return;
    }
    setLoading(true);
    setLoadError(null);
    try {
      const view = await fetchProviderConfig();
      applyPublicView(view);
    } catch (err) {
      setLoadError(parseApiError(err));
    } finally {
      setLoading(false);
    }
  }, [applyPublicView, hasApiToken]);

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
    if (!hasApiToken) {
      onOpenAuth();
      return;
    }
    setSaving(true);
    setLoadError(null);
    setSaveMessage(null);
    try {
      const updated = await updateProviderConfig({
        akshare: { enabled: akshareEnabled },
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
      setSaveMessage('配置已安全保存至后端受限文件（前端零明文驻留）。');
      onConfigSaved?.(updated);
    } catch (err) {
      setLoadError(parseApiError(err));
    } finally {
      setSaving(false);
    }
  };

  const runProbe = async (providerId: ProviderId) => {
    if (!hasApiToken) {
      onOpenAuth();
      return;
    }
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
      setLoadError(parseApiError(err));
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
            连通正常
            {res.latency_ms !== null && res.latency_ms !== undefined
              ? ` · 耗时 ${res.latency_ms.toFixed(0)} ms`
              : ''}
          </span>
        </div>
      );
    }
    const friendly = parseApiError({
      code: res.error_code || 'DATA_SOURCE_UNAVAILABLE',
      detail: res.detail,
    });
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
            <span className="eyebrow">DATA PROVIDERS · 数据源与安全网络配置</span>
            <h2 id="provider-settings-title" className="display text-[1.05rem] text-warm-900">
              外部行情数据源设置
            </h2>
          </div>
          <button type="button" className="icon-btn" onClick={handleClose} aria-label="关闭">
            <X size={14} />
          </button>
        </div>

        <div className="dialog__body">
          {!hasApiToken && (
            <div className="note note--warn justify-between gap-3">
              <div className="flex items-start gap-2">
                <KeyRound size={13} className="mt-0.5 shrink-0" />
                <div className="flex flex-col gap-0.5">
                  <span className="font-medium">管理数据源密钥需要先完成本地 API 认证</span>
                  <span>为防凭据泄漏，数据源配置与连通测试仅对已携带有效 Bearer Token 的会话开放。</span>
                </div>
              </div>
              <button
                type="button"
                className="btn btn--primary shrink-0"
                onClick={() => {
                  handleClose();
                  onOpenAuth();
                }}
              >
                去配置 API Token
              </button>
            </div>
          )}

          {loadError && hasApiToken && (
            <div className="note note--warn justify-between gap-2">
              <div className="flex items-start gap-2">
                <TriangleAlert size={13} className="mt-0.5 shrink-0" />
                <div className="flex flex-col gap-0.5">
                  <span className="font-medium">{loadError.title}</span>
                  <span>{loadError.message}</span>
                  {loadError.hint && <span className="opacity-85">{loadError.hint}</span>}
                </div>
              </div>
              {loadError.actionKind === 'open_auth' && (
                <button
                  type="button"
                  className="btn btn--primary shrink-0"
                  onClick={() => {
                    handleClose();
                    onOpenAuth();
                  }}
                >
                  {loadError.actionLabel ?? '配置 Token'}
                </button>
              )}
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
              <span>正在从本地受保护存储读取脱敏配置…</span>
            </div>
          ) : (
            <>
              {/* 1. AKShare */}
              <div className="provider-card">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-col gap-0.5">
                    <div className="flex items-center gap-2">
                      <span className="text-[0.8rem] font-semibold text-warm-900">
                        AKShare（默认主源）
                      </span>
                      <span className="chip chip--ok">免 Key 直连</span>
                    </div>
                    <span className="text-[0.68rem] text-warm-500">
                      提供 A 股真实日线历史行情、指数与复权参考源。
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
                      启用
                    </label>
                    <button
                      type="button"
                      className="btn btn--ghost"
                      disabled={!hasApiToken || testingId !== null}
                      onClick={() => void runProbe('akshare')}
                    >
                      {testingId === 'akshare' ? (
                        <RefreshCw size={11} className="spin" />
                      ) : (
                        <PlugZap size={11} />
                      )}
                      测试连接
                    </button>
                  </div>
                </div>
                {renderProbeStatus('akshare')}
              </div>

              {/* 2. Tushare */}
              <div className="provider-card">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-col gap-0.5">
                    <div className="flex items-center gap-2">
                      <span className="text-[0.8rem] font-semibold text-warm-900">
                        Tushare Pro（预留扩展）
                      </span>
                      <span className={'chip ' + (tushareConfigured ? 'chip--ok' : 'chip--quiet')}>
                        {tushareConfigured
                          ? `已配置：${tushareMasked ?? '****'}`
                          : '未配置密钥'}
                      </span>
                    </div>
                    <span className="text-[0.68rem] text-warm-500">
                      密钥仅保存在服务端受限目录，前端留空提交将保留现有密钥。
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
                      启用
                    </label>
                    <button
                      type="button"
                      className="btn btn--ghost"
                      disabled={!hasApiToken || testingId !== null}
                      onClick={() => void runProbe('tushare')}
                    >
                      {testingId === 'tushare' ? (
                        <RefreshCw size={11} className="spin" />
                      ) : (
                        <PlugZap size={11} />
                      )}
                      测试连接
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
                        ? '保存后将清空已存 Tushare Token'
                        : tushareConfigured
                          ? '输入新 Token 以替换（留空则保留现有密钥）'
                          : '输入 Tushare API Token'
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
                      {clearTushareToken ? '撤销清空' : '清除已存密钥'}
                    </button>
                  )}
                </div>
                {renderProbeStatus('tushare')}
              </div>

              {/* 3. Custom HTTPS provider */}
              <div className="provider-card">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex flex-col gap-0.5">
                    <div className="flex items-center gap-2">
                      <span className="text-[0.8rem] font-semibold text-warm-900">
                        自定义 HTTPS 数据源（预留）
                      </span>
                      <span className={'chip ' + (customConfigured ? 'chip--ok' : 'chip--quiet')}>
                        {customConfigured
                          ? `已配置：${customMasked ?? '****'}`
                          : '无独立密钥'}
                      </span>
                    </div>
                    <span className="text-[0.68rem] text-warm-500">
                      受严格 SSRF 防护：仅允许公网 HTTPS 地址，自动拦截内网 IP 与重定向。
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
                      启用
                    </label>
                    <button
                      type="button"
                      className="btn btn--ghost"
                      disabled={!hasApiToken || testingId !== null}
                      onClick={() => void runProbe('custom')}
                    >
                      {testingId === 'custom' ? (
                        <RefreshCw size={11} className="spin" />
                      ) : (
                        <PlugZap size={11} />
                      )}
                      测试连接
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
                          ? '保存后将清空密钥'
                          : customConfigured
                            ? '新 Bearer Token（留空保留）'
                            : '可选 Bearer Token'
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
                        title={clearCustomToken ? '撤销清空' : '清除已存密钥'}
                      >
                        <Trash2 size={11} />
                      </button>
                    )}
                  </div>
                </div>
                {renderProbeStatus('custom')}
              </div>

              {/* 4. Network & Custom CA */}
              <div className="provider-card">
                <div className="mb-2 flex items-center gap-1.5">
                  <Shield size={12} className="text-warm-500" />
                  <span className="text-[0.76rem] font-semibold text-warm-900">
                    网络代理与自定义 CA 证书路径
                  </span>
                </div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                  <label className="field">
                    <span className="eyebrow">HTTP 代理（可选）</span>
                    <input
                      type="text"
                      className="input"
                      value={httpProxy}
                      onChange={(e) => setHttpProxy(e.target.value)}
                      placeholder="http://127.0.0.1:7890"
                    />
                  </label>
                  <label className="field">
                    <span className="eyebrow">HTTPS 代理（可选）</span>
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
                  <span className="eyebrow">自定义 CA 根证书文件（.pem / .crt / .cer）</span>
                  <input
                    type="text"
                    className="input"
                    value={caBundlePath}
                    onChange={(e) => setCaBundlePath(e.target.value)}
                    placeholder="例如 D:\certs\corp-ca.pem（留空使用系统默认）"
                  />
                </label>
              </div>
            </>
          )}
        </div>

        <div className="dialog__foot">
          <button type="button" className="btn btn--quiet" onClick={handleClose} disabled={saving}>
            关闭
          </button>
          <button
            type="submit"
            className="btn btn--primary"
            disabled={!hasApiToken || loading || saving}
          >
            {saving ? <RefreshCw size={12} className="spin" /> : <Save size={12} />}
            {saving ? '保存中…' : '保存配置'}
          </button>
        </div>
      </form>
    </div>
  );
};
