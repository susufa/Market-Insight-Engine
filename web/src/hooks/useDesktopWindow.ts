import { useCallback, useEffect, useRef, useState } from 'react';
import { setRuntimeApiToken } from '../api';
import type { DesktopContextPayload, DesktopPreferences, WindowResizeDirection } from '../types';

export interface DesktopWindowBridge {
  getDesktopContext: () => Promise<DesktopContextPayload | null>;
  minimizeWindow: () => Promise<void>;
  minimizeToTray: () => Promise<boolean>;
  toggleMaximize: () => Promise<boolean | null>;
  startWindowDrag: (cursorRatioX: number, cursorOffsetY: number) => Promise<boolean | null>;
  startWindowResize: (direction: WindowResizeDirection) => Promise<boolean>;
  syncWindowState: () => Promise<boolean | null>;
  updatePreferences: (prefs: DesktopPreferences) => Promise<{
    close_to_tray?: boolean;
    resizable?: boolean;
    size_preset?: string;
  } | null>;
  applyWindowPreset: (preset: 'compact' | 'standard' | 'large') => Promise<boolean>;
  openDataDir: () => Promise<boolean>;
  closeWindow: (force?: boolean) => Promise<void>;
}

export interface UseDesktopWindowResult {
  isDesktop: boolean;
  contextReady: boolean;
  isWindowBlurred: boolean;
  isWindowMaximized: boolean;
  isMinimizing: boolean;
  closeToTray: boolean;
  resizable: boolean;
  sizePreset: string;
  trayAvailable: boolean;
  handleMinimizeWindow: () => void;
  handleMinimizeToTray: () => void;
  handleToggleMaximize: () => void;
  handleStartWindowDrag: (cursorRatioX: number, cursorOffsetY: number) => void;
  handleStartWindowResize: (direction: WindowResizeDirection) => void;
  handleCloseWindow: (force?: boolean) => void;
  updateDesktopPreferences: (prefs: DesktopPreferences) => Promise<void>;
  applyWindowPreset: (preset: 'compact' | 'standard' | 'large') => Promise<void>;
  openDataDir: () => Promise<boolean>;
  syncDesktopContext: () => Promise<void>;
}

function detectDesktopEnvironment(): boolean {
  if (typeof window === 'undefined') return false;
  return Boolean(
    window.pywebview || new URLSearchParams(window.location.search).get('desktop') === '1',
  );
}

/**
 * Thin adapter around `window.pywebview.api` reserved as a single extension
 * boundary for borderless `.exe` dragging, tray resident mode, and window-chrome controls.
 */
export const desktopWindowBridge: DesktopWindowBridge = {
  async getDesktopContext(): Promise<DesktopContextPayload | null> {
    const ctxFn = window.pywebview?.api?.get_desktop_context;
    if (typeof ctxFn !== 'function') return null;
    return await ctxFn();
  },
  async minimizeWindow(): Promise<void> {
    await window.pywebview?.api?.minimize_window?.();
  },
  async minimizeToTray(): Promise<boolean> {
    const fn = window.pywebview?.api?.minimize_to_tray;
    if (typeof fn !== 'function') return false;
    const res = await fn();
    return Boolean(res?.ok);
  },
  async toggleMaximize(): Promise<boolean | null> {
    const toggleFn = window.pywebview?.api?.toggle_maximize;
    if (typeof toggleFn !== 'function') return null;
    const res = await toggleFn();
    return typeof res?.is_maximized === 'boolean' ? res.is_maximized : null;
  },
  async startWindowDrag(cursorRatioX: number, cursorOffsetY: number): Promise<boolean | null> {
    const dragFn = window.pywebview?.api?.start_window_drag;
    if (typeof dragFn !== 'function') return null;
    const res = await dragFn(cursorRatioX, cursorOffsetY);
    return typeof res?.is_maximized === 'boolean' ? res.is_maximized : null;
  },
  async startWindowResize(direction: WindowResizeDirection): Promise<boolean> {
    const resizeFn = window.pywebview?.api?.start_window_resize;
    if (typeof resizeFn !== 'function') return false;
    const res = await resizeFn(direction);
    return Boolean(res?.ok);
  },
  async syncWindowState(): Promise<boolean | null> {
    const syncFn = window.pywebview?.api?.sync_window_state;
    if (typeof syncFn !== 'function') return null;
    const res = await syncFn();
    return typeof res?.is_maximized === 'boolean' ? res.is_maximized : null;
  },
  async updatePreferences(prefs: DesktopPreferences) {
    const fn = window.pywebview?.api?.update_desktop_preferences;
    if (typeof fn !== 'function') return null;
    const res = await fn(prefs);
    return res?.ok ? res : null;
  },
  async applyWindowPreset(preset: 'compact' | 'standard' | 'large'): Promise<boolean> {
    const fn = window.pywebview?.api?.apply_window_preset;
    if (typeof fn !== 'function') return false;
    const res = await fn(preset);
    return Boolean(res?.ok);
  },
  async openDataDir(): Promise<boolean> {
    const fn = window.pywebview?.api?.open_data_dir;
    if (typeof fn !== 'function') return false;
    const res = await fn();
    return res ? Boolean(res.ok ?? true) : true;
  },
  async closeWindow(force = false): Promise<void> {
    await window.pywebview?.api?.close_window?.(force);
  },
};

/**
 * Manages PyWebView desktop window state (blur, maximize, minimize transition, tray prefs)
 * and lifecycle listeners without changing browser-mode behavior.
 */
export function useDesktopWindow(): UseDesktopWindowResult {
  const [isDesktop, setIsDesktop] = useState<boolean>(detectDesktopEnvironment);
  const [contextReady, setContextReady] = useState<boolean>(() => !detectDesktopEnvironment());
  const [isWindowBlurred, setIsWindowBlurred] = useState<boolean>(false);
  const [isWindowMaximized, setIsWindowMaximized] = useState<boolean>(false);
  const [isMinimizing, setIsMinimizing] = useState<boolean>(false);
  const [closeToTray, setCloseToTray] = useState<boolean>(false);
  const [resizable, setResizable] = useState<boolean>(true);
  const [sizePreset, setSizePreset] = useState<string>('standard');
  const [trayAvailable, setTrayAvailable] = useState<boolean>(false);

  const mountedRef = useRef(true);
  const minimizeTimerRef = useRef<number | null>(null);
  const restoreTimerRef = useRef<number | null>(null);
  const resizeSyncTimerRef = useRef<number | null>(null);

  const applyContext = useCallback((ctx: DesktopContextPayload) => {
    if (typeof ctx.api_token === 'string' && ctx.api_token.trim()) {
      setRuntimeApiToken(ctx.api_token);
    }
    setIsWindowMaximized(Boolean(ctx.is_maximized));
    if (typeof ctx.close_to_tray === 'boolean') setCloseToTray(ctx.close_to_tray);
    if (typeof ctx.resizable === 'boolean') setResizable(ctx.resizable);
    if (typeof ctx.size_preset === 'string') setSizePreset(ctx.size_preset);
    if (typeof ctx.tray_available === 'boolean') setTrayAvailable(ctx.tray_available);
  }, []);

  const syncDesktopContext = useCallback(async () => {
    try {
      const ctx = await desktopWindowBridge.getDesktopContext();
      if (!mountedRef.current || !ctx) return;
      applyContext(ctx);
    } catch {
      /* ignore transient bridge init delay */
    }
  }, [applyContext]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (minimizeTimerRef.current !== null) {
        window.clearTimeout(minimizeTimerRef.current);
        minimizeTimerRef.current = null;
      }
      if (restoreTimerRef.current !== null) {
        window.clearTimeout(restoreTimerRef.current);
        restoreTimerRef.current = null;
      }
      if (resizeSyncTimerRef.current !== null) {
        window.clearTimeout(resizeSyncTimerRef.current);
        resizeSyncTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    if (typeof window === 'undefined') return;
    if (window.pywebview && !isDesktop) {
      setIsDesktop(true);
      return;
    }
    const handleBridgeReady = () => {
      if (mountedRef.current) setIsDesktop(true);
    };
    window.addEventListener('pywebviewready', handleBridgeReady);
    return () => {
      window.removeEventListener('pywebviewready', handleBridgeReady);
    };
  }, [isDesktop]);

  useEffect(() => {
    if (!isDesktop) return;
    let alive = true;
    const syncIfAlive = async () => {
      try {
        const ctx = await desktopWindowBridge.getDesktopContext();
        if (!alive || !ctx) return false;
        applyContext(ctx);
        if (alive) setContextReady(true);
        return true;
      } catch {
        /* ignore transient bridge init delay */
        return false;
      }
    };

    const syncWindowMaximizeState = async () => {
      try {
        const maximized = await desktopWindowBridge.syncWindowState();
        if (alive && typeof maximized === 'boolean') {
          setIsWindowMaximized(maximized);
        }
      } catch {
        /* ignore transient bridge errors */
      }
    };

    const onReady = () => {
      void syncIfAlive();
    };
    const onBlur = () => setIsWindowBlurred(true);
    const onFocus = () => {
      setIsWindowBlurred(false);
      setIsMinimizing(false);
      void syncWindowMaximizeState();
    };
    const onResize = () => {
      if (resizeSyncTimerRef.current !== null) {
        window.clearTimeout(resizeSyncTimerRef.current);
      }
      resizeSyncTimerRef.current = window.setTimeout(() => {
        resizeSyncTimerRef.current = null;
        void syncWindowMaximizeState();
      }, 150);
    };
    const onVisibilityChange = () => {
      if (!document.hidden) {
        setIsMinimizing(false);
      }
    };

    let retryCount = 0;
    let handshakeTimer: number | null = null;
    const runHandshake = async () => {
      const ok = await syncIfAlive();
      if (!alive || ok) return;
      retryCount += 1;
      if (retryCount < 6) {
        handshakeTimer = window.setTimeout(() => void runHandshake(), 400);
      } else if (alive) {
        // After bounded retries (~2.4s), release shell so user can see retry/error state.
        setContextReady(true);
      }
    };

    void runHandshake();
    window.addEventListener('pywebviewready', onReady);
    window.addEventListener('blur', onBlur);
    window.addEventListener('focus', onFocus);
    window.addEventListener('resize', onResize);
    document.addEventListener('visibilitychange', onVisibilityChange);
    return () => {
      alive = false;
      if (handshakeTimer !== null) {
        window.clearTimeout(handshakeTimer);
      }
      if (resizeSyncTimerRef.current !== null) {
        window.clearTimeout(resizeSyncTimerRef.current);
        resizeSyncTimerRef.current = null;
      }
      window.removeEventListener('pywebviewready', onReady);
      window.removeEventListener('blur', onBlur);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('resize', onResize);
      document.removeEventListener('visibilitychange', onVisibilityChange);
    };
  }, [isDesktop, applyContext]);

  const handleMinimizeWindow = useCallback(() => {
    const reduced =
      typeof window !== 'undefined' &&
      window.matchMedia?.('(prefers-reduced-motion: reduce)').matches;
    if (reduced) {
      void desktopWindowBridge.minimizeWindow();
      return;
    }
    setIsMinimizing(true);
    if (minimizeTimerRef.current !== null) {
      window.clearTimeout(minimizeTimerRef.current);
    }
    minimizeTimerRef.current = window.setTimeout(() => {
      minimizeTimerRef.current = null;
      void desktopWindowBridge.minimizeWindow();
      if (!window.pywebview) {
        if (restoreTimerRef.current !== null) {
          window.clearTimeout(restoreTimerRef.current);
        }
        restoreTimerRef.current = window.setTimeout(() => {
          restoreTimerRef.current = null;
          if (mountedRef.current) {
            setIsMinimizing(false);
          }
        }, 320);
      }
    }, 120);
  }, []);

  const handleMinimizeToTray = useCallback(() => {
    void desktopWindowBridge.minimizeToTray();
  }, []);

  const handleToggleMaximize = useCallback(() => {
    void desktopWindowBridge.toggleMaximize().then((maximized) => {
      if (mountedRef.current && typeof maximized === 'boolean') {
        setIsWindowMaximized(maximized);
      }
    });
  }, []);

  const handleStartWindowDrag = useCallback((cursorRatioX: number, cursorOffsetY: number) => {
    void desktopWindowBridge.startWindowDrag(cursorRatioX, cursorOffsetY).then((maximized) => {
      if (mountedRef.current && typeof maximized === 'boolean') {
        setIsWindowMaximized(maximized);
      }
    });
  }, []);

  const handleStartWindowResize = useCallback((direction: WindowResizeDirection) => {
    void desktopWindowBridge.startWindowResize(direction);
  }, []);

  const handleCloseWindow = useCallback((force = false) => {
    void desktopWindowBridge.closeWindow(force);
  }, []);

  const updateDesktopPreferences = useCallback(async (prefs: DesktopPreferences) => {
    const res = await desktopWindowBridge.updatePreferences(prefs);
    if (!mountedRef.current || !res) return;
    if (typeof res.close_to_tray === 'boolean') setCloseToTray(res.close_to_tray);
    if (typeof res.resizable === 'boolean') setResizable(res.resizable);
    if (typeof res.size_preset === 'string') setSizePreset(res.size_preset);
  }, []);

  const applyWindowPreset = useCallback(async (preset: 'compact' | 'standard' | 'large') => {
    const ok = await desktopWindowBridge.applyWindowPreset(preset);
    if (mountedRef.current && ok) {
      setSizePreset(preset);
      setIsWindowMaximized(false);
    }
  }, []);

  const openDataDir = useCallback(async () => {
    return await desktopWindowBridge.openDataDir();
  }, []);

  return {
    isDesktop,
    contextReady,
    isWindowBlurred,
    isWindowMaximized,
    isMinimizing,
    closeToTray,
    resizable,
    sizePreset,
    trayAvailable,
    handleMinimizeWindow,
    handleMinimizeToTray,
    handleToggleMaximize,
    handleStartWindowDrag,
    handleStartWindowResize,
    handleCloseWindow,
    updateDesktopPreferences,
    applyWindowPreset,
    openDataDir,
    syncDesktopContext,
  };
}
