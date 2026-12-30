import React from 'react';
import { RefreshCw, RotateCcw, Sparkles } from 'lucide-react';
import type { FontScale } from '../hooks/useUiPreferences';
import { useI18n } from '../i18n/I18nContext';
import type { Locale } from '../i18n/types';
import type { ColorScheme, SystemInfoResponse, ThemeMode } from '../types';

export interface SettingsAppearanceTabProps {
  theme: ThemeMode;
  onToggleTheme: () => void;
  colorScheme: ColorScheme;
  onColorSchemeChange: (cs: ColorScheme) => void;
  localeChoices: ReadonlyArray<{ id: Locale; label: string }>;
  fontScale: FontScale;
  onFontScaleChange: (scale: FontScale) => void;
  dockCollapsed: boolean;
  onDockCollapsedChange: (collapsed: boolean) => void;
  chartFocusMode?: boolean;
  onChartFocusModeChange?: (next: boolean) => void;
  onResetLayout?: () => void;
  systemInfo: SystemInfoResponse | null;
  themeRefreshNotice: string | null;
  onRefreshCustomCss: () => void;
}

export const SettingsAppearanceTab: React.FC<SettingsAppearanceTabProps> = ({
  theme,
  onToggleTheme,
  colorScheme,
  onColorSchemeChange,
  localeChoices,
  fontScale,
  onFontScaleChange,
  dockCollapsed,
  onDockCollapsedChange,
  chartFocusMode = false,
  onChartFocusModeChange,
  onResetLayout,
  systemInfo,
  themeRefreshNotice,
  onRefreshCustomCss,
}) => {
  const { locale, setLocale, t } = useI18n();

  return (
    <div className="flex flex-col gap-3.5">
      <div className="moss-card p-4 gap-3">
        <div className="flex items-center justify-between border-b border-[var(--line)] pb-2.5">
          <span className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            {t('settings.app.visualSection')}
          </span>
        </div>

        <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
          <div className="provider-card flex flex-col gap-2">
            <span className="eyebrow">{t('settings.app.themeLabel')}</span>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                data-testid="settings-theme-dark"
                className={'btn ' + (theme === 'dark' ? 'btn--primary' : 'btn--ghost')}
                onClick={() => {
                  if (theme !== 'dark') onToggleTheme();
                }}
              >
                {t('settings.app.themeDark')}
              </button>
              <button
                type="button"
                data-testid="settings-theme-light"
                className={'btn ' + (theme === 'light' ? 'btn--primary' : 'btn--ghost')}
                onClick={() => {
                  if (theme !== 'light') onToggleTheme();
                }}
              >
                {t('settings.app.themeLight')}
              </button>
            </div>
          </div>

          <div className="provider-card flex flex-col gap-2">
            <span className="eyebrow">{t('settings.app.colorSchemeLabel')}</span>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                data-testid="settings-color-cn"
                className={'btn ' + (colorScheme === 'CN' ? 'btn--primary' : 'btn--ghost')}
                onClick={() => onColorSchemeChange('CN')}
              >
                {t('settings.app.colorCn')}
              </button>
              <button
                type="button"
                data-testid="settings-color-intl"
                className={'btn ' + (colorScheme === 'INTL' ? 'btn--primary' : 'btn--ghost')}
                onClick={() => onColorSchemeChange('INTL')}
              >
                {t('settings.app.colorIntl')}
              </button>
              <button
                type="button"
                data-testid="settings-color-cvd"
                className={'btn ' + (colorScheme === 'CVD' ? 'btn--primary' : 'btn--ghost')}
                onClick={() => onColorSchemeChange('CVD')}
              >
                {t('settings.app.colorCvd')}
              </button>
            </div>
          </div>

          <div className="provider-card flex flex-col gap-2">
            <span className="eyebrow">{t('settings.app.localeLabel')}</span>
            <div className="flex flex-wrap gap-2">
              {localeChoices.map((opt) => (
                <button
                  key={opt.id}
                  type="button"
                  data-testid={`settings-locale-${opt.id}`}
                  className={'btn ' + (locale === opt.id ? 'btn--primary' : 'btn--ghost')}
                  onClick={() => setLocale(opt.id)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>

          <div className="provider-card flex flex-col gap-2">
            <span className="eyebrow">{t('settings.app.fontScaleLabel')}</span>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                data-testid="settings-font-standard"
                className={'btn ' + (fontScale === 'standard' ? 'btn--primary' : 'btn--ghost')}
                onClick={() => onFontScaleChange('standard')}
              >
                {t('settings.app.fontStandard')}
              </button>
              <button
                type="button"
                data-testid="settings-font-comfortable"
                className={'btn ' + (fontScale === 'comfortable' ? 'btn--primary' : 'btn--ghost')}
                onClick={() => onFontScaleChange('comfortable')}
              >
                {t('settings.app.fontComfortable')}
              </button>
            </div>
            <div
              className="mt-1 flex items-center justify-between rounded border border-[var(--line)] bg-[var(--surface-sunk)] px-3 py-2"
              data-testid="settings-font-preview"
            >
              <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                {t('settings.app.fontPreviewSample')}
              </span>
              <span className="num text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                1,530.00 · +2.15%
              </span>
            </div>
          </div>
        </div>
      </div>

      <div className="moss-card p-4 gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-col gap-0.5">
            <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
              {t('settings.app.dockPrefTitle')}
            </span>
            <span className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
              {t('settings.app.dockPrefStatus', {
                state: dockCollapsed
                  ? t('settings.app.dockStateCollapsed')
                  : t('settings.app.dockStateExpanded'),
              })}
            </span>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {onChartFocusModeChange && (
              <button
                type="button"
                className={'btn ' + (chartFocusMode ? 'btn--primary' : 'btn--ghost')}
                data-testid="settings-focus-mode-toggle"
                aria-pressed={chartFocusMode}
                onClick={() => onChartFocusModeChange(!chartFocusMode)}
              >
                {chartFocusMode ? t('chart.focusModeOff') : t('chart.focusModeOn')}
              </button>
            )}
            <button
              type="button"
              className="btn btn--ghost"
              data-testid="settings-dock-toggle"
              onClick={() => onDockCollapsedChange(!dockCollapsed)}
            >
              {dockCollapsed ? t('settings.app.dockExpandBtn') : t('settings.app.dockCollapseBtn')}
            </button>
            <button
              type="button"
              className="btn btn--quiet"
              data-testid="settings-dock-reset"
              disabled={dockCollapsed && !chartFocusMode}
              onClick={() => (onResetLayout ? onResetLayout() : onDockCollapsedChange(true))}
            >
              <RotateCcw size={12} />
              <span>{t('chart.layoutReset')}</span>
            </button>
          </div>
        </div>
      </div>

      <div className="moss-card p-4 gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex flex-col gap-1">
            <div className="flex items-center gap-2">
              <Sparkles size={14} style={{ color: 'var(--accent)' }} />
              <span className="text-[length:var(--text-sm)] font-semibold text-[var(--ink)]">
                {t('settings.app.customCssTitle')}
              </span>
              <span
                className={'chip ' + (systemInfo?.custom_theme_active ? 'chip--ok' : 'chip--quiet')}
                data-testid="settings-custom-theme-badge"
              >
                {systemInfo?.custom_theme_active
                  ? t('settings.app.customCssActive')
                  : t('settings.app.customCssInactive')}
              </span>
            </div>
            <span className="num text-[length:var(--text-xs)] text-[var(--ink-faint)]">
              {systemInfo?.custom_theme_path ?? 'config/custom_theme.css'}
            </span>
          </div>
          <button
            type="button"
            className="btn btn--ghost"
            data-testid="settings-refresh-custom-css"
            onClick={onRefreshCustomCss}
          >
            <RefreshCw size={12} />
            <span>{t('settings.app.customCssRefreshBtn')}</span>
          </button>
        </div>
        {themeRefreshNotice && (
          <div className="note note--ok text-[length:var(--text-xs)]">{themeRefreshNotice}</div>
        )}
      </div>
    </div>
  );
};
