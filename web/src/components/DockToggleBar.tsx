import React from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import type { DockTabId } from './InsightDock';

export interface DockToggleBarProps {
  collapsed: boolean;
  activeTab: DockTabId;
  onToggle: () => void;
  autoCollapsed?: boolean;
}

const isMac =
  typeof navigator !== 'undefined' && /mac/i.test(navigator.platform || navigator.userAgent);

export const DOCK_TAB_SUMMARY_META: Record<
  DockTabId,
  { index: string; labelKey: TranslationKey }
> = {
  breadth: { index: '01', labelKey: 'dock.tab.breadth' },
  overview: { index: '02', labelKey: 'dock.tab.overview' },
  relative: { index: '03', labelKey: 'dock.tab.relative' },
  governance: { index: '04', labelKey: 'dock.tab.governance' },
  fundamentals: { index: '05', labelKey: 'dock.tab.fundamentals' },
};

/** Returns true when keyboard focus is inside an editable form control or contentEditable region. */
export function isEditableShortcutTarget(target: unknown): boolean {
  if (!target || typeof target !== 'object') return false;
  const el = target as {
    tagName?: unknown;
    isContentEditable?: unknown;
    getAttribute?: (name: string) => string | null;
  };
  const tag = typeof el.tagName === 'string' ? el.tagName.toUpperCase() : '';
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') {
    return true;
  }
  if (el.isContentEditable === true) return true;
  if (typeof el.getAttribute === 'function') {
    const ce = el.getAttribute('contenteditable');
    if (ce !== null && ce !== 'false') return true;
  }
  return false;
}

/** Returns true when Ctrl/Cmd + J should toggle the market insight bottom drawer. */
export function shouldToggleDockOnKeydown(
  event: {
    key: string;
    ctrlKey: boolean;
    metaKey: boolean;
    altKey: boolean;
    shiftKey: boolean;
    target?: unknown;
  },
  activePage: string,
): boolean {
  if (activePage !== 'market') return false;
  if (event.altKey || event.shiftKey) return false;
  if (!event.ctrlKey && !event.metaKey) return false;
  if ((event.key || '').toLowerCase() !== 'j') return false;
  if (isEditableShortcutTarget(event.target)) return false;
  return true;
}

/**
 * Bottom full-width lift control bar holding a pure-matte toggle pill with active-tab
 * summary badge, double-click blank-area support, and Ctrl/Cmd+J shortcut indicator.
 */
export const DockToggleBar: React.FC<DockToggleBarProps> = ({
  collapsed,
  activeTab,
  onToggle,
  autoCollapsed = false,
}) => {
  const { t } = useI18n();
  const meta = DOCK_TAB_SUMMARY_META[activeTab] ?? DOCK_TAB_SUMMARY_META.breadth;
  const shortcutLabel = isMac ? '⌘J' : 'Ctrl+J';
  const actionAria = collapsed ? t('dock.toggle.expandAria') : t('dock.toggle.collapseAria');

  return (
    <div
      className="moss-dock-toggle-bar"
      data-testid="dock-toggle-bar"
      data-collapsed={collapsed ? 'true' : 'false'}
      onDoubleClick={onToggle}
      title={t('dock.toggle.barDblClickHint')}
    >
      <button
        type="button"
        className="moss-dock-toggle-pill"
        data-testid="dock-drawer-toggle"
        data-collapsed={collapsed ? 'true' : 'false'}
        aria-expanded={!collapsed}
        aria-controls="moss-insight-drawer"
        aria-label={actionAria}
        title={t('dock.toggle.shortcutTitle', { shortcut: shortcutLabel })}
        onClick={onToggle}
        onDoubleClick={(event) => event.stopPropagation()}
      >
        {collapsed ? (
          <ChevronUp size={14} className="shrink-0" style={{ color: 'var(--accent)' }} />
        ) : (
          <ChevronDown size={14} className="shrink-0" style={{ color: 'var(--ink-soft)' }} />
        )}
        <span>
          {collapsed ? t('dock.toggle.expandLabel') : t('dock.toggle.collapseLabel')}
        </span>
        {autoCollapsed && collapsed && (
          <span className="moss-dock-toggle-badge" data-testid="dock-auto-collapsed-hint">
            {t('chart.autoCollapsedHint')}
          </span>
        )}
        {collapsed && (
          <span
            className="moss-dock-toggle-badge"
            data-testid="dock-toggle-active-badge"
          >
            {meta.index} {t(meta.labelKey)}
          </span>
        )}
        <span className="moss-dock-toggle-kbd">{shortcutLabel}</span>
      </button>
    </div>
  );
};
