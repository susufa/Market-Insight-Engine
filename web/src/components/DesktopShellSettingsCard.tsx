import React, { useState } from 'react';
import { FolderOpen, Monitor, Minimize2, Maximize2 } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type { DesktopPreferences } from '../types';

export interface DesktopShellSettingsCardProps {
  isDesktop: boolean;
  closeToTray: boolean;
  resizable: boolean;
  sizePreset: string;
  onUpdatePrefs: (prefs: DesktopPreferences) => Promise<void>;
  onApplyPreset: (preset: 'compact' | 'standard' | 'large') => Promise<void>;
  onOpenDataDir: () => Promise<void>;
}

const PRESET_OPTIONS: Array<{ id: 'compact' | 'standard' | 'large'; label: string }> = [
  { id: 'compact', label: '1280×720' },
  { id: 'standard', label: '1600×1000' },
  { id: 'large', label: '1920×1080' },
];

/**
 * Desktop shell behavior panel (`v0.10.6 C-1`): close-to-tray resident mode,
 * min-size-protected window resizing, fixed-ratio size presets, and `data/` folder link.
 */
export const DesktopShellSettingsCard: React.FC<DesktopShellSettingsCardProps> = ({
  isDesktop,
  closeToTray,
  resizable,
  sizePreset,
  onUpdatePrefs,
  onApplyPreset,
  onOpenDataDir,
}) => {
  const { t } = useI18n();
  const [busy, setBusy] = useState(false);

  const toggleTray = async () => {
    if (!isDesktop || busy) return;
    setBusy(true);
    try {
      await onUpdatePrefs({ close_to_tray: !closeToTray });
    } finally {
      setBusy(false);
    }
  };

  const toggleResizable = async () => {
    if (!isDesktop || busy) return;
    setBusy(true);
    try {
      await onUpdatePrefs({ resizable: !resizable });
    } finally {
      setBusy(false);
    }
  };

  const handlePreset = async (preset: 'compact' | 'standard' | 'large') => {
    if (!isDesktop || busy) return;
    setBusy(true);
    try {
      await onApplyPreset(preset);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="moss-card p-4 gap-3" data-testid="desktop-shell-settings-card">
      <div className="flex items-center justify-between border-b border-[var(--line)] pb-2.5">
        <div className="flex items-center gap-2">
          <Monitor size={15} style={{ color: 'var(--accent)' }} />
          <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            {t('desktop.shellTitle')}
          </span>
        </div>
        {!isDesktop && (
          <span className="chip chip--quiet">{t('desktop.desktopOnlyBadge')}</span>
        )}
      </div>

      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <div className="provider-card flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <span className="eyebrow">{t('desktop.closeToTrayLabel')}</span>
            <button
              type="button"
              className={'btn h-7 px-3 text-[length:var(--text-xs)] ' + (closeToTray ? 'btn--primary' : 'btn--ghost')}
              data-testid="settings-close-to-tray-toggle"
              disabled={!isDesktop || busy}
              onClick={() => void toggleTray()}
            >
              <Minimize2 size={12} />
              <span>{closeToTray ? t('settings.sched.enabled') : t('settings.sched.paused')}</span>
            </button>
          </div>
          <span className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('desktop.closeToTrayDesc')}
          </span>
        </div>

        <div className="provider-card flex flex-col gap-2">
          <div className="flex items-center justify-between gap-2">
            <span className="eyebrow">{t('desktop.resizableLabel')}</span>
            <button
              type="button"
              className={'btn h-7 px-3 text-[length:var(--text-xs)] ' + (resizable ? 'btn--primary' : 'btn--ghost')}
              data-testid="settings-window-resizable-toggle"
              disabled={!isDesktop || busy}
              onClick={() => void toggleResizable()}
            >
              <Maximize2 size={12} />
              <span>{resizable ? t('settings.sched.enabled') : t('settings.sched.paused')}</span>
            </button>
          </div>
          <span className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">
            {t('desktop.resizableDesc')}
          </span>
        </div>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
        <div className="flex flex-wrap items-center gap-2">
          <span className="eyebrow">{t('desktop.sizePresetLabel')}</span>
          {PRESET_OPTIONS.map((opt) => (
            <button
              key={opt.id}
              type="button"
              className={'btn h-7 px-2.5 text-[length:var(--text-xs)] num ' + (sizePreset === opt.id ? 'btn--primary' : 'btn--ghost')}
              data-testid={`settings-size-preset-${opt.id}`}
              disabled={!isDesktop || busy}
              onClick={() => void handlePreset(opt.id)}
            >
              {opt.label}
            </button>
          ))}
        </div>
        <button
          type="button"
          className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
          data-testid="settings-open-data-dir-btn"
          disabled={!isDesktop}
          title={isDesktop ? t('settings.sys.openDataDirBtn') : t('settings.sys.openDataWebHint')}
          onClick={() => void onOpenDataDir()}
        >
          <FolderOpen size={13} />
          <span>{t('settings.sys.openDataDirBtn')}</span>
        </button>
      </div>
    </div>
  );
};
