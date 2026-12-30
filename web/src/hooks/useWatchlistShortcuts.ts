import { useEffect, useRef, useState } from 'react';
import type { WatchlistItem } from '../types';

export type WatchlistSortMode = 'default' | 'pct_desc' | 'pct_asc';

export interface WatchlistCycleBadge {
  index: number;
  total: number;
}

export function isInputLikeTarget(target: EventTarget | null): boolean {
  if (!target || typeof target !== 'object') return false;
  const el = target as { tagName?: string; isContentEditable?: boolean };
  if (el.isContentEditable) return true;
  const tag = (el.tagName || '').toUpperCase();
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}

export function cycleWatchlistSymbol(
  symbols: readonly string[],
  currentSymbol: string,
  delta: -1 | 1,
): { nextSymbol: string; index: number; total: number } | null {
  if (symbols.length === 0) return null;
  const curIdx = symbols.indexOf(currentSymbol);
  let nextIdx = 0;
  if (curIdx < 0) {
    nextIdx = delta > 0 ? 0 : symbols.length - 1;
  } else {
    nextIdx = (curIdx + delta + symbols.length) % symbols.length;
  }
  return {
    nextSymbol: symbols[nextIdx],
    index: nextIdx + 1,
    total: symbols.length,
  };
}

export function sortWatchlistItems(
  items: readonly WatchlistItem[],
  mode: WatchlistSortMode,
): WatchlistItem[] {
  if (mode === 'default') return [...items];
  const copy = [...items];
  copy.sort((a, b) => {
    const aPct = typeof a.pct_change === 'number' && Number.isFinite(a.pct_change)
      ? a.pct_change
      : mode === 'pct_desc'
        ? -Infinity
        : Infinity;
    const bPct = typeof b.pct_change === 'number' && Number.isFinite(b.pct_change)
      ? b.pct_change
      : mode === 'pct_desc'
        ? -Infinity
        : Infinity;
    if (aPct === bPct) return a.symbol.localeCompare(b.symbol);
    return mode === 'pct_desc' ? bPct - aPct : aPct - bPct;
  });
  return copy;
}

export interface UseWatchlistShortcutsOptions {
  symbols: readonly string[];
  selectedSymbol: string;
  onSelectSymbol: (symbol: string) => void;
}

/**
 * Registers global `Alt + ArrowUp` / `Alt + ArrowDown` watchlist cycling outside
 * editable inputs and provides a temporary `2/5` badge counter for visual confirmation.
 */
export function useWatchlistShortcuts({
  symbols,
  selectedSymbol,
  onSelectSymbol,
}: UseWatchlistShortcutsOptions): WatchlistCycleBadge | null {
  const [badge, setBadge] = useState<WatchlistCycleBadge | null>(null);
  const timerRef = useRef<number | null>(null);
  const symbolsRef = useRef(symbols);
  const selectedRef = useRef(selectedSymbol);
  const onSelectRef = useRef(onSelectSymbol);

  symbolsRef.current = symbols;
  selectedRef.current = selectedSymbol;
  onSelectRef.current = onSelectSymbol;

  useEffect(() => {
    if (typeof window === 'undefined') return undefined;
    const onKeyDown = (event: KeyboardEvent) => {
      if (!event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (event.key !== 'ArrowUp' && event.key !== 'ArrowDown') return;
      if (isInputLikeTarget(event.target)) return;
      const res = cycleWatchlistSymbol(
        symbolsRef.current,
        selectedRef.current,
        event.key === 'ArrowDown' ? 1 : -1,
      );
      if (!res) return;
      event.preventDefault();
      onSelectRef.current(res.nextSymbol);
      setBadge({ index: res.index, total: res.total });
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
      }
      timerRef.current = window.setTimeout(() => {
        setBadge(null);
        timerRef.current = null;
      }, 1800);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      if (timerRef.current !== null) {
        window.clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  return badge;
}
