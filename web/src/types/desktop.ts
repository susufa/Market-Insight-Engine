// Domain types split from web/src/types.ts (v0.11.5)
import type { DesktopContextPayload, DesktopPreferences } from './system';

export type WindowResizeDirection = 'n' | 's' | 'e' | 'w' | 'ne' | 'nw' | 'se' | 'sw';

declare global {
  interface Window {
    pywebview?: {
      api?: {
        get_desktop_context?: () => Promise<DesktopContextPayload>;
        close_window?: (force?: boolean) => Promise<{ ok?: boolean; action?: string }>;
        minimize_window?: () => Promise<{ ok?: boolean }>;
        minimize_to_tray?: () => Promise<{ ok?: boolean; tray_active?: boolean }>;
        restore_from_tray?: () => Promise<{ ok?: boolean; is_maximized?: boolean }>;
        retry_startup?: () => Promise<{ ok?: boolean }>;
        toggle_maximize?: () => Promise<{ ok?: boolean; is_maximized?: boolean; width?: number; height?: number }>;
        start_window_drag?: (
          cursorRatioX?: number,
          cursorOffsetY?: number,
        ) => Promise<{ ok?: boolean; is_maximized?: boolean }>;
        start_window_resize?: (
          direction: WindowResizeDirection,
        ) => Promise<{ ok?: boolean; direction?: string; reason?: string }>;
        sync_window_state?: () => Promise<{ ok?: boolean; is_maximized?: boolean }>;
        update_desktop_preferences?: (
          prefs: DesktopPreferences,
        ) => Promise<{ ok?: boolean; close_to_tray?: boolean; resizable?: boolean; size_preset?: string }>;
        apply_window_preset?: (
          preset: 'compact' | 'standard' | 'large',
        ) => Promise<{ ok?: boolean; preset?: string; width?: number; height?: number }>;
        open_logs_dir?: () => Promise<{ ok?: boolean; path?: string }> | void;
        open_data_dir?: () => Promise<{ ok?: boolean; path?: string }> | void;
        send_desktop_notification?: (
          title: string,
          message: string,
          symbol?: string | null,
        ) => Promise<{ ok?: boolean; sent?: boolean; reason?: string }>;
      };
    };
  }
}
