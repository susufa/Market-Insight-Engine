import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  fetchBars,
  fetchFxRates,
  fetchIndicators,
  fetchIntradayBars,
  fetchMarketBreadth,
  fetchQuote,
  fetchRelativePerformance,
  fetchSectors,
  fetchSecurities,
  fetchSystemOverview,
  subscribeMarketStream,
} from '../api';
import { isIntradayTimeframe } from '../components/ChartWorkspace';
import type { DockTabId } from '../components/InsightDock';
import type { Locale } from '../i18n/types';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { createRequestGuard } from '../lib/requestGuard';
import type {
  AdjustType,
  BreadthReport,
  FxRatesResponse,
  IndicatorRow,
  QuoteResponse,
  RelativePerformance,
  SectorSummary,
  Security,
  Timeframe,
} from '../types';

export interface BarsForSymbolState {
  symbol: string;
  count: number;
  ready: boolean;
}

export interface UseMarketWorkspaceOptions {
  locale: Locale;
  onError?: (error: FriendlyError | null) => void;
  streamActive?: boolean;
  onSystemStatus?: (payload: {
    status: string;
    version: string;
    error_count: number;
    ts: string;
  }) => void;
}

export function resolveRegionBenchmark(symbol: string): {
  market: string;
  benchmark: string;
} {
  const upper = symbol.trim().toUpperCase();
  if (upper.endsWith('.HK')) return { market: 'CN_HK', benchmark: 'HSI.HK' };
  if (upper.endsWith('.US')) return { market: 'US', benchmark: 'SPX.US' };
  if (upper.endsWith('.TW') || upper.endsWith('.TWO')) return { market: 'TW', benchmark: 'TWII.TW' };
  if (upper.endsWith('.JP') || upper.endsWith('.T')) return { market: 'JP', benchmark: 'N225.JP' };
  if (upper.endsWith('.KR') || upper.endsWith('.KS') || upper.endsWith('.KQ')) {
    return { market: 'KR', benchmark: 'KS11.KR' };
  }
  return { market: 'CN_A', benchmark: '000001.SH' };
}

export interface UseMarketWorkspaceResult {
  selectedSymbol: string;
  setSelectedSymbol: (symbol: string) => void;
  timeframe: Timeframe;
  setTimeframe: (tf: Timeframe) => void;
  adjType: AdjustType;
  setAdjType: (adj: AdjustType) => void;
  securities: Security[];
  setSecurities: (items: Security[]) => void;
  registerSecurity: (sec: Security) => void;
  catalogTotal: number;
  fxRates: FxRatesResponse | null;
  quote: QuoteResponse | null;
  bars: IndicatorRow[];
  breadth: BreadthReport | null;
  sectors: SectorSummary[];
  relative: RelativePerformance | null;
  qualityStatus: string;
  isCached: boolean;
  dataOrigin: string;
  sourceInterface: string;
  isLoading: boolean;
  isLoadingDockData: boolean;
  isFetchingIntraday: boolean;
  exchangeTz: string;
  intradayRetentionDays: number;
  lastLoadedAt: string | null;
  hasLocalMarketData: boolean;
  barsForSymbol: BarsForSymbolState;
  security: Security | undefined;
  latestIndicator: IndicatorRow | null;
  viewKey: string;
  loadMarket: () => Promise<void>;
  loadDockData: (tab: DockTabId, options?: { force?: boolean }) => Promise<void>;
  handleFetchIntraday: () => Promise<void>;
  refreshMarketSnapshot: (options?: {
    securitiesLimit?: number;
    includeBreadthAndSectors?: boolean;
  }) => void;
}

/**
 * Manages the active instrument workspace (symbol/timeframe/adjType, OHLCV + indicators,
 * quote, macro breadth/sectors, FX rates, and `requestId` race-condition protection).
 */
export function useMarketWorkspace({
  locale,
  onError,
  streamActive = true,
  onSystemStatus,
}: UseMarketWorkspaceOptions): UseMarketWorkspaceResult {
  const onSystemStatusRef = useRef(onSystemStatus);
  onSystemStatusRef.current = onSystemStatus;
  const [selectedSymbol, setSelectedSymbol] = useState('600519.SH');
  const [timeframe, setTimeframe] = useState<Timeframe>('1d');
  const [adjType, setAdjType] = useState<AdjustType>('none');

  const [securities, setSecurities] = useState<Security[]>([]);
  const [catalogTotal, setCatalogTotal] = useState<number>(0);
  const [fxRates, setFxRates] = useState<FxRatesResponse | null>(null);
  const [quote, setQuote] = useState<QuoteResponse | null>(null);
  const [bars, setBars] = useState<IndicatorRow[]>([]);
  const [breadth, setBreadth] = useState<BreadthReport | null>(null);
  const [sectors, setSectors] = useState<SectorSummary[]>([]);
  const [relative, setRelative] = useState<RelativePerformance | null>(null);

  const [qualityStatus, setQualityStatus] = useState('NO_DATA');
  const [isCached, setIsCached] = useState(false);
  const [dataOrigin, setDataOrigin] = useState('unknown');
  const [sourceInterface, setSourceInterface] = useState('');
  const [isLoading, setIsLoading] = useState(false);
  const [isLoadingDockData, setIsLoadingDockData] = useState(false);
  const [isFetchingIntraday, setIsFetchingIntraday] = useState(false);
  const [exchangeTz, setExchangeTz] = useState<string>('Asia/Shanghai');
  const [intradayRetentionDays, setIntradayRetentionDays] = useState<number>(30);
  const [lastLoadedAt, setLastLoadedAt] = useState<string | null>(null);
  const [hasLocalMarketData, setHasLocalMarketData] = useState(false);
  const [barsForSymbol, setBarsForSymbol] = useState<BarsForSymbolState>({
    symbol: '',
    count: 0,
    ready: false,
  });

  const mountedRef = useRef(true);
  const marketGuardRef = useRef(createRequestGuard());
  const intradayGuardRef = useRef(createRequestGuard());
  const dockGuardRef = useRef(createRequestGuard());
  const viewKey = `${selectedSymbol}:${timeframe}:${adjType}`;
  const activeViewRef = useRef({
    symbol: selectedSymbol,
    timeframe,
    adjType,
    key: viewKey,
  });
  activeViewRef.current = {
    symbol: selectedSymbol,
    timeframe,
    adjType,
    key: viewKey,
  };
  const loadedViewKeyRef = useRef<string>('');
  const loadedBarsCountRef = useRef<number>(0);
  const qualityForVersionRef = useRef<{ key: string; latestTs: string | null; status: string } | null>(null);
  const dockLoadedKeyRef = useRef<string>('');

  useEffect(() => {
    mountedRef.current = true;
    let alive = true;
    fetchSecurities(undefined, undefined, 20)
      .then((res) => {
        if (!alive || !mountedRef.current) return;
        if (typeof res.total === 'number' && res.total > 0) {
          setCatalogTotal(res.total);
        }
        if (res.items && res.items.length > 0) {
          setSecurities((prev) => {
            const seen = new Set(res.items.map((item) => item.symbol));
            return [...res.items, ...prev.filter((item) => !seen.has(item.symbol))];
          });
        }
      })
      .catch(() => {
        /* ignore transient catalog slice failure */
      });
    fetchFxRates().then((fx) => {
      if (alive && mountedRef.current && fx) setFxRates(fx);
    });
    fetchSystemOverview()
      .then((ov) => {
        if (alive && mountedRef.current && ov) {
          setHasLocalMarketData((ov.covered_symbols_count ?? 0) > 0);
          if (ov.cached_securities_count > 0) {
            setCatalogTotal((prev) => Math.max(prev, ov.cached_securities_count));
          }
        }
      })
      .catch(() => {
        /* ignore offline overview bootstrap */
      });
    return () => {
      alive = false;
      mountedRef.current = false;
      marketGuardRef.current.abort();
      intradayGuardRef.current.abort();
      dockGuardRef.current.abort();
    };
  }, []);

  // Single shared market SSE stream: streams active quotes while on Market page,
  // and keeps lightweight system_status frames flowing without polling intervals.
  useEffect(() => {
    const clean = selectedSymbol.trim().toUpperCase();
    return subscribeMarketStream(
      {
        symbols: streamActive && clean ? [clean] : [],
        include_indices: false,
        include_alerts: true,
        interval_ms: streamActive ? 2500 : 10000,
      },
      {
        onQuoteDelta: (payload) => {
          if (!streamActive || !clean) return;
          const hit = payload.items.find((it) => it.symbol.toUpperCase() === clean);
          if (!hit || !mountedRef.current) return;
          setQuote((prev) => {
            if (!prev || prev.symbol.toUpperCase() !== clean) return prev;
            if (prev.last_price === hit.last_price && prev.pct_change === hit.pct_change) {
              return prev;
            }
            return {
              ...prev,
              last_price: hit.last_price,
              prev_close: hit.prev_close ?? prev.prev_close,
              pct_change: hit.pct_change ?? prev.pct_change,
              volume: hit.volume,
            };
          });
        },
        onSystemStatus: (payload) => {
          onSystemStatusRef.current?.(payload);
        },
      },
    );
  }, [selectedSymbol, streamActive]);

  useEffect(() => {
    const clean = selectedSymbol.trim().toUpperCase();
    if (!clean) return;
    if (securities.some((s) => s.symbol.toUpperCase() === clean)) return;
    let alive = true;
    fetchSecurities(undefined, clean, 5)
      .then((res) => {
        if (!alive || !mountedRef.current || !res.items?.length) return;
        const matched = res.items.find((s) => s.symbol.toUpperCase() === clean);
        if (!matched) return;
        setSecurities((prev) =>
          prev.some((s) => s.symbol.toUpperCase() === clean) ? prev : [...prev, matched],
        );
      })
      .catch(() => {
        /* ignore metadata resolution error */
      });
    return () => {
      alive = false;
    };
  }, [selectedSymbol, securities]);

  const loadMarket = useCallback(async () => {
    const reqSymbol = selectedSymbol;
    const reqTimeframe = timeframe;
    const reqAdjType = adjType;
    const reqKey = `${reqSymbol}:${reqTimeframe}:${reqAdjType}`;
    const ticket = marketGuardRef.current.next(reqKey);
    const isSameViewRefresh = loadedViewKeyRef.current === reqKey && loadedBarsCountRef.current > 0;
    const isStillCurrent = () =>
      mountedRef.current &&
      marketGuardRef.current.isCurrent(ticket.token, reqKey) &&
      activeViewRef.current.key === reqKey;

    setIsLoading(true);
    if (!isSameViewRefresh) {
      setBarsForSymbol({ symbol: reqSymbol, count: 0, ready: false });
      setBars([]);
      setQuote(null);
      setRelative(null);
      setQualityStatus('UNKNOWN');
      setIsCached(false);
      setDataOrigin('unknown');
      setSourceInterface('');
      setLastLoadedAt(null);
    }
    try {
      const { benchmark } = resolveRegionBenchmark(reqSymbol);
      const [indRes, perfRes] = await Promise.all([
        fetchIndicators(reqSymbol, reqTimeframe, reqAdjType, 500, ticket.signal),
        fetchRelativePerformance(reqSymbol, benchmark, ticket.signal),
      ]);

      if (!isStillCurrent()) return;

      let resolvedHasBars = Boolean(indRes && indRes.rows.length > 0);
      if (indRes && indRes.rows.length > 0) {
        const latestTs = indRes.rows[indRes.rows.length - 1]?.ts ?? null;
        loadedViewKeyRef.current = reqKey;
        loadedBarsCountRef.current = indRes.rows.length;
        setBars(indRes.rows);
        setIsCached(indRes.is_cached);
        // Never fabricate PASS when /indicators omits authoritative quality status (UI05).
        if (indRes.data_quality_status) {
          setQualityStatus(indRes.data_quality_status);
          qualityForVersionRef.current = {
            key: reqKey,
            latestTs,
            status: indRes.data_quality_status,
          };
        } else if (
          qualityForVersionRef.current &&
          qualityForVersionRef.current.key === reqKey &&
          qualityForVersionRef.current.latestTs === latestTs
        ) {
          setQualityStatus(qualityForVersionRef.current.status);
        } else {
          setQualityStatus('UNKNOWN');
        }
        if (indRes.data_origin) setDataOrigin(indRes.data_origin);
        else if (!isSameViewRefresh) setDataOrigin('unknown');
        if (indRes.source_interface) setSourceInterface(indRes.source_interface);
        else if (!isSameViewRefresh) setSourceInterface('');
        setHasLocalMarketData(true);
        setBarsForSymbol({ symbol: reqSymbol, count: indRes.rows.length, ready: true });
      } else {
        const fallback = await fetchBars(reqSymbol, reqTimeframe, reqAdjType, 1000, ticket.signal);
        if (!isStillCurrent()) return;
        const transientFailed = Boolean(fallback.fetch_error || fallback.data_quality_status === 'DISCONNECTED');
        if (transientFailed && isSameViewRefresh) {
          // Keep previously loaded valid bars rendered on transient refresh failure (#17)
          resolvedHasBars = loadedBarsCountRef.current > 0;
          setBarsForSymbol({
            symbol: reqSymbol,
            count: loadedBarsCountRef.current,
            ready: true,
          });
        } else {
          const latestTs = fallback.bars[fallback.bars.length - 1]?.ts ?? null;
          loadedViewKeyRef.current = reqKey;
          loadedBarsCountRef.current = fallback.bars.length;
          resolvedHasBars = fallback.bars.length > 0;
          setBars(fallback.bars as IndicatorRow[]);
          setIsCached(fallback.is_cached);
          setQualityStatus(fallback.data_quality_status);
          qualityForVersionRef.current = {
            key: reqKey,
            latestTs,
            status: fallback.data_quality_status,
          };
          if (fallback.exchange_tz) setExchangeTz(fallback.exchange_tz);
          if (fallback.intraday_retention_days) {
            setIntradayRetentionDays(fallback.intraday_retention_days);
          }
          if (fallback.bars.length > 0) setHasLocalMarketData(true);
          if (fallback.data_origin) setDataOrigin(fallback.data_origin);
          if (fallback.source_interface) setSourceInterface(fallback.source_interface);
          setBarsForSymbol({ symbol: reqSymbol, count: fallback.bars.length, ready: true });
        }
      }

      // Only request /quote when local bars exist to avoid cold-start 404 console errors.
      const quoteRes = resolvedHasBars ? await fetchQuote(reqSymbol, ticket.signal) : null;
      if (!isStillCurrent()) return;
      if (quoteRes || !isSameViewRefresh) {
        setQuote(quoteRes);
        if (quoteRes?.exchange_tz) setExchangeTz(quoteRes.exchange_tz);
        if (quoteRes?.data_origin) setDataOrigin(quoteRes.data_origin);
        else if (!isSameViewRefresh && !indRes?.data_origin) setDataOrigin('unknown');
        if (quoteRes?.source_interface) setSourceInterface(quoteRes.source_interface);
        else if (!isSameViewRefresh && !indRes?.source_interface) setSourceInterface('');
      }

      if (perfRes || !isSameViewRefresh) {
        setRelative(perfRes);
      }
      setLastLoadedAt(new Date().toISOString());
    } catch (err) {
      if ((err as { name?: string } | null)?.name === 'AbortError') return;
      console.warn('market data load failed', err);
      if (isStillCurrent()) {
        onError?.(parseApiError(err, locale));
        if (isSameViewRefresh) {
          setBarsForSymbol({
            symbol: reqSymbol,
            count: loadedBarsCountRef.current,
            ready: true,
          });
        } else {
          setQualityStatus('DISCONNECTED');
          setBarsForSymbol({ symbol: reqSymbol, count: 0, ready: true });
        }
      }
    } finally {
      if (isStillCurrent()) {
        setIsLoading(false);
      }
    }
  }, [selectedSymbol, timeframe, adjType, locale, onError]);

  useEffect(() => {
    intradayGuardRef.current.abort();
    setIsFetchingIntraday(false);
  }, [viewKey]);

  useEffect(() => {
    void loadMarket();
  }, [loadMarket]);

  const handleFetchIntraday = useCallback(async () => {
    if (!isIntradayTimeframe(timeframe) || isFetchingIntraday) return;
    const reqSymbol = selectedSymbol;
    const reqTimeframe = timeframe;
    const reqKey = `${reqSymbol}:${reqTimeframe}:${adjType}`;
    const ticket = intradayGuardRef.current.next(reqKey);
    const isStillCurrent = () =>
      mountedRef.current &&
      intradayGuardRef.current.isCurrent(ticket.token, reqKey) &&
      activeViewRef.current.key === reqKey;

    setIsFetchingIntraday(true);
    onError?.(null);
    try {
      const res = await fetchIntradayBars(
        {
          symbol: reqSymbol,
          timeframe: reqTimeframe,
          force_refresh: true,
        },
        ticket.signal,
      );
      if (!isStillCurrent()) return;
      if (res.exchange_tz) setExchangeTz(res.exchange_tz);
      if (res.retention_days) setIntradayRetentionDays(res.retention_days);
      await loadMarket();
    } catch (err) {
      if ((err as { name?: string } | null)?.name === 'AbortError') return;
      if (isStillCurrent()) {
        onError?.(parseApiError(err, locale));
      }
    } finally {
      if (isStillCurrent()) {
        setIsFetchingIntraday(false);
      }
    }
  }, [timeframe, adjType, isFetchingIntraday, selectedSymbol, loadMarket, locale, onError]);

  const loadDockData = useCallback(
    async (tab: DockTabId, options?: { force?: boolean }) => {
      if (tab !== 'breadth') return;
      const { market: dockMarket, benchmark } = resolveRegionBenchmark(selectedSymbol);
      const cacheKey = `${dockMarket}:${benchmark}`;
      if (!options?.force && dockLoadedKeyRef.current === cacheKey) {
        return;
      }
      const ticket = dockGuardRef.current.next(cacheKey);
      setIsLoadingDockData(true);
      try {
        const [breadthData, sectorsData] = await Promise.all([
          fetchMarketBreadth(dockMarket),
          fetchSectors(benchmark),
        ]);
        if (!mountedRef.current || !dockGuardRef.current.isCurrent(ticket.token, cacheKey)) return;
        if (breadthData) setBreadth(breadthData);
        if (sectorsData && sectorsData.length > 0) setSectors(sectorsData);
        dockLoadedKeyRef.current = cacheKey;
      } finally {
        if (mountedRef.current && dockGuardRef.current.isCurrent(ticket.token, cacheKey)) {
          setIsLoadingDockData(false);
        }
      }
    },
    [selectedSymbol],
  );

  const registerSecurity = useCallback((sec: Security) => {
    setSecurities((prev) =>
      prev.some((item) => item.symbol === sec.symbol) ? prev : [...prev, sec],
    );
  }, []);

  const refreshMarketSnapshot = useCallback(
    (options?: { securitiesLimit?: number; includeBreadthAndSectors?: boolean }) => {
      const limit = options?.securitiesLimit ?? 20;
      void fetchSecurities(undefined, undefined, limit)
        .then((res) => {
          if (!mountedRef.current) return;
          if (typeof res.total === 'number' && res.total > 0) {
            setCatalogTotal(res.total);
          }
          if (res.items && res.items.length > 0) {
            // Merge into existing catalog so a 20-row snapshot never wipes a larger list (WEB-16).
            setSecurities((prev) => {
              if (prev.length === 0 || res.items.length >= prev.length) {
                return res.items;
              }
              const bySym = new Map<string, Security>(prev.map((s) => [s.symbol, s]));
              for (const item of res.items) {
                bySym.set(item.symbol, item);
              }
              return Array.from(bySym.values());
            });
          }
        })
        .catch(() => {
          /* ignore transient catalog refresh error */
        });
      void fetchSystemOverview()
        .then((ov) => {
          if (mountedRef.current && ov) {
            setHasLocalMarketData((ov.covered_symbols_count ?? 0) > 0);
            if (ov.cached_securities_count > 0) {
              setCatalogTotal((prev) => Math.max(prev, ov.cached_securities_count));
            }
          }
        })
        .catch(() => {
          /* ignore offline overview failure */
        });
      void loadMarket();
      if (options?.includeBreadthAndSectors) {
        void loadDockData('breadth', { force: true });
      } else {
        dockLoadedKeyRef.current = '';
      }
    },
    [loadMarket, loadDockData],
  );

  const security = useMemo(
    () => securities.find((s) => s.symbol === selectedSymbol),
    [securities, selectedSymbol],
  );
  const latestIndicator = bars.length > 0 ? bars[bars.length - 1] : null;

  return useMemo(
    () => ({
      selectedSymbol,
      setSelectedSymbol,
      timeframe,
      setTimeframe,
      adjType,
      setAdjType,
      securities,
      setSecurities,
      registerSecurity,
      catalogTotal,
      fxRates,
      quote,
      bars,
      breadth,
      sectors,
      relative,
      qualityStatus,
      isCached,
      dataOrigin,
      sourceInterface,
      isLoading,
      isLoadingDockData,
      isFetchingIntraday,
      exchangeTz,
      intradayRetentionDays,
      lastLoadedAt,
      hasLocalMarketData,
      barsForSymbol,
      security,
      latestIndicator,
      viewKey,
      loadMarket,
      loadDockData,
      handleFetchIntraday,
      refreshMarketSnapshot,
    }),
    [
      selectedSymbol,
      timeframe,
      adjType,
      securities,
      registerSecurity,
      catalogTotal,
      fxRates,
      quote,
      bars,
      breadth,
      sectors,
      relative,
      qualityStatus,
      isCached,
      dataOrigin,
      sourceInterface,
      isLoading,
      isLoadingDockData,
      isFetchingIntraday,
      exchangeTz,
      intradayRetentionDays,
      lastLoadedAt,
      hasLocalMarketData,
      barsForSymbol,
      security,
      latestIndicator,
      viewKey,
      loadMarket,
      loadDockData,
      handleFetchIntraday,
      refreshMarketSnapshot,
    ],
  );
}
