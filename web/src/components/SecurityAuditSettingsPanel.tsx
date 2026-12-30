import React, { useCallback, useEffect, useState } from 'react';
import {
  Download,
  KeyRound,
  Lock,
  LockOpen,
  RefreshCw,
  ShieldCheck,
  ShieldOff,
} from 'lucide-react';
import {
  exportAuditLogs,
  fetchAuditLogs,
  fetchSecurityStatus,
  toggleReadOnlyMode,
  updateSecurityPin,
} from '../api';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError } from '../lib/errorMessages';
import type { AuditLogItem, SecurityStatusResponse } from '../types';

/**
 * Settings Center -> Security & Audit tab (`v0.9.10`).
 * Uses strictly authentic matte tokens from `index.css` (zero blur effects).
 */
export const SecurityAuditSettingsPanel: React.FC = () => {
  const { locale, t } = useI18n();
  const [status, setStatus] = useState<SecurityStatusResponse | null>(null);
  const [auditItems, setAuditItems] = useState<AuditLogItem[]>([]);
  const [auditTotal, setAuditTotal] = useState(0);
  const [actionFilter, setActionFilter] = useState('');
  const [statusFilter, setStatusFilter] = useState('');
  const [pinForToggle, setPinForToggle] = useState('');
  const [currentPin, setCurrentPin] = useState('');
  const [newPin, setNewPin] = useState('');
  const [busy, setBusy] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setErrorText(null);
    try {
      const [sec, logs] = await Promise.all([
        fetchSecurityStatus(),
        fetchAuditLogs({
          action: actionFilter.trim() || undefined,
          status: statusFilter || undefined,
          limit: 50,
          offset: 0,
        }),
      ]);
      setStatus(sec);
      setAuditItems(logs.items);
      setAuditTotal(logs.total);
    } catch (err) {
      setErrorText(parseApiError(err, locale).message);
    }
  }, [actionFilter, statusFilter, locale]);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleToggleReadOnly = async () => {
    if (!status) return;
    setBusy(true);
    setErrorText(null);
    try {
      const nextEnabled = !status.read_only_mode;
      const updated = await toggleReadOnlyMode({
        enabled: nextEnabled,
        pin: !nextEnabled && status.pin_enabled ? pinForToggle.trim() : undefined,
      });
      setStatus(updated);
      setPinForToggle('');
      emitToast({
        variant: nextEnabled ? 'warning' : 'success',
        message: nextEnabled ? t('sec.readOnlyToastOn') : t('sec.readOnlyToastOff'),
      });
      void loadAll();
    } catch (err) {
      setErrorText(parseApiError(err, locale).message);
    } finally {
      setBusy(false);
    }
  };

  const handleSavePin = async (clear: boolean) => {
    setBusy(true);
    setErrorText(null);
    try {
      const res = await updateSecurityPin({
        current_pin: status?.pin_enabled ? currentPin.trim() : undefined,
        new_pin: clear ? '' : newPin.trim(),
      });
      setStatus((prev) => (prev ? { ...prev, pin_enabled: res.pin_enabled } : prev));
      setCurrentPin('');
      setNewPin('');
      emitToast({ variant: 'success', message: t('sec.pinUpdatedToast') });
      void loadAll();
    } catch (err) {
      setErrorText(parseApiError(err, locale).message);
    } finally {
      setBusy(false);
    }
  };

  const handleExport = async (fmt: 'csv' | 'json') => {
    setErrorText(null);
    try {
      const blob = await exportAuditLogs(fmt);
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `audit_logs.${fmt}`;
      a.click();
      URL.revokeObjectURL(url);
    } catch (err) {
      setErrorText(parseApiError(err, locale).message);
    }
  };

  return (
    <div className="flex flex-col gap-3.5" data-testid="security-audit-panel">
      {errorText && (
        <div className="rounded-lg border border-[var(--danger-ink)] bg-[var(--surface-soft)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--danger-ink)]">
          {errorText}
        </div>
      )}

      {/* Secret Vault Status */}
      <div className="moss-card gap-3 p-4" data-testid="security-vault-card">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
          <div className="flex items-center gap-2">
            <ShieldCheck size={15} style={{ color: 'var(--accent)' }} />
            <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
              {t('sec.vaultTitle')}
            </span>
            {status && (
              <span className="chip chip--info">
                {status.vault.backend}
              </span>
            )}
          </div>
          <button
            type="button"
            className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
            onClick={() => void loadAll()}
          >
            <RefreshCw size={11} />
          </button>
        </div>
        <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">{t('sec.vaultDesc')}</p>
        <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
          <div className="provider-card">
            <span className="eyebrow">{t('sec.vaultBackendLabel')}</span>
            <div className="mt-1 text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
              {status?.vault.backend ?? '—'}
            </div>
          </div>
          <div className="provider-card">
            <span className="eyebrow">{t('sec.vaultCountLabel')}</span>
            <div className="num mt-1 text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
              {status?.vault.entry_count ?? 0}
            </div>
          </div>
          <div className="provider-card flex flex-col gap-1.5">
            <span className="eyebrow">{t('sec.vaultStatusLabel')}</span>
            <div>
              <span className={status?.vault.migrated ? 'chip chip--ok' : 'chip chip--quiet'}>
                {status?.vault.migrated ? t('sec.vaultMigrated') : 'v1'}
              </span>
            </div>
          </div>
        </div>
      </div>

      {/* Read-Only Mode & Local PIN Lock */}
      <div className="grid grid-cols-1 gap-3.5 lg:grid-cols-2">
        <div className="moss-card gap-3 p-4" data-testid="security-readonly-card">
          <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-2">
            <div className="flex items-center gap-2">
              {status?.read_only_mode ? (
                <Lock size={14} style={{ color: 'var(--warn-ink)' }} />
              ) : (
                <LockOpen size={14} style={{ color: 'var(--ok-ink)' }} />
              )}
              <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                {t('sec.readOnlyTitle')}
              </span>
            </div>
            <span className={status?.read_only_mode ? 'chip chip--warn' : 'chip chip--ok'}>
              {status?.read_only_mode ? t('sec.readOnlyActive') : t('sec.readOnlyInactive')}
            </span>
          </div>
          <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('sec.readOnlyDesc')}
          </p>
          {status?.read_only_mode && status?.pin_enabled && (
            <input
              type="password"
              className="input"
              placeholder={t('sec.pinCurrentPlaceholder')}
              value={pinForToggle}
              onChange={(e) => setPinForToggle(e.target.value)}
            />
          )}
          <div className="flex items-center justify-end">
            <button
              type="button"
              className={status?.read_only_mode ? 'btn btn--primary' : 'btn btn--ghost'}
              data-testid="toggle-readonly-btn"
              disabled={busy}
              onClick={() => void handleToggleReadOnly()}
            >
              {status?.read_only_mode ? (
                <>
                  <LockOpen size={12} />
                  <span>{t('sec.readOnlyDisableBtn')}</span>
                </>
              ) : (
                <>
                  <ShieldOff size={12} />
                  <span>{t('sec.readOnlyEnableBtn')}</span>
                </>
              )}
            </button>
          </div>
        </div>

        <div className="moss-card gap-3 p-4" data-testid="security-pin-card">
          <div className="flex items-center justify-between gap-2 border-b border-[var(--line)] pb-2">
            <div className="flex items-center gap-2">
              <KeyRound size={14} style={{ color: 'var(--accent)' }} />
              <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                {t('sec.pinTitle')}
              </span>
            </div>
            <span className={status?.pin_enabled ? 'chip chip--ok' : 'chip chip--quiet'}>
              {status?.pin_enabled ? t('sec.pinEnabled') : t('sec.pinDisabled')}
            </span>
          </div>
          <div className="flex flex-col gap-2">
            {status?.pin_enabled && (
              <input
                type="password"
                className="input"
                placeholder={t('sec.pinCurrentPlaceholder')}
                value={currentPin}
                onChange={(e) => setCurrentPin(e.target.value)}
              />
            )}
            <input
              type="password"
              className="input"
              placeholder={t('sec.pinNewPlaceholder')}
              value={newPin}
              onChange={(e) => setNewPin(e.target.value)}
            />
          </div>
          <div className="flex items-center justify-end gap-2">
            {status?.pin_enabled && (
              <button
                type="button"
                className="btn btn--ghost"
                disabled={busy}
                onClick={() => void handleSavePin(true)}
              >
                {t('sec.pinClearBtn')}
              </button>
            )}
            <button
              type="button"
              className="btn btn--primary"
              data-testid="save-pin-btn"
              disabled={busy || newPin.trim().length < 4}
              onClick={() => void handleSavePin(false)}
            >
              {t('sec.pinSaveBtn')}
            </button>
          </div>
        </div>
      </div>

      {/* Audit Log Viewer */}
      <div className="moss-card gap-3 p-4" data-testid="security-audit-table-card">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
          <div>
            <div className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
              {t('sec.auditTitle')} ({auditTotal})
            </div>
            <div className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
              {t('sec.auditDesc')}
            </div>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
              onClick={() => void handleExport('csv')}
            >
              <Download size={11} />
              <span>{t('sec.auditExportCsv')}</span>
            </button>
            <button
              type="button"
              className="btn btn--ghost h-7 px-2.5 text-[length:var(--text-xs)]"
              onClick={() => void handleExport('json')}
            >
              <Download size={11} />
              <span>{t('sec.auditExportJson')}</span>
            </button>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <input
            type="text"
            className="input flex-1 min-w-[180px]"
            placeholder={t('sec.auditActionPlaceholder')}
            value={actionFilter}
            onChange={(e) => setActionFilter(e.target.value)}
          />
          <select
            className="select w-36"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
          >
            <option value="">{t('sec.auditStatusAll')}</option>
            <option value="success">success</option>
            <option value="denied">denied</option>
            <option value="error">error</option>
          </select>
        </div>

        <div className="overflow-x-auto">
          {auditItems.length === 0 ? (
            <div className="py-5 text-center text-[length:var(--text-xs)] text-[var(--ink-faint)]">
              {t('sec.auditEmpty')}
            </div>
          ) : (
            <table className="w-full border-collapse text-left text-[length:var(--text-xs)]">
              <thead>
                <tr className="border-b border-[var(--line)] text-[var(--ink-faint)]">
                  <th className="py-1.5 pr-3 font-medium">{t('sec.auditColTime')}</th>
                  <th className="py-1.5 pr-3 font-medium">{t('sec.auditColAction')}</th>
                  <th className="py-1.5 pr-3 font-medium">{t('sec.auditColTarget')}</th>
                  <th className="py-1.5 pr-3 font-medium">{t('sec.auditColStatus')}</th>
                  <th className="py-1.5 font-medium">{t('sec.auditColIp')}</th>
                </tr>
              </thead>
              <tbody>
                {auditItems.map((it) => (
                  <tr key={it.id} className="border-b border-[var(--line)] last:border-b-0">
                    <td className="num selectable whitespace-nowrap py-1.5 pr-3 text-[var(--ink-muted)]">
                      {it.timestamp.replace('T', ' ').slice(0, 19)}
                    </td>
                    <td className="selectable py-1.5 pr-3 font-medium text-[var(--ink)]">
                      {it.action}
                    </td>
                    <td className="selectable py-1.5 pr-3 text-[var(--ink-soft)]">
                      {it.target || '—'}
                    </td>
                    <td className="py-1.5 pr-3">
                      <span
                        className={
                          it.status === 'success'
                            ? 'chip chip--ok'
                            : it.status === 'denied'
                              ? 'chip chip--warn'
                              : 'chip chip--danger'
                        }
                      >
                        {it.status}
                      </span>
                    </td>
                    <td className="num selectable py-1.5 text-[var(--ink-faint)]">
                      {it.actor_ip || 'local'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </div>
  );
};
