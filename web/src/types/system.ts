// Domain types split from web/src/types.ts (v0.11.5)

export type HealthState = 'checking' | 'live' | 'offline';

export type SystemLogLevel = 'DEBUG' | 'INFO' | 'WARNING' | 'ERROR';
export type SystemLogModule = 'acquisition' | 'storage' | 'api' | 'system';

export interface SystemLogEntry {
  id: number;
  ts: string;
  level: SystemLogLevel;
  module: SystemLogModule;
  logger: string;
  message: string;
}

export interface SystemLogsResponse {
  items: SystemLogEntry[];
  total: number;
  latest_id: number;
  error_count: number;
  counts: Record<string, number>;
}

export interface DesktopPreferences {
  close_to_tray?: boolean;
  resizable?: boolean;
}

export interface DesktopContextPayload {
  is_desktop: boolean;
  api_token: string;
  is_maximized: boolean;
  close_to_tray?: boolean;
  resizable?: boolean;
  size_preset?: string;
  tray_available?: boolean;
  window_size?: {
    width: number;
    height: number;
    physical_width?: number;
    physical_height?: number;
  };
  logs_dir?: string;
  data_dir?: string;
}

