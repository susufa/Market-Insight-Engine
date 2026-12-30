import React, { useState } from 'react';
import { Copy, Play, ShieldAlert, ShieldCheck, ShieldOff } from 'lucide-react';
import { disableCustomPlugin, selfTestCustomPlugin, trustCustomPlugin } from '../api';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError } from '../lib/errorMessages';
import type { CustomPluginRecord } from '../types';

export interface PluginSandboxListProps {
  plugins: CustomPluginRecord[];
  onRefresh: () => void | Promise<void>;
}

/**
 * Isolated subprocess plugin sandbox & SHA-256 trust control strip (`v0.9.10`),
 * mounted inside `ModelTrainingModal` (keeps `App.tsx` untouched at 376 lines).
 */
export const PluginSandboxList: React.FC<PluginSandboxListProps> = ({
  plugins,
  onRefresh,
}) => {
  const { locale, t } = useI18n();
  const [busyId, setBusyId] = useState<string | null>(null);
  const [testNote, setTestNote] = useState<Record<string, string>>({});

  if (plugins.length === 0) return null;

  const badgeFor = (status?: string) => {
    if (status === 'trusted') return { cls: 'chip chip--ok', label: t('plugin.trustTrusted') };
    if (status === 'tampered') return { cls: 'chip chip--danger', label: t('plugin.trustTampered') };
    if (status === 'disabled') return { cls: 'chip chip--quiet', label: t('plugin.trustDisabled') };
    return { cls: 'chip chip--warn', label: t('plugin.trustUntrusted') };
  };

  const handleTrust = async (id: string) => {
    setBusyId(id);
    try {
      await trustCustomPlugin(id);
      emitToast({ variant: 'success', message: t('plugin.trustedToast', { id }) });
      await onRefresh();
    } catch (err) {
      emitToast({ variant: 'error', message: parseApiError(err, locale).message });
    } finally {
      setBusyId(null);
    }
  };

  const handleDisable = async (id: string) => {
    setBusyId(id);
    try {
      await disableCustomPlugin(id);
      emitToast({ variant: 'info', message: t('plugin.disabledToast', { id }) });
      await onRefresh();
    } catch (err) {
      emitToast({ variant: 'error', message: parseApiError(err, locale).message });
    } finally {
      setBusyId(null);
    }
  };

  const handleSelfTest = async (id: string) => {
    setBusyId(id);
    try {
      const res = await selfTestCustomPlugin(id, 5);
      if (res.ok) {
        const msg = t('plugin.selfTestOk', { ms: res.elapsed_ms.toFixed(0) });
        setTestNote((prev) => ({ ...prev, [id]: msg }));
        emitToast({ variant: 'success', message: msg });
      } else {
        const msg = t('plugin.selfTestFail', { msg: res.error ?? res.error_code ?? 'error' });
        setTestNote((prev) => ({ ...prev, [id]: msg }));
        emitToast({ variant: 'error', message: msg });
      }
    } catch (err) {
      emitToast({ variant: 'error', message: parseApiError(err, locale).message });
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div
      className="mt-2 flex flex-col gap-1.5 rounded-lg border border-[var(--line)] bg-[var(--surface-soft)] p-2.5"
      data-testid="plugin-sandbox-section"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <span className="eyebrow flex items-center gap-1.5">
          <ShieldCheck size={11} style={{ color: 'var(--accent)' }} />
          {t('plugin.sandboxTitle')}
        </span>
        <span className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">
          {t('plugin.sandboxHint')}
        </span>
      </div>
      <div className="flex flex-col gap-1.5">
        {plugins.map((plg) => {
          const badge = badgeFor(plg.trust_status);
          const shortSha = plg.sha256 ? `${plg.sha256.slice(0, 12)}…` : '—';
          const isBusy = busyId === plg.plugin_id;
          return (
            <div
              key={`sbx-${plg.plugin_id}`}
              className="flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1.5 text-[length:var(--text-xs)]"
              data-testid={`plugin-sandbox-row-${plg.plugin_id}`}
            >
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
                <span className="font-semibold text-[var(--ink)]">{plg.plugin_id}</span>
                <span className={badge.cls}>
                  {plg.trust_status === 'tampered' && <ShieldAlert size={10} />}
                  {badge.label}
                </span>
                <button
                  type="button"
                  className="num inline-flex items-center gap-1 text-[var(--ink-faint)] hover:text-[var(--ink)]"
                  aria-label={t('plugin.copyShaAria')}
                  onClick={() => {
                    if (plg.sha256 && navigator.clipboard) {
                      void navigator.clipboard.writeText(plg.sha256);
                    }
                  }}
                >
                  <span>{shortSha}</span>
                  <Copy size={10} />
                </button>
                {testNote[plg.plugin_id] && (
                  <span className="text-[var(--ink-muted)]">{testNote[plg.plugin_id]}</span>
                )}
              </div>
              <div className="flex shrink-0 items-center gap-1.5">
                <button
                  type="button"
                  className="btn btn--primary h-6 px-2 text-[length:var(--text-xs)]"
                  disabled={isBusy}
                  onClick={() => void handleTrust(plg.plugin_id)}
                >
                  {t('plugin.trustBtn')}
                </button>
                <button
                  type="button"
                  className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                  disabled={isBusy}
                  onClick={() => void handleSelfTest(plg.plugin_id)}
                >
                  <Play size={10} />
                  {t('plugin.selfTestBtn')}
                </button>
                <button
                  type="button"
                  className="btn btn--ghost h-6 px-2 text-[length:var(--text-xs)]"
                  disabled={isBusy}
                  onClick={() => void handleDisable(plg.plugin_id)}
                >
                  <ShieldOff size={10} />
                  {t('plugin.disableBtn')}
                </button>
              </div>
            </div>
          );
        })}
      </div>
    </div>
  );
};
