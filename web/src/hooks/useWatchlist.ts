import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { addWatchlistItem, fetchWatchlist, patchWatchlistItem, removeWatchlistItem, reorderWatchlistItems } from '../api';
import { translate } from '../i18n/I18nContext';
import type { Locale } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type { WatchlistItem } from '../types';
import { emitToast } from './useToast';

export interface UseWatchlistOptions {
  locale: Locale;
  onError?: (error: FriendlyError | null) => void;
}

export interface UseWatchlistResult {
  watchlist: WatchlistItem[];
  watchlistSymbols: string[];
  watchlistBusy: boolean;
  isWatchlisted: (symbol: string) => boolean;
  loadWatchlist: (includeQuotes?: boolean) => Promise<void>;
  handleToggleWatchlist: (symbol: string) => Promise<void>;
  handleRemoveWatchlist: (symbol: string) => Promise<void>;
  handleUpdateWatchlistMeta: (symbol: string, patch: { note?: string; group_name?: string; sort_order?: number }) => Promise<void>;
  handleReorderWatchlist: (items: Array<{ symbol: string; sort_order: number; group_name?: string }>) => Promise<void>;
}

/**
 * Manages the user's watchlist items, loading state, on-demand quote snapshots,
 * and CRUD mutations for the TopBar watchlist popover.
 */
export function useWatchlist({
  locale,
  onError,
}: UseWatchlistOptions): UseWatchlistResult {
  const [watchlist, setWatchlist] = useState<WatchlistItem[]>([]);
  const [watchlistBusy, setWatchlistBusy] = useState(false);
  const mountedRef = useRef(true);
  const latestWatchlistRef = useRef<WatchlistItem[]>([]);
  latestWatchlistRef.current = watchlist;

  useEffect(() => {
    mountedRef.current = true;
    let alive = true;
    fetchWatchlist()
      .then((res) => {
        if (alive && mountedRef.current) {
          setWatchlist(res.items ?? []);
        }
      })
      .catch(() => {
        /* ignore offline watchlist bootstrap */
      });
    return () => {
      alive = false;
      mountedRef.current = false;
    };
  }, []);

  const loadWatchlist = useCallback(async (includeQuotes = false) => {
    try {
      const res = await fetchWatchlist(includeQuotes);
      if (mountedRef.current) {
        setWatchlist(res.items ?? []);
      }
    } catch {
      /* ignore silent reload error */
    }
  }, []);

  const handleToggleWatchlist = useCallback(
    async (symbol: string) => {
      const clean = symbol.trim().toUpperCase();
      if (!clean || clean === '—') return;
      const exists = watchlist.some((item) => item.symbol === clean);
      setWatchlistBusy(true);
      onError?.(null);
      try {
        if (exists) {
          const prevItem = watchlist.find((item) => item.symbol === clean);
          await removeWatchlistItem(clean);
          await loadWatchlist(true);
          emitToast({
            message: translate(locale, 'wl.removedToast', { symbol: clean }),
            variant: 'info',
            actionLabel: translate(locale, 'toast.undoBtn'),
            onAction: async () => {
              if (latestWatchlistRef.current.some((item) => item.symbol === clean)) {
                emitToast({ message: translate(locale, 'wl.undoConflictToast', { symbol: clean }), variant: 'info' });
                return;
              }
              await addWatchlistItem(
                clean,
                prevItem?.note ?? '',
                prevItem?.sort_order ?? 0,
                prevItem?.group_name ?? 'observation',
              );
              await loadWatchlist(true);
            },
          });
        } else {
          await addWatchlistItem(clean);
          await loadWatchlist(true);
          emitToast({
            message: translate(locale, 'wl.addedToast', { symbol: clean }),
            variant: 'success',
          });
        }
      } catch (err) {
        if (mountedRef.current) {
          onError?.(parseApiError(err, locale));
        }
      } finally {
        if (mountedRef.current) {
          setWatchlistBusy(false);
        }
      }
    },
    [watchlist, loadWatchlist, locale, onError],
  );

  const handleRemoveWatchlist = useCallback(
    async (symbol: string) => {
      setWatchlistBusy(true);
      onError?.(null);
      try {
        const clean = symbol.trim().toUpperCase();
        const prevItem = watchlist.find((item) => item.symbol === clean);
        await removeWatchlistItem(clean);
        await loadWatchlist(true);
        emitToast({
          message: translate(locale, 'wl.removedToast', { symbol: clean }),
          variant: 'info',
          actionLabel: translate(locale, 'toast.undoBtn'),
          onAction: async () => {
            if (latestWatchlistRef.current.some((item) => item.symbol === clean)) {
              emitToast({ message: translate(locale, 'wl.undoConflictToast', { symbol: clean }), variant: 'info' });
              return;
            }
            await addWatchlistItem(
              clean,
              prevItem?.note ?? '',
              prevItem?.sort_order ?? 0,
              prevItem?.group_name ?? 'observation',
            );
            await loadWatchlist(true);
          },
        });
      } catch (err) {
        if (mountedRef.current) {
          onError?.(parseApiError(err, locale));
        }
      } finally {
        if (mountedRef.current) {
          setWatchlistBusy(false);
        }
      }
    },
    [watchlist, loadWatchlist, locale, onError],
  );

  const handleUpdateWatchlistMeta = useCallback(
    async (symbol: string, patch: { note?: string; group_name?: string; sort_order?: number }) => {
      try {
        await patchWatchlistItem(symbol, patch);
        await loadWatchlist(true);
      } catch (err) {
        if (mountedRef.current) onError?.(parseApiError(err, locale));
      }
    },
    [loadWatchlist, locale, onError],
  );

  const handleReorderWatchlist = useCallback(
    async (items: Array<{ symbol: string; sort_order: number; group_name?: string }>) => {
      try {
        await reorderWatchlistItems(items);
        await loadWatchlist(true);
      } catch (err) {
        if (mountedRef.current) onError?.(parseApiError(err, locale));
      }
    },
    [loadWatchlist, locale, onError],
  );

  const watchlistSymbols = useMemo(
    () => watchlist.map((item) => item.symbol),
    [watchlist],
  );

  const isWatchlisted = useCallback(
    (symbol: string) => watchlist.some((item) => item.symbol === symbol),
    [watchlist],
  );

  return useMemo(
    () => ({
      watchlist,
      watchlistSymbols,
      watchlistBusy,
      isWatchlisted,
      loadWatchlist,
      handleToggleWatchlist,
      handleRemoveWatchlist,
      handleUpdateWatchlistMeta,
      handleReorderWatchlist,
    }),
    [
      watchlist,
      watchlistSymbols,
      watchlistBusy,
      isWatchlisted,
      loadWatchlist,
      handleToggleWatchlist,
      handleRemoveWatchlist,
      handleUpdateWatchlistMeta,
      handleReorderWatchlist,
    ],
  );
}
