import React, { useEffect, useMemo, useRef, useState } from 'react';
import {
  X,
  Download,
  CalendarClock,
  TriangleAlert,
  RefreshCw,
  Search,
  Check,
  ChevronDown,
  ChevronRight,
  Sparkles,
  Layers,
  Activity,
  SlidersHorizontal,
} from 'lucide-react';
import {
  createAcquisitionTask,
  fetchAcquisitionPools,
  fetchSecurities,
  fetchSecurityRegionCounts,
  preflightAcquisition,
  registerOnlineSecurity,
  resolveOnlineSecurities,
  syncRegionCatalog,
} from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useDelayedLoading } from '../hooks/useDelayedLoading';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { formatSecurityDisplayName } from '../lib/format';
import {
  LISTING_REGIONS,
  classifyListingRegion,
} from '../lib/listingRegion';
import {
  DEFAULT_POOL_MEMBERS,
  applyPresetSelection,
  dedupeUpperSymbols,
  reconcilePoolPreflightSymbols,
  toggleAllSelection,
  toggleManualSymbolSelection,
  type SelectionState,
} from '../lib/selectionState';
import { SmartProgressBar } from './SmartProgressBar';
import { useI18n } from '../i18n/I18nContext';
import type {
  AcquisitionDateMode,
  AcquisitionPoolName,
  AcquisitionPreflightResponse,
  AcquisitionPresetRange,
  ListingRegion,
  Security,
  WatchlistItem,
} from '../types';

interface DataUpdateDialogProps {
  isOpen: boolean;
  onClose: () => void;
  currentSymbol: string;
  initialSymbols?: string[] | null;
  securities?: Security[];
  watchlist?: WatchlistItem[];
  onTaskCreated: (taskId: string) => void;
  onCatalogUpdated?: (items: Security[]) => void;
  onOpenProviders?: () => void;
  onOpenMonitor?: () => void;
  activeTaskCount?: number;
}

const FALLBACK_SECURITIES: Security[] = [
  { symbol: '600519.SH', name: '贵州茅台', en_name: 'Kweichow Moutai', pinyin_initials: 'gzmt', industry: '白酒', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
  { symbol: '000858.SZ', name: '五粮液', en_name: 'Wuliangye', pinyin_initials: 'wly', industry: '白酒', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
  { symbol: '300750.SZ', name: '宁德时代', en_name: 'CATL', pinyin_initials: 'ndsd', industry: '新能源', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
  { symbol: '601318.SH', name: '中国平安', en_name: 'Ping An', pinyin_initials: 'zgpa', industry: '金融保险', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
  { symbol: '600036.SH', name: '招商银行', en_name: 'China Merchants Bank', pinyin_initials: 'zsyh', industry: '银行', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
  { symbol: '000001.SZ', name: '平安银行', en_name: 'Ping An Bank', pinyin_initials: 'payh', industry: '银行', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
  { symbol: '000333.SZ', name: '美的集团', en_name: 'Midea Group', pinyin_initials: 'mdjt', industry: '家电', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
  { symbol: '002594.SZ', name: '比亚迪', en_name: 'BYD', pinyin_initials: 'byd', industry: '新能源汽车', market: 'CN_A', asset_type: 'stock', listing_status: 'listed', currency: 'CNY' },
];

function poolLabelKey(
  id: AcquisitionPoolName,
):
  | 'update.poolWatchlist'
  | 'update.poolHs300'
  | 'update.poolZz500'
  | 'update.poolCyb50'
  | 'update.poolHkCore'
  | 'update.poolUsTech'
  | 'update.poolTwCore'
  | 'update.poolJpCore'
  | 'update.poolKrCore'
  | 'update.poolGlobalIndices' {
  if (id === 'watchlist') return 'update.poolWatchlist';
  if (id === 'hs300') return 'update.poolHs300';
  if (id === 'zz500') return 'update.poolZz500';
  if (id === 'cyb50') return 'update.poolCyb50';
  if (id === 'hk_core') return 'update.poolHkCore';
  if (id === 'us_tech') return 'update.poolUsTech';
  if (id === 'tw_core') return 'update.poolTwCore';
  if (id === 'jp_core') return 'update.poolJpCore';
  if (id === 'kr_core') return 'update.poolKrCore';
  return 'update.poolGlobalIndices';
}

function presetLabelKey(id: AcquisitionPresetRange): 'update.preset3m' | 'update.preset1y' | 'update.preset3y' | 'update.preset5y' {
  if (id === '3m') return 'update.preset3m';
  if (id === '1y') return 'update.preset1y';
  if (id === '3y') return 'update.preset3y';
  return 'update.preset5y';
}

const POOL_OPTIONS: AcquisitionPoolName[] = [
  'watchlist',
  'global_indices',
  'hs300',
  'zz500',
  'cyb50',
  'hk_core',
  'us_tech',
  'tw_core',
  'jp_core',
  'kr_core',
];

const PRESET_OPTIONS: Array<{ id: AcquisitionPresetRange; days: number }> = [
  { id: '3m', days: 92 },
  { id: '1y', days: 365 },
  { id: '3y', days: 1095 },
  { id: '5y', days: 1825 },
];

function isoDate(d: Date): string {
  return d.toISOString().slice(0, 10);
}

export const DataUpdateDialog: React.FC<DataUpdateDialogProps> = ({
  isOpen,
  onClose,
  currentSymbol,
  initialSymbols,
  securities = [],
  watchlist = [],
  onTaskCreated,
  onCatalogUpdated,
  onOpenProviders,
  onOpenMonitor,
  activeTaskCount = 0,
}) => {
  const { locale, t } = useI18n();
  const [dateMode, setDateMode] = useState<AcquisitionDateMode>('smart_incremental');
  const [presetRange, setPresetRange] = useState<AcquisitionPresetRange>('1y');
  const [customStart, setCustomStart] = useState<string>(() => {
    const d = new Date();
    d.setFullYear(d.getFullYear() - 1);
    return isoDate(d);
  });
  const [customEnd, setCustomEnd] = useState<string>(() => isoDate(new Date()));
  const [showCustomDates, setShowCustomDates] = useState(false);

  const [selection, setSelection] = useState<SelectionState>(() => ({
    scope: 'symbols',
    poolName: undefined,
    allSecuritiesFlag: false,
    selectedSymbols: dedupeUpperSymbols([currentSymbol]),
  }));
  const [selectedRegion, setSelectedRegion] = useState<ListingRegion>('CN');
  const [poolMembersMap, setPoolMembersMap] = useState<Record<string, string[]>>({
    ...DEFAULT_POOL_MEMBERS,
  });

  const { scope, poolName, selectedSymbols, allSecuritiesFlag } = selection;

  const [searchQuery, setSearchQuery] = useState('');
  const [remoteSecurities, setRemoteSecurities] = useState<Security[]>([]);
  const [serverRegionCounts, setServerRegionCounts] = useState<Record<ListingRegion, number> | null>(
    null,
  );
  const loadedRegionsRef = useRef<Set<ListingRegion>>(new Set());
  const [catalogSyncing, setCatalogSyncing] = useState(false);
  const [catalogNotice, setCatalogNotice] = useState<string | null>(null);
  const [onlineLoading, setOnlineLoading] = useState(false);
  const [onlineResults, setOnlineResults] = useState<
    import('../types').OnlineSecurityCandidate[] | null
  >(null);
  const [onlineBusySymbol, setOnlineBusySymbol] = useState<string | null>(null);
  const [provider, setProvider] = useState<'auto' | 'akshare' | 'baostock' | 'yahoo'>('auto');
  const [force, setForce] = useState(false);

  const [preflight, setPreflight] = useState<AcquisitionPreflightResponse | null>(null);
  const [preflightLoading, setPreflightLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);
  const showPreflightSlowProgress = useDelayedLoading(isOpen && preflightLoading, 250, 280);
  const showCatalogSlowProgress = useDelayedLoading(isOpen && catalogSyncing, 250, 280);
  const searchInputRef = useRef<HTMLInputElement | null>(null);
  const listViewportRef = useRef<HTMLDivElement | null>(null);
  const [scrollTop, setScrollTop] = useState(0);
  const [viewportHeight, setViewportHeight] = useState(210);
  const [rowHeightPx, setRowHeightPx] = useState(34);

  useModalBehavior(isOpen, onClose);

  // Merge catalog + watchlist + fallback securities into a deduplicated searchable directory
  const catalogList = useMemo(() => {
    const map = new Map<string, Security>();
    const addSec = (sec: Security) => {
      const sym = sec.symbol.toUpperCase().trim();
      if (!sym) return;
      const existing = map.get(sym);
      if (!existing) {
        map.set(sym, { ...sec, symbol: sym });
      } else {
        map.set(sym, {
          ...existing,
          name: sec.name || existing.name,
          en_name: sec.en_name || existing.en_name,
          pinyin_initials: sec.pinyin_initials || existing.pinyin_initials,
          industry: sec.industry || existing.industry,
          listed_date: sec.listed_date || existing.listed_date,
        });
      }
    };

    for (const s of securities) addSec(s);
    for (const s of remoteSecurities) addSec(s);
    for (const w of watchlist) {
      addSec({
        symbol: w.symbol,
        name: w.name || w.symbol,
        market: (w.market as Security['market']) || 'CN_A',
        asset_type: 'stock',
        listing_status: 'listed',
        currency: w.symbol.endsWith('.HK') ? 'HKD' : 'CNY',
      });
    }
    if (map.size === 0) {
      for (const s of FALLBACK_SECURITIES) addSec(s);
    }
    if (!map.has(currentSymbol.toUpperCase())) {
      addSec({
        symbol: currentSymbol.toUpperCase(),
        name: currentSymbol.toUpperCase(),
        market: currentSymbol.endsWith('.HK') ? 'CN_HK' : 'CN_A',
        asset_type: 'stock',
        listing_status: 'listed',
        currency: currentSymbol.endsWith('.HK') ? 'HKD' : 'CNY',
      });
    }
    return Array.from(map.values());
  }, [securities, remoteSecurities, watchlist, currentSymbol]);

  useEffect(() => {
    if (!isOpen) return;
    setError(null);
    setCatalogNotice(null);
    setSubmitting(false);
    setSearchQuery('');
    setScrollTop(0);
    setDateMode('smart_incremental');
    setShowCustomDates(false);
    setSelectedRegion('CN');
    const nextSymbols =
      initialSymbols && initialSymbols.length > 0
        ? dedupeUpperSymbols(initialSymbols)
        : dedupeUpperSymbols([currentSymbol]);
    setSelection({
      scope: 'symbols',
      poolName: undefined,
      allSecuritiesFlag: false,
      selectedSymbols: nextSymbols,
    });
    const timer = window.setTimeout(() => searchInputRef.current?.focus(), 40);
    return () => window.clearTimeout(timer);
  }, [isOpen, initialSymbols, currentSymbol]);

  // Measure virtual row height & scrollable viewport once dialog renders
  useEffect(() => {
    if (!isOpen) return;
    const measure = () => {
      const rootFs = parseFloat(getComputedStyle(document.documentElement).fontSize) || 14;
      setRowHeightPx(Math.max(30, Math.round(rootFs * 2.38)));
      if (listViewportRef.current && listViewportRef.current.clientHeight > 0) {
        setViewportHeight(listViewportRef.current.clientHeight);
      }
    };
    measure();
    const el = listViewportRef.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [isOpen]);

  const mergeRemoteItems = (prev: Security[], incoming: Security[]): Security[] => {
    if (incoming.length === 0) return prev;
    const bySym = new Map<string, Security>();
    for (const s of prev) bySym.set(s.symbol.toUpperCase().trim(), s);
    for (const s of incoming) {
      const key = s.symbol.toUpperCase().trim();
      if (!key) continue;
      bySym.set(key, { ...s, symbol: key });
    }
    return Array.from(bySym.values());
  };

  // Load authoritative region counts & preset pools on dialog open
  useEffect(() => {
    if (!isOpen) return;
    let alive = true;
    loadedRegionsRef.current.clear();
    fetchSecurityRegionCounts()
      .then((res) => {
        if (!alive || !res?.region_counts) return;
        setServerRegionCounts({
          CN: Number(res.region_counts.CN ?? 0),
          HK: Number(res.region_counts.HK ?? 0),
          TW: Number(res.region_counts.TW ?? 0),
          JP: Number(res.region_counts.JP ?? 0),
          KR: Number(res.region_counts.KR ?? 0),
          US: Number(res.region_counts.US ?? 0),
        });
      })
      .catch(() => {
        /* retain local fallback counts */
      });
    fetchAcquisitionPools()
      .then((res) => {
        if (!alive || !res?.pools) return;
        setPoolMembersMap((prev) => ({
          ...prev,
          ...res.pools,
        }));
      })
      .catch(() => {
        /* retain default fallback pool definitions */
      });
    return () => {
      alive = false;
    };
  }, [isOpen]);

  // Fetch full non-truncated region catalog lazily per active region tab (supports >12,900 US stocks)
  useEffect(() => {
    if (!isOpen) return;
    if (loadedRegionsRef.current.has(selectedRegion)) return;
    let alive = true;
    fetchSecurities(undefined, undefined, 25000, selectedRegion)
      .then((res) => {
        if (!alive) return;
        loadedRegionsRef.current.add(selectedRegion);
        if (res?.region_counts) {
          setServerRegionCounts({
            CN: Number(res.region_counts.CN ?? 0),
            HK: Number(res.region_counts.HK ?? 0),
            TW: Number(res.region_counts.TW ?? 0),
            JP: Number(res.region_counts.JP ?? 0),
            KR: Number(res.region_counts.KR ?? 0),
            US: Number(res.region_counts.US ?? 0),
          });
        }
        if (res?.items && res.items.length > 0) {
          setRemoteSecurities((prev) => {
            const next = mergeRemoteItems(prev, res.items);
            onCatalogUpdated?.(next);
            return next;
          });
        }
      })
      .catch(() => {
        /* ignore background region catalog fetch failure */
      });
    return () => {
      alive = false;
    };
  }, [isOpen, selectedRegion, onCatalogUpdated]);

  useEffect(() => {
    setOnlineResults(null);
  }, [searchQuery]);

  const handleRefreshCatalog = async () => {
    if (catalogSyncing) return;
    setCatalogSyncing(true);
    setCatalogNotice(null);
    setError(null);
    try {
      const syncRes = await syncRegionCatalog(selectedRegion);
      const [listRes, countsRes] = await Promise.all([
        fetchSecurities(undefined, undefined, 25000, selectedRegion),
        fetchSecurityRegionCounts(),
      ]);
      if (countsRes?.region_counts) {
        setServerRegionCounts({
          CN: Number(countsRes.region_counts.CN ?? 0),
          HK: Number(countsRes.region_counts.HK ?? 0),
          TW: Number(countsRes.region_counts.TW ?? 0),
          JP: Number(countsRes.region_counts.JP ?? 0),
          KR: Number(countsRes.region_counts.KR ?? 0),
          US: Number(countsRes.region_counts.US ?? 0),
        });
      }
      if (listRes?.items) {
        loadedRegionsRef.current.add(selectedRegion);
        setRemoteSecurities((prev) => {
          const next = mergeRemoteItems(prev, listRes.items);
          onCatalogUpdated?.(next);
          return next;
        });
      }
      setCatalogNotice(
        t('update.catalogSyncNotice', {
          source: syncRes.source,
          count: syncRes.synced_count,
        }),
      );
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setCatalogSyncing(false);
    }
  };

  const handleResolveOnline = async () => {
    const q = searchQuery.trim();
    if (!q || onlineLoading) return;
    setOnlineLoading(true);
    setError(null);
    try {
      const res = await resolveOnlineSecurities(q, 10);
      setOnlineResults(res.items ?? []);
    } catch (err) {
      setError(parseApiError(err, locale));
      setOnlineResults([]);
    } finally {
      setOnlineLoading(false);
    }
  };

  const handleRegisterAndSelectOnline = async (
    cand: import('../types').OnlineSecurityCandidate,
  ) => {
    if (onlineBusySymbol) return;
    setOnlineBusySymbol(cand.symbol);
    setError(null);
    try {
      let registeredSec: Security | undefined;
      if (!cand.in_local_catalog) {
        const res = await registerOnlineSecurity({
          symbol: cand.symbol,
          name: cand.name,
          en_name: cand.en_name,
          region: cand.region,
          exchange: cand.exchange,
          currency: cand.currency,
          asset_type: cand.asset_type,
        });
        registeredSec = res.security;
      }
      const nextSec: Security = registeredSec ?? {
        symbol: cand.symbol,
        name: cand.name,
        en_name: cand.en_name,
        market: cand.market,
        region: cand.region,
        exchange: cand.exchange,
        asset_type: cand.asset_type,
        listing_status: 'listed',
        currency: cand.currency,
      };
      setRemoteSecurities((prev) => {
        const next = mergeRemoteItems(prev, [nextSec]);
        onCatalogUpdated?.(next);
        return next;
      });
      if (!cand.in_local_catalog) {
        setServerRegionCounts((prev) =>
          prev ? { ...prev, [cand.region]: (prev[cand.region] ?? 0) + 1 } : prev,
        );
      }
      setSelectedRegion(cand.region);
      setSelection((prev) =>
        prev.selectedSymbols.includes(nextSec.symbol)
          ? prev
          : toggleManualSymbolSelection(prev, nextSec.symbol),
      );
      setCatalogNotice(
        t('update.onlineRegisteredNotice', {
          symbol: nextSec.symbol,
          name: nextSec.name,
        }),
      );
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setOnlineBusySymbol(null);
    }
  };

  const regionCounts = useMemo(() => {
    const counts: Record<ListingRegion, number> = {
      CN: 0,
      HK: 0,
      TW: 0,
      JP: 0,
      KR: 0,
      US: 0,
    };
    for (const sec of catalogList) {
      counts[classifyListingRegion(sec.symbol, sec.market, sec.region)] += 1;
    }
    if (serverRegionCounts) {
      for (const reg of ['CN', 'HK', 'TW', 'JP', 'KR', 'US'] as ListingRegion[]) {
        counts[reg] = Math.max(counts[reg], serverRegionCounts[reg] ?? 0);
      }
    }
    return counts;
  }, [catalogList, serverRegionCounts]);

  const regionCatalog = useMemo(
    () =>
      catalogList.filter(
        (sec) => classifyListingRegion(sec.symbol, sec.market, sec.region) === selectedRegion,
      ),
    [catalogList, selectedRegion],
  );

  const filteredCatalog = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return regionCatalog;
    return regionCatalog.filter((sec) => {
      return (
        sec.symbol.toLowerCase().includes(q) ||
        sec.name.toLowerCase().includes(q) ||
        (sec.en_name ?? '').toLowerCase().includes(q) ||
        (sec.pinyin_initials ?? '').toLowerCase().includes(q) ||
        (sec.industry ?? '').toLowerCase().includes(q)
      );
    });
  }, [regionCatalog, searchQuery]);

  const computedDates = useMemo(() => {
    if (dateMode === 'custom') {
      return { start: customStart, end: customEnd };
    }
    const end = new Date();
    const start = new Date(end);
    if (dateMode === 'all_history') {
      start.setFullYear(1990, 11, 19);
    } else if (dateMode === 'preset') {
      const days = PRESET_OPTIONS.find((p) => p.id === presetRange)?.days ?? 365;
      start.setDate(start.getDate() - days);
    } else {
      start.setFullYear(start.getFullYear() - 1);
    }
    return { start: isoDate(start), end: isoDate(end) };
  }, [dateMode, presetRange, customStart, customEnd]);

  // Live preflight estimation
  useEffect(() => {
    if (!isOpen) return;
    if ((scope === 'symbols' || scope === 'watchlist') && selectedSymbols.length === 0) {
      setPreflight(null);
      return;
    }
    let alive = true;
    const reqScope = scope;
    const reqPool = poolName;
    const timer = window.setTimeout(() => {
      setPreflightLoading(true);
      preflightAcquisition({
        scope: reqScope,
        pool_name: reqScope === 'pool' ? reqPool : undefined,
        symbols: reqScope === 'symbols' ? selectedSymbols : [],
        timeframe: '1d',
        date_mode: dateMode,
        preset_range: dateMode === 'preset' ? presetRange : undefined,
        start_date: dateMode === 'custom' ? computedDates.start : undefined,
        end_date: dateMode === 'custom' ? computedDates.end : undefined,
      })
        .then((res) => {
          if (!alive) return;
          setPreflight(res);
          if (
            (reqScope === 'pool' || reqScope === 'watchlist') &&
            res.resolved_symbols &&
            res.resolved_symbols.length > 0
          ) {
            setSelection((prev) => {
              if (prev.scope !== reqScope || prev.poolName !== reqPool) return prev;
              return reconcilePoolPreflightSymbols(prev, res.resolved_symbols);
            });
          }
        })
        .catch(() => {
          if (alive) setPreflight(null);
        })
        .finally(() => {
          if (alive) setPreflightLoading(false);
        });
    }, 180);

    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [isOpen, scope, poolName, selectedSymbols, dateMode, presetRange, computedDates]);

  if (!isOpen) return null;

  const selectedSet = new Set(selectedSymbols.map((s) => s.toUpperCase()));
  const visibleSymbols = filteredCatalog.map((s) => s.symbol);
  const isFullUnfilteredCatalog =
    selectedRegion === 'CN' &&
    searchQuery.trim().length === 0 &&
    regionCatalog.length === catalogList.length;
  const allVisibleChecked = isFullUnfilteredCatalog
    ? allSecuritiesFlag ||
      (catalogList.length > 0 && catalogList.every((s) => selectedSet.has(s.symbol)))
    : visibleSymbols.length > 0 && visibleSymbols.every((sym) => selectedSet.has(sym));

  const resetCatalogScroll = () => {
    setScrollTop(0);
    if (listViewportRef.current) {
      listViewportRef.current.scrollTop = 0;
    }
  };

  const handleToggleAllRight = () => {
    setSelection((prev) =>
      toggleAllSelection(prev, {
        visibleSymbols,
        catalogSymbols: catalogList.map((s) => s.symbol),
        isFullUnfilteredCatalog,
      }),
    );
  };

  const handleToggleSymbol = (sym: string) => {
    setSelection((prev) => toggleManualSymbolSelection(prev, sym));
  };

  const handleSelectPool = (pid: 'current' | AcquisitionPoolName) => {
    const wlSyms = watchlist.map((w) => w.symbol.toUpperCase());
    setSelection(applyPresetSelection(pid, currentSymbol, poolMembersMap, wlSyms));
    if (pid === 'current') {
      setSelectedRegion(classifyListingRegion(currentSymbol));
    } else if (pid === 'hs300' || pid === 'zz500' || pid === 'cyb50' || pid === 'global_indices') {
      setSelectedRegion('CN');
    } else if (pid === 'hk_core') {
      setSelectedRegion('HK');
    } else if (pid === 'us_tech') {
      setSelectedRegion('US');
    } else if (pid === 'tw_core') {
      setSelectedRegion('TW');
    } else if (pid === 'jp_core') {
      setSelectedRegion('JP');
    } else if (pid === 'kr_core') {
      setSelectedRegion('KR');
    }
    resetCatalogScroll();
  };

  const handleSelectAllHistoryMode = () => {
    setDateMode('all_history');
    setShowCustomDates(false);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (scope === 'symbols' && selectedSymbols.length === 0) {
      setError({
        code: 'INVALID_REQUEST',
        title: t('update.noSymbolTitle'),
        message: t('update.noSymbolMsg'),
        actionKind: 'none',
      });
      return;
    }

    setSubmitting(true);
    setError(null);
    try {
      const res = await createAcquisitionTask({
        scope,
        pool_name: scope === 'pool' || scope === 'watchlist' ? poolName : undefined,
        symbols: scope === 'symbols' ? selectedSymbols : [],
        timeframe: '1d',
        date_mode: dateMode,
        preset_range: dateMode === 'preset' ? presetRange : undefined,
        start_date: dateMode === 'custom' ? computedDates.start : undefined,
        end_date: dateMode === 'custom' ? computedDates.end : undefined,
        provider_preference: provider,
        force_refresh: force,
        task_type: 'acquisition',
        compute_device: 'auto',
      });
      onTaskCreated(res.task_id);
      onClose();
    } catch (err) {
      const friendly = parseApiError(err, locale);
      setError(friendly);
    } finally {
      setSubmitting(false);
    }
  };

  const effectiveCount =
    scope === 'all'
      ? preflight?.resolved_symbol_count ?? catalogList.length
      : selectedSymbols.length;

  const activeRegionLabel = t(`update.region.${selectedRegion}`);

  return (
    <div className="scrim" onClick={onClose} role="dialog" aria-modal="true" aria-label={t('update.dialogAria')}>
      <form className="dialog dialog--dual" onClick={(e) => e.stopPropagation()} onSubmit={handleSubmit}>
        <div className="dialog__head">
          <div className="flex items-center gap-2">
            <Download size={14} style={{ color: 'var(--accent)' }} />
            <div className="flex flex-col">
              <span className="eyebrow">{t('update.eyebrow')}</span>
              <h2 className="text-[0.88rem] font-semibold text-warm-900">{t('update.title')}</h2>
            </div>
          </div>
          <div className="flex items-center gap-2">
            {onOpenMonitor && (
              <button
                type="button"
                className="dialog-top-entry relative"
                data-testid="dialog-open-monitor"
                onClick={() => {
                  onClose();
                  onOpenMonitor();
                }}
                title={t('update.monitorTitle')}
              >
                <Activity size={12} style={activeTaskCount > 0 ? { color: 'var(--accent)' } : undefined} />
                <span>{t('update.monitorBtn')}</span>
                {activeTaskCount > 0 && (
                  <span
                    className="inline-block h-1.5 w-1.5 rounded-full"
                    style={{ background: 'var(--accent)' }}
                  />
                )}
              </button>
            )}
            {onOpenProviders && (
              <button
                type="button"
                className="dialog-top-entry"
                data-testid="dialog-open-providers"
                onClick={() => {
                  onClose();
                  onOpenProviders();
                }}
                title={t('update.providersTitle')}
              >
                <SlidersHorizontal size={12} />
                <span>{t('update.providersBtn')}</span>
              </button>
            )}
            <button type="button" className="icon-btn" onClick={onClose} aria-label={t('update.closeAria')}>
              <X size={14} />
            </button>
          </div>
        </div>

        <div className="dual-pane">
          <div className="dual-pane__left">
            <button
              type="button"
              className="all-action-btn"
              data-active={dateMode === 'all_history'}
              onClick={handleSelectAllHistoryMode}
            >
              <span className="flex items-center gap-2">
                <Sparkles size={13} style={{ color: 'var(--accent)' }} />
                <span>{t('update.allHistoryBtn')}</span>
              </span>
              <span className="chk-box" data-checked={dateMode === 'all_history'}>
                {dateMode === 'all_history' && <Check size={11} strokeWidth={3} />}
              </span>
            </button>

            <div className="field">
              <span className="eyebrow">{t('update.strategyLabel')}</span>
              <div className="grid grid-cols-3 gap-1.5">
                <button
                  type="button"
                  className="range-chip col-span-2"
                  data-active={dateMode === 'smart_incremental'}
                  onClick={() => {
                    setDateMode('smart_incremental');
                    setShowCustomDates(false);
                  }}
                >
                  <span className="flex items-center gap-1 font-medium">
                    <CalendarClock size={11} /> {t('update.smartIncTitle')}
                  </span>
                  <span className="range-chip__hint">{t('update.smartIncHint')}</span>
                </button>
                {PRESET_OPTIONS.map((p) => (
                  <button
                    type="button"
                    key={p.id}
                    className="range-chip"
                    data-active={dateMode === 'preset' && presetRange === p.id}
                    onClick={() => {
                      setDateMode('preset');
                      setPresetRange(p.id);
                      setShowCustomDates(false);
                    }}
                  >
                    <span className="font-medium">{t(presetLabelKey(p.id))}</span>
                    <span className="range-chip__hint">{p.id.toUpperCase()}</span>
                  </button>
                ))}
              </div>
            </div>

            <div>
              <button
                type="button"
                className="flex w-full items-center justify-between text-[0.68rem] text-warm-500 hover:text-warm-900"
                onClick={() => {
                  const next = !showCustomDates;
                  setShowCustomDates(next);
                  if (next) setDateMode('custom');
                }}
              >
                <span className="flex items-center gap-1">
                  {showCustomDates ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                  {t('update.customDatesToggle')}
                </span>
                <span className="num text-[0.62rem]">
                  {computedDates.start} → {computedDates.end}
                </span>
              </button>

              {showCustomDates && (
                <div className="mt-1.5 grid grid-cols-2 gap-1.5 rounded-[0.45rem] border border-warm-200 bg-warm-100 p-2">
                  <label className="field">
                    <span className="text-[0.62rem] text-warm-500">{t('update.startDate')}</span>
                    <input
                      type="date"
                      className="input num py-1 text-[0.68rem]"
                      value={customStart}
                      onChange={(e) => {
                        setDateMode('custom');
                        setCustomStart(e.target.value);
                      }}
                    />
                  </label>
                  <label className="field">
                    <span className="text-[0.62rem] text-warm-500">{t('update.endDate')}</span>
                    <input
                      type="date"
                      className="input num py-1 text-[0.68rem]"
                      value={customEnd}
                      onChange={(e) => {
                        setDateMode('custom');
                        setCustomEnd(e.target.value);
                      }}
                    />
                  </label>
                  <label className="field">
                    <span className="text-[0.62rem] text-warm-500">{t('update.prefProvider')}</span>
                    <select
                      className="select py-1 text-[0.68rem]"
                      value={provider}
                      onChange={(e) => setProvider(e.target.value as 'auto' | 'akshare' | 'baostock' | 'yahoo')}
                    >
                      <option value="auto">{t('update.providerAuto')}</option>
                      <option value="akshare">{t('update.providerAkshare')}</option>
                      <option value="baostock">{t('update.providerBaostock')}</option>
                      <option value="yahoo">{t('update.providerYahoo')}</option>
                    </select>
                  </label>
                  <label className="flex items-end gap-1.5 pb-1 text-[0.66rem] text-warm-600 cursor-pointer">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={force}
                      onChange={(e) => setForce(e.target.checked)}
                    />
                    {t('update.forceOverwrite')}
                  </label>
                </div>
              )}
            </div>

            <div className="field">
              <span className="eyebrow">{t('update.poolSection')}</span>
              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  className="pool-chip"
                  data-testid="pool-chip-current"
                  data-active={
                    scope === 'symbols' &&
                    selectedSymbols.length === 1 &&
                    selectedSymbols[0] === currentSymbol.toUpperCase()
                  }
                  onClick={() => handleSelectPool('current')}
                >
                  {t('update.poolCurrent', { symbol: currentSymbol })}
                </button>
                {POOL_OPTIONS.map((pool) => (
                  <button
                    type="button"
                    key={pool}
                    className="pool-chip"
                    data-testid={`pool-chip-${pool}`}
                    data-active={
                      (scope === 'pool' && poolName === pool) ||
                      (scope === 'watchlist' && pool === 'watchlist')
                    }
                    onClick={() => handleSelectPool(pool)}
                  >
                    <Layers size={10} />
                    {t(poolLabelKey(pool))}
                  </button>
                ))}
              </div>
            </div>

            <div className="rounded-[0.52rem] border border-warm-200 bg-warm-100 px-2.5 py-2 text-[0.68rem]">
              <div className="flex items-center justify-between">
                <span className="eyebrow">{t('update.preflightEyebrow')}</span>
                {preflightLoading && <RefreshCw size={10} className="spin text-warm-400" />}
              </div>
              <SmartProgressBar
                active={showPreflightSlowProgress}
                variant="inline"
                className="mt-1.5"
                label={t('update.preflightProgress')}
                testId="preflight-slow-progress"
              />
              <div className="mt-1 grid grid-cols-3 gap-2 num">
                <div>
                  <div className="text-[0.6rem] text-warm-400">{t('update.preflightNeedUpToDate')}</div>
                  <div className="font-semibold text-warm-900">
                    {preflight ? `${preflight.symbols_needing_update} / ${preflight.already_up_to_date_count}` : `${effectiveCount} / 0`}
                  </div>
                </div>
                <div>
                  <div className="text-[0.6rem] text-warm-400">{t('update.preflightLaneLabel')}</div>
                  <div className="font-semibold" style={{ color: 'var(--accent)' }}>
                    {preflight?.recommended_lane === 'fast_snapshot'
                      ? t('update.laneFast')
                      : preflight?.recommended_lane === 'slow_history_lane'
                        ? t('update.laneSlow')
                        : t('update.laneStandard')}
                  </div>
                </div>
                <div>
                  <div className="text-[0.6rem] text-warm-400">{t('update.preflightEtaLabel')}</div>
                  <div className="font-semibold text-warm-900">
                    {preflight ? `~${preflight.estimated_minutes} min` : t('update.preflightEstimating')}
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div className="dual-pane__right">
            <div className="flex items-center gap-1.5">
              <button
                type="button"
                className="all-action-btn flex-1"
                data-active={allVisibleChecked}
                onClick={handleToggleAllRight}
              >
                <span className="flex items-center gap-2">
                  <span className="chk-box" data-checked={allVisibleChecked}>
                    {allVisibleChecked && <Check size={11} strokeWidth={3} />}
                  </span>
                  <span>
                    {searchQuery.trim()
                      ? t('update.allFiltered', { count: filteredCatalog.length })
                      : selectedRegion !== 'CN' || regionCatalog.length !== catalogList.length
                        ? t('update.allRegionCatalog', {
                            region: activeRegionLabel,
                            count: regionCatalog.length,
                          })
                        : t('update.allCatalog', { count: catalogList.length })}
                  </span>
                </span>
                <span className="num text-[0.66rem] text-warm-500" data-testid="right-selected-count">
                  {scope === 'all'
                    ? t('update.selectedAllCount', { count: effectiveCount })
                    : t('update.selectedCount', { count: selectedSymbols.length })}
                </span>
              </button>
              <button
                type="button"
                className="btn btn--ghost h-[2.15rem] shrink-0 px-2.5 text-[0.68rem]"
                disabled={catalogSyncing}
                onClick={() => void handleRefreshCatalog()}
                title={t('update.refreshCatalogTitle')}
              >
                <RefreshCw size={11} className={catalogSyncing ? 'spin' : undefined} />
                <span>{catalogSyncing ? t('update.refreshingCatalogBtn') : t('update.refreshCatalogBtn')}</span>
              </button>
            </div>

            <div
              className="region-bar"
              role="group"
              aria-label={t('update.regionGroupLabel')}
              data-testid="region-filter-bar"
            >
              {LISTING_REGIONS.map((reg) => {
                const active = selectedRegion === reg.id;
                return (
                  <button
                    key={reg.id}
                    type="button"
                    className="region-chip"
                    data-active={active}
                    data-region={reg.id}
                    data-testid={`region-btn-${reg.id}`}
                    onClick={() => {
                      setSelectedRegion(reg.id);
                      resetCatalogScroll();
                    }}
                    title={reg.exchangeTag}
                  >
                    <span>{t(`update.region.${reg.id}`)}</span>
                    <span className="region-chip__count">{regionCounts[reg.id]}</span>
                  </button>
                );
              })}
            </div>

            {catalogNotice && (
              <div className="text-[0.63rem]" style={{ color: 'var(--ok-ink)' }}>
                {catalogNotice}
              </div>
            )}
            <SmartProgressBar
              active={showCatalogSlowProgress}
              variant="inline"
              label={t('update.catalogSyncProgress')}
              testId="catalog-sync-slow-progress"
            />

            <div className="relative">
              <Search
                size={12}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-warm-400"
              />
              <input
                ref={searchInputRef}
                type="text"
                className="input pl-7 text-[0.72rem]"
                placeholder={t('update.searchPlaceholder')}
                value={searchQuery}
                onChange={(e) => {
                  setSearchQuery(e.target.value);
                  setScrollTop(0);
                  if (listViewportRef.current) {
                    listViewportRef.current.scrollTop = 0;
                  }
                }}
              />
            </div>

            <div
              ref={listViewportRef}
              className="catalog-scroll"
              role="listbox"
              aria-multiselectable="true"
              onScroll={(e) => setScrollTop(e.currentTarget.scrollTop)}
            >
              {filteredCatalog.length === 0 && !onlineResults ? (
                <div className="grid h-full place-items-center px-4 text-center text-[0.72rem] text-warm-500">
                  {t('update.emptyCatalogMatch')}
                </div>
              ) : (() => {
                const overscan = 8;
                const totalHeight = filteredCatalog.length * rowHeightPx;
                const startIndex = Math.max(0, Math.floor(scrollTop / rowHeightPx) - overscan);
                const visibleCount = Math.ceil(viewportHeight / rowHeightPx) + overscan * 2;
                const endIndex = Math.min(filteredCatalog.length, startIndex + visibleCount);
                const slice = filteredCatalog.slice(startIndex, endIndex);
                return (
                  <div style={{ height: totalHeight, position: 'relative' }}>
                    <div
                      style={{
                        position: 'absolute',
                        top: 0,
                        left: 0,
                        right: 0,
                        transform: `translateY(${startIndex * rowHeightPx}px)`,
                      }}
                    >
                      {slice.map((sec) => {
                        const checked = allSecuritiesFlag || selectedSet.has(sec.symbol);
                        const displayName = formatSecurityDisplayName(
                          sec.symbol,
                          sec.name,
                          sec.en_name,
                        );
                        const bare = sec.symbol.split('.')[0];
                        return (
                          <button
                            type="button"
                            key={sec.symbol}
                            className="catalog-row"
                            style={{ height: rowHeightPx }}
                            data-symbol={sec.symbol}
                            data-selected={checked}
                            onClick={() => handleToggleSymbol(sec.symbol)}
                          >
                            <span className="chk-box" data-checked={checked}>
                              {checked && <Check size={11} strokeWidth={3} />}
                            </span>
                            <span className="num w-[5.5rem] shrink-0 text-[0.72rem] font-semibold text-warm-900">
                              {sec.symbol}
                            </span>
                            <span className="min-w-0 flex-1 truncate text-[0.74rem] text-warm-800">
                              {displayName}
                              {sec.en_name &&
                              sec.en_name !== bare &&
                              sec.en_name !== displayName ? (
                                <span className="ml-2 text-[0.65rem] text-warm-400">
                                  {sec.en_name}
                                </span>
                              ) : null}
                            </span>
                            <span className="shrink-0 text-[0.64rem] text-warm-400">
                              {activeRegionLabel} · {sec.market}
                              {sec.industry ? ` · ${sec.industry}` : ''}
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  </div>
                );
              })()}
            </div>

            {searchQuery.trim().length >= 2 && (
              <div className="rounded-[0.45rem] border border-warm-200 bg-warm-100 px-2.5 py-1.5">
                <div className="flex items-center justify-between gap-2">
                  <button
                    type="button"
                    className="text-left text-[0.68rem] font-medium"
                    style={{ color: 'var(--accent)' }}
                    disabled={onlineLoading}
                    data-testid="dialog-online-resolve-btn"
                    onClick={() => void handleResolveOnline()}
                  >
                    {onlineLoading
                      ? t('update.onlineResolving')
                      : t('update.onlineResolveBtn', { query: searchQuery.trim() })}
                  </button>
                </div>
                {onlineResults && onlineResults.length === 0 && (
                  <div className="mt-1 text-[0.63rem] text-warm-400">
                    {t('update.onlineResolveEmpty')}
                  </div>
                )}
                {onlineResults && onlineResults.length > 0 && (
                  <div className="mt-1.5 flex max-h-[7.2rem] flex-col gap-1 overflow-y-auto">
                    {onlineResults.map((cand) => (
                      <button
                        type="button"
                        key={`dlg-online-${cand.symbol}`}
                        className="flex items-center justify-between rounded-[0.35rem] border border-warm-200 px-2 py-1 text-left text-[0.66rem] hover:bg-warm-200"
                        disabled={onlineBusySymbol === cand.symbol}
                        onClick={() => void handleRegisterAndSelectOnline(cand)}
                      >
                        <span className="truncate font-medium text-warm-900">
                          <span className="num mr-1.5">{cand.symbol}</span>
                          {cand.name}
                        </span>
                        <span className="ml-2 shrink-0 num text-[0.61rem]" style={{ color: 'var(--accent)' }}>
                          {cand.region}/{cand.currency} ·{' '}
                          {cand.in_local_catalog ? t('top.searchOnlineInCatalog') : t('update.onlineAddBtn')}
                        </span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            {error && (
              <div className="note note--danger">
                <TriangleAlert size={13} className="mt-0.5 shrink-0" />
                <div className="flex flex-1 flex-col gap-1">
                  <strong>{error.title}</strong>
                  <span>{error.message}</span>
                  {error.actionKind === 'open_provider_settings' && onOpenProviders && (
                    <button
                      type="button"
                      className="btn btn--ghost mt-1 self-start text-[0.66rem]"
                      onClick={() => {
                        onClose();
                        onOpenProviders();
                      }}
                    >
                      {t('update.openProvidersArrow')}
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="dialog__foot">
          <span className="mr-auto text-[0.68rem] text-warm-500" data-testid="dialog-footer-summary">
            {t('update.footerTarget')}{' '}
            <strong className="num text-warm-900" data-testid="footer-target-count">
              {t('update.footerUnitCount', { count: effectiveCount })}
            </strong>{' '}
            · {t('update.footerMode')}{' '}
            <strong className="text-warm-900">
              {dateMode === 'all_history'
                ? t('update.modeAllHistory')
                : dateMode === 'smart_incremental'
                  ? t('update.modeSmartInc')
                  : dateMode === 'preset'
                    ? presetRange.toUpperCase()
                    : t('update.modeCustom')}
            </strong>
          </span>
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            {t('update.cancelBtn')}
          </button>
          <button type="submit" className="btn btn--primary" disabled={submitting}>
            {submitting ? (
              <>
                <RefreshCw size={12} className="spin" /> {t('update.submitCreating')}
              </>
            ) : (
              <>
                <Download size={12} /> {t('update.submitStart')}
              </>
            )}
          </button>
        </div>
      </form>
    </div>
  );
};
