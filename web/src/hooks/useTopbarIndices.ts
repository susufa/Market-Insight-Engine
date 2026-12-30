import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchIndicesSummary,
  fetchQuote,
  fetchTopbarIndicesConfig,
  updateTopbarIndicesConfig,
} from '../api';
import { useI18n } from '../i18n/I18nContext';
import type { TranslationKey } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type { IndexQuote, Security, TopbarIndexCandidate } from '../types';

export const DEFAULT_INDEX_SYMBOLS = ['000001.SH', 'SPX.US'] as const;
export const MAX_TOPBAR_INDICES = 20;

export const INDEX_LABEL_KEYS: Record<string, TranslationKey> = {
  '000001.SH': 'idx.sh',
  '399001.SZ': 'idx.sz',
  '000300.SH': 'idx.hs300',
  '399006.SZ': 'idx.cyb',
  'HSI.HK': 'idx.hsi',
  'HSTECH.HK': 'idx.hstech',
  'SPX.US': 'idx.spx',
  'NDX.US': 'idx.ndx',
  'DJI.US': 'idx.dji',
  'IXIC.US': 'idx.ixic',
  'TWII.TW': 'idx.twii',
  'N225.JP': 'idx.n225',
  'KS11.KR': 'idx.ks11',
};

export interface TopbarIndexItem {
  symbol: string;
  price: number | null;
  pct: number | null;
  asOf?: string | null;
  currency?: string;
  lastTradeDate?: string | null;
  qualityStatus?: string;
}

export interface UseTopbarIndicesOptions {
  securities: Security[];
  onError?: (error: FriendlyError | null) => void;
}

export interface UseTopbarIndicesResult {
  indices: TopbarIndexItem[];
  localizedIndices: IndexQuote[];
  candidates: TopbarIndexCandidate[];
  isMutatingIndices: boolean;
  loadIndices: (symbolsOverride?: string[]) => Promise<void>;
  addIndex: (symbol: string) => Promise<void>;
  removeIndex: (symbol: string) => Promise<void>;
  resetDefaultIndices: () => Promise<void>;
  /** Compatibility alias for resetDefaultIndices. */
  resetIndices: () => Promise<void>;
}

function buildSkeletonIndices(symbols: readonly string[]): TopbarIndexItem[] {
  return symbols.map((sym) => ({
    symbol: sym,
    price: null,
    pct: null,
  }));
}

/**
 * Manages the Chrome-tab-style TopBar global indices strip (0-20 items),
 * optimistic add/remove/reset persistence with rollback, and localization.
 */
export function useTopbarIndices({
  securities,
  onError,
}: UseTopbarIndicesOptions): UseTopbarIndicesResult {
  const { locale, t } = useI18n();
  const [indices, setIndices] = useState<TopbarIndexItem[]>(() =>
    buildSkeletonIndices(DEFAULT_INDEX_SYMBOLS),
  );
  const [candidates, setCandidates] = useState<TopbarIndexCandidate[]>([]);
  const [isMutatingIndices, setIsMutatingIndices] = useState(false);

  const mountedRef = useRef(true);
  const indicesRef = useRef<TopbarIndexItem[]>(indices);
  indicesRef.current = indices;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const applyIndices = useCallback((next: TopbarIndexItem[]) => {
    indicesRef.current = next;
    if (mountedRef.current) {
      setIndices(next);
    }
  }, []);

  const loadIndices = useCallback(
    async (symbolsOverride?: string[]) => {
      let targetSymbols = symbolsOverride;
      if (!targetSymbols) {
        const cfg = await fetchTopbarIndicesConfig();
        if (!mountedRef.current) return;
        if (cfg) {
          setCandidates(cfg.candidates ?? []);
          targetSymbols = cfg.symbols;
        }
      }

      if (targetSymbols && targetSymbols.length === 0) {
        applyIndices([]);
        return;
      }

      const summary = await fetchIndicesSummary(targetSymbols);
      if (!mountedRef.current) return;

      if (summary && Array.isArray(summary.items)) {
        applyIndices(
          summary.items.slice(0, MAX_TOPBAR_INDICES).map((item) => ({
            symbol: item.symbol,
            price: item.has_data ? (item.last_price ?? null) : null,
            pct: item.has_data ? (item.pct_change ?? null) : null,
            asOf: item.ts ?? null,
            currency: item.currency,
            lastTradeDate: item.last_trade_date ?? null,
            qualityStatus: item.data_quality_status,
          })),
        );
        return;
      }

      const fallbackSymbols = targetSymbols ?? [...DEFAULT_INDEX_SYMBOLS];
      const results = await Promise.allSettled(
        fallbackSymbols.slice(0, MAX_TOPBAR_INDICES).map((sym) => fetchQuote(sym)),
      );
      if (!mountedRef.current) return;

      applyIndices(
        fallbackSymbols.slice(0, MAX_TOPBAR_INDICES).map((sym, i) => {
          const result = results[i];
          const q = result.status === 'fulfilled' ? result.value : null;
          return {
            symbol: sym,
            price: q?.last_price ?? null,
            pct: q?.pct_change ?? null,
            asOf: q?.ts ?? null,
            currency: q?.currency,
            lastTradeDate: q?.last_trade_date ?? null,
          };
        }),
      );
    },
    [applyIndices],
  );

  useEffect(() => {
    void loadIndices();
  }, [loadIndices]);

  const addIndex = useCallback(
    async (symbol: string) => {
      const clean = symbol.trim().toUpperCase();
      if (!clean) return;
      const snapshot = indicesRef.current;
      if (snapshot.some((item) => item.symbol === clean) || snapshot.length >= MAX_TOPBAR_INDICES) {
        return;
      }

      const optimistic = [...snapshot, { symbol: clean, price: null, pct: null }];
      applyIndices(optimistic);
      setIsMutatingIndices(true);
      onError?.(null);

      try {
        const updated = await updateTopbarIndicesConfig({
          symbols: optimistic.map((item) => item.symbol),
        });
        if (!mountedRef.current) return;
        if (updated.candidates?.length) {
          setCandidates(updated.candidates);
        }
        await loadIndices(updated.symbols);
      } catch (err) {
        applyIndices(snapshot);
        if (mountedRef.current) {
          onError?.(parseApiError(err, locale));
        }
      } finally {
        if (mountedRef.current) {
          setIsMutatingIndices(false);
        }
      }
    },
    [applyIndices, loadIndices, locale, onError],
  );

  const removeIndex = useCallback(
    async (symbol: string) => {
      const clean = symbol.trim().toUpperCase();
      if (!clean) return;
      const snapshot = indicesRef.current;
      if (!snapshot.some((item) => item.symbol === clean)) return;

      const optimistic = snapshot.filter((item) => item.symbol !== clean);
      applyIndices(optimistic);
      setIsMutatingIndices(true);
      onError?.(null);

      try {
        const updated = await updateTopbarIndicesConfig({
          symbols: optimistic.map((item) => item.symbol),
        });
        if (!mountedRef.current) return;
        if (updated.candidates?.length) {
          setCandidates(updated.candidates);
        }
        if (updated.symbols.length === 0) {
          applyIndices([]);
        } else {
          await loadIndices(updated.symbols);
        }
      } catch (err) {
        applyIndices(snapshot);
        if (mountedRef.current) {
          onError?.(parseApiError(err, locale));
        }
      } finally {
        if (mountedRef.current) {
          setIsMutatingIndices(false);
        }
      }
    },
    [applyIndices, loadIndices, locale, onError],
  );

  const resetDefaultIndices = useCallback(async () => {
    const snapshot = indicesRef.current;
    applyIndices(buildSkeletonIndices(DEFAULT_INDEX_SYMBOLS));
    setIsMutatingIndices(true);
    onError?.(null);

    try {
      const updated = await updateTopbarIndicesConfig({ reset_default: true });
      if (!mountedRef.current) return;
      if (updated.candidates?.length) {
        setCandidates(updated.candidates);
      }
      await loadIndices(updated.symbols);
    } catch (err) {
      applyIndices(snapshot);
      if (mountedRef.current) {
        onError?.(parseApiError(err, locale));
      }
    } finally {
      if (mountedRef.current) {
        setIsMutatingIndices(false);
      }
    }
  }, [applyIndices, loadIndices, locale, onError]);

  const localizedIndices: IndexQuote[] = useMemo(() => {
    return indices.map((q) => {
      const labelKey = INDEX_LABEL_KEYS[q.symbol];
      const candMatch = candidates.find((c) => c.symbol === q.symbol);
      const secMatch = securities.find((s) => s.symbol === q.symbol);
      const candLabel = candMatch
        ? locale === 'zh-TW'
          ? candMatch.name_zh_tw
          : locale === 'en-US'
            ? candMatch.name_en
            : candMatch.name_zh_cn
        : undefined;
      const label = labelKey
        ? t(labelKey)
        : candLabel || (locale === 'en-US' ? secMatch?.en_name : secMatch?.name) || q.symbol;
      return {
        symbol: q.symbol,
        label,
        price: q.price ?? null,
        pct: q.pct ?? null,
        asOf: q.asOf ?? null,
        currency: q.currency,
        lastTradeDate: q.lastTradeDate ?? null,
        qualityStatus: q.qualityStatus,
      };
    });
  }, [indices, candidates, locale, securities, t]);

  return useMemo(
    () => ({
      indices,
      localizedIndices,
      candidates,
      isMutatingIndices,
      loadIndices,
      addIndex,
      removeIndex,
      resetDefaultIndices,
      resetIndices: resetDefaultIndices,
    }),
    [
      indices,
      localizedIndices,
      candidates,
      isMutatingIndices,
      loadIndices,
      addIndex,
      removeIndex,
      resetDefaultIndices,
    ],
  );
}
