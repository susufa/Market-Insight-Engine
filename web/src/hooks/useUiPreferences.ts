import { useCallback, useEffect, useState } from 'react';
import type { ColorScheme, SubChartIndicator } from '../types';

export type FontScale = 'standard' | 'comfortable';
export type ChartOverlayMode = 'MA' | 'EMA' | 'BOLL' | 'NONE';

export const UI_PREF_KEYS = {
  colorScheme: 'mie.colorScheme',
  fontScale: 'mie.fontScale',
  dockCollapsed: 'mie.dockCollapsed',
  chartFocusMode: 'mie.chartFocusMode',
  chartOverlay: 'mie.chart.overlay',
  chartSub: 'mie.chart.sub',
  chartGestureHintDismissed: 'mie.chartGestureHintDismissed',
} as const;

export type MarketLayoutColumns = 'split' | 'stacked';

export interface MarketLayoutInput {
  viewportWidth: number;
  viewportHeight: number;
  userFocusMode: boolean;
  userDockCollapsed: boolean;
  prevColumns?: MarketLayoutColumns;
}

export interface EffectiveMarketLayout {
  columns: MarketLayoutColumns;
  autoCollapsedDock: boolean;
  compactPrediction: boolean;
  effectiveDockCollapsed: boolean;
}

/** Computes responsive market layout with hysteresis around 1179/1180px without mutating saved user prefs. */
export function computeEffectiveMarketLayout(input: MarketLayoutInput): EffectiveMarketLayout {
  const { viewportWidth, viewportHeight, userFocusMode, userDockCollapsed, prevColumns } = input;
  let columns: MarketLayoutColumns;
  if (userFocusMode) {
    columns = 'stacked';
  } else if (prevColumns === 'split') {
    columns = viewportWidth < 1168 ? 'stacked' : 'split';
  } else if (prevColumns === 'stacked') {
    columns = viewportWidth >= 1192 ? 'split' : 'stacked';
  } else {
    columns = viewportWidth >= 1180 ? 'split' : 'stacked';
  }
  const autoCollapsedDock = viewportHeight < 700 || viewportWidth < 1120;
  return {
    columns,
    autoCollapsedDock,
    compactPrediction: columns === 'stacked' || viewportWidth < 1280,
    effectiveDockCollapsed: userDockCollapsed || userFocusMode || autoCollapsedDock,
  };
}

export interface UiPreferencesState {
  colorScheme: ColorScheme;
  fontScale: FontScale;
  dockCollapsed: boolean;
  chartFocusMode: boolean;
  chartOverlay: ChartOverlayMode;
  chartSub: SubChartIndicator;
}

export interface UseUiPreferencesResult extends UiPreferencesState {
  setColorScheme: (next: ColorScheme) => void;
  toggleColorScheme: () => void;
  setFontScale: (next: FontScale) => void;
  toggleFontScale: () => void;
  setDockCollapsed: (next: boolean) => void;
  toggleDockCollapsed: () => void;
  setChartFocusMode: (next: boolean) => void;
  toggleChartFocusMode: () => void;
  resetLayoutPreferences: () => void;
  setChartOverlay: (next: ChartOverlayMode) => void;
  setChartSub: (next: SubChartIndicator) => void;
}

function getSafeStorage(): Storage | null {
  try {
    if (typeof window !== 'undefined' && window.localStorage) {
      return window.localStorage;
    }
    if (typeof localStorage !== 'undefined') {
      return localStorage;
    }
  } catch {
    /* ignore storage unavailable in private mode / restricted WebView */
  }
  return null;
}

function readStoredValue(key: string): string | null {
  const storage = getSafeStorage();
  if (!storage) return null;
  try {
    return storage.getItem(key);
  } catch {
    return null;
  }
}

function writeStoredValue(key: string, value: string): void {
  const storage = getSafeStorage();
  if (!storage) return;
  try {
    storage.setItem(key, value);
  } catch {
    /* ignore quota / private mode / restricted WebView errors */
  }
}

function parseColorScheme(raw: string | null | undefined): ColorScheme {
  if (raw === 'INTL' || raw === 'CVD') return raw;
  return 'CN';
}

function applyColorSchemeToDom(colorScheme: ColorScheme): void {
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.dataset.colorScheme = colorScheme.toLowerCase();
  }
}

function parseFontScale(raw: string | null | undefined): FontScale {
  return raw === 'comfortable' ? 'comfortable' : 'standard';
}

function parseDockCollapsed(raw: string | null | undefined): boolean {
  return raw !== 'false';
}

function parseChartFocusMode(raw: string | null | undefined): boolean {
  return raw === 'true';
}

export function parseChartOverlay(raw: string | null | undefined): ChartOverlayMode {
  return raw === 'EMA' || raw === 'BOLL' || raw === 'NONE' ? raw : 'MA';
}

export function parseChartSub(raw: string | null | undefined): SubChartIndicator {
  return raw === 'MACD' || raw === 'RSI' || raw === 'KDJ' || raw === 'ATR' ? raw : 'VOL';
}

export function readStoredChartOverlay(): ChartOverlayMode {
  return parseChartOverlay(readStoredValue(UI_PREF_KEYS.chartOverlay));
}

export function writeStoredChartOverlay(next: ChartOverlayMode): void {
  writeStoredValue(UI_PREF_KEYS.chartOverlay, parseChartOverlay(next));
}

export function readStoredChartSub(): SubChartIndicator {
  return parseChartSub(readStoredValue(UI_PREF_KEYS.chartSub));
}

export function writeStoredChartSub(next: SubChartIndicator): void {
  writeStoredValue(UI_PREF_KEYS.chartSub, parseChartSub(next));
}

export function readChartGestureHintDismissed(): boolean {
  return readStoredValue(UI_PREF_KEYS.chartGestureHintDismissed) === 'true';
}

export function dismissChartGestureHint(): void {
  writeStoredValue(UI_PREF_KEYS.chartGestureHintDismissed, 'true');
}

function applyFontScaleToDom(fontScale: FontScale): void {
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.dataset.fontScale = fontScale;
  }
}

export function readStoredColorScheme(): ColorScheme {
  return parseColorScheme(readStoredValue(UI_PREF_KEYS.colorScheme));
}

function readInitialColorScheme(): ColorScheme {
  const initial = readStoredColorScheme();
  applyColorSchemeToDom(initial);
  return initial;
}

function readInitialFontScale(): FontScale {
  const initial = parseFontScale(readStoredValue(UI_PREF_KEYS.fontScale));
  applyFontScaleToDom(initial);
  return initial;
}

function readInitialDockCollapsed(): boolean {
  return parseDockCollapsed(readStoredValue(UI_PREF_KEYS.dockCollapsed));
}

function readInitialChartFocusMode(): boolean {
  return parseChartFocusMode(readStoredValue(UI_PREF_KEYS.chartFocusMode));
}

/**
 * Manages persisted UI preferences (`colorScheme`, `fontScale`, `dockCollapsed`, `chartFocusMode`)
 * with whitelist validation and safe fallback when `localStorage` is unavailable.
 */
export function useUiPreferences(): UseUiPreferencesResult {
  const [colorScheme, setColorSchemeState] = useState<ColorScheme>(readInitialColorScheme);
  const [fontScale, setFontScaleState] = useState<FontScale>(readInitialFontScale);
  const [dockCollapsed, setDockCollapsedState] = useState<boolean>(readInitialDockCollapsed);
  const [chartFocusMode, setChartFocusModeState] = useState<boolean>(readInitialChartFocusMode);
  const [chartOverlay, setChartOverlayState] = useState<ChartOverlayMode>(readStoredChartOverlay);
  const [chartSub, setChartSubState] = useState<SubChartIndicator>(readStoredChartSub);

  useEffect(() => {
    applyColorSchemeToDom(colorScheme);
    writeStoredValue(UI_PREF_KEYS.colorScheme, colorScheme);
  }, [colorScheme]);

  useEffect(() => {
    applyFontScaleToDom(fontScale);
    writeStoredValue(UI_PREF_KEYS.fontScale, fontScale);
  }, [fontScale]);

  useEffect(() => {
    writeStoredValue(UI_PREF_KEYS.dockCollapsed, String(dockCollapsed));
  }, [dockCollapsed]);

  useEffect(() => {
    writeStoredValue(UI_PREF_KEYS.chartFocusMode, String(chartFocusMode));
  }, [chartFocusMode]);

  const setColorScheme = useCallback((next: ColorScheme) => {
    const normalized = parseColorScheme(next);
    applyColorSchemeToDom(normalized);
    writeStoredValue(UI_PREF_KEYS.colorScheme, normalized);
    setColorSchemeState(normalized);
  }, []);

  const toggleColorScheme = useCallback(() => {
    setColorSchemeState((prev) => {
      const next: ColorScheme = prev === 'CN' ? 'INTL' : prev === 'INTL' ? 'CVD' : 'CN';
      applyColorSchemeToDom(next);
      writeStoredValue(UI_PREF_KEYS.colorScheme, next);
      return next;
    });
  }, []);

  const setFontScale = useCallback((next: FontScale) => {
    const normalized = parseFontScale(next);
    applyFontScaleToDom(normalized);
    writeStoredValue(UI_PREF_KEYS.fontScale, normalized);
    setFontScaleState(normalized);
  }, []);

  const toggleFontScale = useCallback(() => {
    setFontScaleState((prev) => {
      const next: FontScale = prev === 'standard' ? 'comfortable' : 'standard';
      applyFontScaleToDom(next);
      writeStoredValue(UI_PREF_KEYS.fontScale, next);
      return next;
    });
  }, []);

  const setDockCollapsed = useCallback((next: boolean) => {
    const normalized = Boolean(next);
    writeStoredValue(UI_PREF_KEYS.dockCollapsed, String(normalized));
    setDockCollapsedState(normalized);
  }, []);

  const toggleDockCollapsed = useCallback(() => {
    setDockCollapsedState((prev) => {
      const next = !prev;
      writeStoredValue(UI_PREF_KEYS.dockCollapsed, String(next));
      return next;
    });
  }, []);

  const setChartFocusMode = useCallback((next: boolean) => {
    const normalized = Boolean(next);
    writeStoredValue(UI_PREF_KEYS.chartFocusMode, String(normalized));
    setChartFocusModeState(normalized);
  }, []);

  const toggleChartFocusMode = useCallback(() => {
    setChartFocusModeState((prev) => {
      const next = !prev;
      writeStoredValue(UI_PREF_KEYS.chartFocusMode, String(next));
      return next;
    });
  }, []);

  const resetLayoutPreferences = useCallback(() => {
    writeStoredValue(UI_PREF_KEYS.dockCollapsed, 'true');
    writeStoredValue(UI_PREF_KEYS.chartFocusMode, 'false');
    const storage = getSafeStorage();
    try {
      storage?.removeItem('mie.dockHeight');
    } catch {
      /* ignore */
    }
    setDockCollapsedState(true);
    setChartFocusModeState(false);
  }, []);

  const setChartOverlay = useCallback((next: ChartOverlayMode) => {
    const normalized = parseChartOverlay(next);
    writeStoredChartOverlay(normalized);
    setChartOverlayState(normalized);
  }, []);

  const setChartSub = useCallback((next: SubChartIndicator) => {
    const normalized = parseChartSub(next);
    writeStoredChartSub(normalized);
    setChartSubState(normalized);
  }, []);

  return {
    colorScheme,
    setColorScheme,
    toggleColorScheme,
    fontScale,
    setFontScale,
    toggleFontScale,
    dockCollapsed,
    setDockCollapsed,
    toggleDockCollapsed,
    chartFocusMode,
    setChartFocusMode,
    toggleChartFocusMode,
    resetLayoutPreferences,
    chartOverlay,
    setChartOverlay,
    chartSub,
    setChartSub,
  };
}
