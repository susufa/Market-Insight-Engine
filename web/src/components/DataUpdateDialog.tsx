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
} from 'lucide-react';
import {
  createAcquisitionTask,
  fetchSecurities,
  preflightAcquisition,
  syncSecurityCatalog,
} from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import { formatSecurityDisplayName } from '../lib/format';
import type {
  AcquisitionDateMode,
  AcquisitionPoolName,
  AcquisitionPreflightResponse,
  AcquisitionPresetRange,
  AcquisitionScope,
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

const POOL_OPTIONS: Array<{ id: AcquisitionPoolName; label: string }> = [
  { id: 'watchlist', label: '全部自选' },
  { id: 'hs300', label: '沪深300' },
  { id: 'zz500', label: '中证500' },
  { id: 'cyb50', label: '创业板50' },
];

const PRESET_OPTIONS: Array<{ id: AcquisitionPresetRange; label: string; days: number }> = [
  { id: '3m', label: '近 3 个月', days: 92 },
  { id: '1y', label: '近 1 年', days: 365 },
  { id: '3y', label: '近 3 年', days: 1095 },
  { id: '5y', label: '近 5 年', days: 1825 },
];

function isoDate(d: Date): string {
  return d.toISOString().slice(0, 10);
}

function laneLabel(lane?: AcquisitionPreflightResponse['recommended_lane']): string {
  if (lane === 'fast_snapshot') return '极速快照通道';
  if (lane === 'slow_history_lane') return '多源历史慢通道';
  return '标准增量通道';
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
}) => {
  const [dateMode, setDateMode] = useState<AcquisitionDateMode>('smart_incremental');
  const [presetRange, setPresetRange] = useState<AcquisitionPresetRange>('1y');
  const [customStart, setCustomStart] = useState<string>(() => {
    const d = new Date();
    d.setFullYear(d.getFullYear() - 1);
    return isoDate(d);
  });
  const [customEnd, setCustomEnd] = useState<string>(() => isoDate(new Date()));
  const [showCustomDates, setShowCustomDates] = useState(false);

  const [scope, setScope] = useState<AcquisitionScope>('symbols');
  const [poolName, setPoolName] = useState<AcquisitionPoolName | undefined>(undefined);
  const [selectedSymbols, setSelectedSymbols] = useState<string[]>([currentSymbol]);
  const [allSecuritiesFlag, setAllSecuritiesFlag] = useState(false);

  const [searchQuery, setSearchQuery] = useState('');
  const [remoteSecurities, setRemoteSecurities] = useState<Security[]>([]);
  const [catalogSyncing, setCatalogSyncing] = useState(false);
  const [catalogNotice, setCatalogNotice] = useState<string | null>(null);
  const [provider, setProvider] = useState<'auto' | 'akshare' | 'baostock'>('auto');
  const [force, setForce] = useState(false);

  const [preflight, setPreflight] = useState<AcquisitionPreflightResponse | null>(null);
  const [preflightLoading, setPreflightLoading] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);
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
    setPoolName(undefined);
    setAllSecuritiesFlag(false);
    setScope('symbols');
    if (initialSymbols && initialSymbols.length > 0) {
      setSelectedSymbols(Array.from(new Set(initialSymbols.map((s) => s.toUpperCase().trim()))));
    } else {
      setSelectedSymbols([currentSymbol.toUpperCase()]);
    }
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

  // Load full market catalog on open so 5,500+ symbols search & scroll smoothly client-side
  useEffect(() => {
    if (!isOpen) return;
    let alive = true;
    fetchSecurities(undefined, undefined, 10000)
      .then((res) => {
        if (!alive || !res?.items) return;
        setRemoteSecurities(res.items);
        if (res.items.length > 0) onCatalogUpdated?.(res.items);
      })
      .catch(() => {
        /* ignore background catalog fetch failure */
      });
    return () => {
      alive = false;
    };
  }, [isOpen, onCatalogUpdated]);

  const handleRefreshCatalog = async () => {
    if (catalogSyncing) return;
    setCatalogSyncing(true);
    setCatalogNotice(null);
    setError(null);
    try {
      const syncRes = await syncSecurityCatalog('CN_A');
      const listRes = await fetchSecurities(undefined, undefined, 10000);
      if (listRes?.items) {
        setRemoteSecurities(listRes.items);
        onCatalogUpdated?.(listRes.items);
      }
      setCatalogNotice(`已从 ${syncRes.source} 同步 ${syncRes.synced_count} 只名录`);
    } catch (err) {
      setError(parseApiError(err));
    } finally {
      setCatalogSyncing(false);
    }
  };

  const filteredCatalog = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    if (!q) return catalogList;
    return catalogList.filter((sec) => {
      return (
        sec.symbol.toLowerCase().includes(q) ||
        sec.name.toLowerCase().includes(q) ||
        (sec.en_name ?? '').toLowerCase().includes(q) ||
        (sec.pinyin_initials ?? '').toLowerCase().includes(q) ||
        (sec.industry ?? '').toLowerCase().includes(q)
      );
    });
  }, [catalogList, searchQuery]);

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
    if (scope === 'symbols' && selectedSymbols.length === 0) {
      setPreflight(null);
      return;
    }
    let alive = true;
    const timer = window.setTimeout(() => {
      setPreflightLoading(true);
      preflightAcquisition({
        scope,
        pool_name: scope === 'pool' ? poolName : undefined,
        symbols: scope === 'symbols' ? selectedSymbols : [],
        timeframe: '1d',
        date_mode: dateMode,
        preset_range: dateMode === 'preset' ? presetRange : undefined,
        start_date: dateMode === 'custom' ? computedDates.start : undefined,
        end_date: dateMode === 'custom' ? computedDates.end : undefined,
      })
        .then((res) => {
          if (alive) setPreflight(res);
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
  const allVisibleChecked =
    allSecuritiesFlag ||
    (visibleSymbols.length > 0 && visibleSymbols.every((sym) => selectedSet.has(sym)));

  const handleToggleAllRight = () => {
    if (searchQuery.trim().length > 0) {
      setScope('symbols');
      setPoolName(undefined);
      setAllSecuritiesFlag(false);
      if (allVisibleChecked) {
        const drop = new Set(visibleSymbols);
        setSelectedSymbols((prev) => prev.filter((s) => !drop.has(s)));
      } else {
        setSelectedSymbols((prev) => Array.from(new Set([...prev, ...visibleSymbols])));
      }
      return;
    }

    if (allSecuritiesFlag) {
      setAllSecuritiesFlag(false);
      setScope('symbols');
      setPoolName(undefined);
      setSelectedSymbols([currentSymbol.toUpperCase()]);
    } else {
      setAllSecuritiesFlag(true);
      setScope('all');
      setPoolName(undefined);
      setSelectedSymbols(catalogList.map((s) => s.symbol));
    }
  };

  const handleToggleSymbol = (sym: string) => {
    const clean = sym.toUpperCase();
    setScope('symbols');
    setPoolName(undefined);
    setAllSecuritiesFlag(false);
    setSelectedSymbols((prev) =>
      prev.includes(clean) ? prev.filter((item) => item !== clean) : [...prev, clean],
    );
  };

  const handleSelectPool = (pid: AcquisitionPoolName) => {
    setAllSecuritiesFlag(false);
    if (pid === 'watchlist') {
      const wlSyms = watchlist.map((w) => w.symbol.toUpperCase());
      setScope('watchlist');
      setPoolName('watchlist');
      if (wlSyms.length > 0) setSelectedSymbols(wlSyms);
    } else {
      setScope('pool');
      setPoolName(pid);
    }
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
        title: '未选择任何标的',
        message: '请在右侧清单勾选至少 1 只证券代码，或点击顶部 ALL。',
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
      const friendly = parseApiError(err);
      setError(friendly);
    } finally {
      setSubmitting(false);
    }
  };

  const effectiveCount =
    scope === 'all'
      ? preflight?.resolved_symbol_count ?? catalogList.length
      : scope === 'pool' || scope === 'watchlist'
        ? preflight?.resolved_symbol_count ?? selectedSymbols.length
        : selectedSymbols.length;

  return (
    <div className="scrim" onClick={onClose} role="dialog" aria-modal="true" aria-label="更新行情数据">
      <form className="dialog dialog--dual" onClick={(e) => e.stopPropagation()} onSubmit={handleSubmit}>
        <div className="dialog__head">
          <div className="flex items-center gap-2">
            <Download size={14} style={{ color: 'var(--accent)' }} />
            <div className="flex flex-col">
              <span className="eyebrow">ACQUISITION · 双轨智能补齐引擎</span>
              <h2 className="text-[0.88rem] font-semibold text-warm-900">同步与补齐本地行情数据库</h2>
            </div>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
            <X size={14} />
          </button>
        </div>

        <div className="dual-pane">
          {/* 左栏：固定高度、无滚动条的时间与策略配置区 */}
          <div className="dual-pane__left">
            <button
              type="button"
              className="all-action-btn"
              data-active={dateMode === 'all_history'}
              onClick={handleSelectAllHistoryMode}
            >
              <span className="flex items-center gap-2">
                <Sparkles size={13} style={{ color: 'var(--accent)' }} />
                <span>ALL 全历史冷启动回填（自上市日起）</span>
              </span>
              <span className="chk-box" data-checked={dateMode === 'all_history'}>
                {dateMode === 'all_history' && <Check size={11} strokeWidth={3} />}
              </span>
            </button>

            <div className="field">
              <span className="eyebrow">回溯范围与增量策略</span>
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
                    <CalendarClock size={11} /> 智能增量补齐
                  </span>
                  <span className="range-chip__hint">仅拉取缺口 · 已覆盖自动跳过</span>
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
                    <span className="font-medium">{p.label}</span>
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
                  高级自定义日期与源通道
                </span>
                <span className="num text-[0.62rem]">
                  {computedDates.start} → {computedDates.end}
                </span>
              </button>

              {showCustomDates && (
                <div className="mt-1.5 grid grid-cols-2 gap-1.5 rounded-[0.45rem] border border-warm-200 bg-warm-100 p-2">
                  <label className="field">
                    <span className="text-[0.62rem] text-warm-500">起始日期</span>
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
                    <span className="text-[0.62rem] text-warm-500">结束日期</span>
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
                    <span className="text-[0.62rem] text-warm-500">优先源通道</span>
                    <select
                      className="select py-1 text-[0.68rem]"
                      value={provider}
                      onChange={(e) => setProvider(e.target.value as 'auto' | 'akshare' | 'baostock')}
                    >
                      <option value="auto">智能双源路由</option>
                      <option value="akshare">AKShare 主通道</option>
                      <option value="baostock">BaoStock 历史通道</option>
                    </select>
                  </label>
                  <label className="flex items-end gap-1.5 pb-1 text-[0.66rem] text-warm-600 cursor-pointer">
                    <input
                      type="checkbox"
                      className="checkbox"
                      checked={force}
                      onChange={(e) => setForce(e.target.checked)}
                    />
                    强制覆写已有 Parquet
                  </label>
                </div>
              )}
            </div>

            <div className="field">
              <span className="eyebrow">常用标的池一键选中</span>
              <div className="flex flex-wrap gap-1.5">
                <button
                  type="button"
                  className="pool-chip"
                  data-active={scope === 'symbols' && selectedSymbols.length === 1 && selectedSymbols[0] === currentSymbol.toUpperCase()}
                  onClick={() => {
                    setScope('symbols');
                    setPoolName(undefined);
                    setAllSecuritiesFlag(false);
                    setSelectedSymbols([currentSymbol.toUpperCase()]);
                  }}
                >
                  当前 · {currentSymbol}
                </button>
                {POOL_OPTIONS.map((pool) => (
                  <button
                    type="button"
                    key={pool.id}
                    className="pool-chip"
                    data-active={(scope === 'pool' && poolName === pool.id) || (scope === 'watchlist' && pool.id === 'watchlist')}
                    onClick={() => handleSelectPool(pool.id)}
                  >
                    <Layers size={10} />
                    {pool.label}
                  </button>
                ))}
              </div>
            </div>

            {/* 预检摘要卡片 */}
            <div className="rounded-[0.52rem] border border-warm-200 bg-warm-100 px-2.5 py-2 text-[0.68rem]">
              <div className="flex items-center justify-between">
                <span className="eyebrow">PREFLIGHT · 实时预检估计</span>
                {preflightLoading && <RefreshCw size={10} className="spin text-warm-400" />}
              </div>
              <div className="mt-1 grid grid-cols-3 gap-2 num">
                <div>
                  <div className="text-[0.6rem] text-warm-400">待更新 / 已齐</div>
                  <div className="font-semibold text-warm-900">
                    {preflight ? `${preflight.symbols_needing_update} / ${preflight.already_up_to_date_count}` : `${effectiveCount} / 0`}
                  </div>
                </div>
                <div>
                  <div className="text-[0.6rem] text-warm-400">执行轨道</div>
                  <div className="font-semibold" style={{ color: 'var(--accent)' }}>
                    {laneLabel(preflight?.recommended_lane)}
                  </div>
                </div>
                <div>
                  <div className="text-[0.6rem] text-warm-400">预估耗时</div>
                  <div className="font-semibold text-warm-900">
                    {preflight ? `~${preflight.estimated_minutes} min` : '估算中'}
                  </div>
                </div>
              </div>
            </div>
          </div>

          {/* 右栏：可搜索、60fps 虚拟滚动的多选全市场股票清单 */}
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
                      ? `ALL 全选当前过滤 (${filteredCatalog.length})`
                      : `ALL 全市场目录 (${catalogList.length})`}
                  </span>
                </span>
                <span className="num text-[0.66rem] text-warm-500">
                  {scope === 'all' ? `ALL (${effectiveCount})` : `已选 ${selectedSymbols.length}`}
                </span>
              </button>
              <button
                type="button"
                className="btn btn--ghost h-[2.15rem] shrink-0 px-2.5 text-[0.68rem]"
                disabled={catalogSyncing}
                onClick={() => void handleRefreshCatalog()}
                title="从 AKShare / BaoStock 轻量接口实时同步最新全市场名录"
              >
                <RefreshCw size={11} className={catalogSyncing ? 'spin' : undefined} />
                <span>{catalogSyncing ? '同步中…' : '刷新名录'}</span>
              </button>
            </div>

            {catalogNotice && (
              <div className="text-[0.63rem]" style={{ color: 'var(--ok-ink)' }}>
                {catalogNotice}
              </div>
            )}

            <div className="relative">
              <Search
                size={12}
                className="pointer-events-none absolute left-2.5 top-1/2 -translate-y-1/2 text-warm-400"
              />
              <input
                ref={searchInputRef}
                type="text"
                className="input pl-7 text-[0.72rem]"
                placeholder="搜索代码 / 中文名 / 英文名 / 拼音首字母 / 行业…"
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
              {filteredCatalog.length === 0 ? (
                <div className="grid h-full place-items-center px-3 text-center text-[0.7rem] text-warm-400">
                  未匹配到本地证券条目，可尝试输入代码、简称或拼音首字母（如 gzmt / 600519）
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
                            data-selected={checked}
                            onClick={() => handleToggleSymbol(sec.symbol)}
                          >
                            <span className="chk-box" data-checked={checked}>
                              {checked && <Check size={11} strokeWidth={3} />}
                            </span>
                            <span className="num w-[4.8rem] shrink-0 text-[0.7rem] font-semibold text-warm-900">
                              {sec.symbol}
                            </span>
                            <span className="min-w-0 flex-1 truncate text-[0.72rem] text-warm-800">
                              {displayName}
                              {sec.en_name &&
                              sec.en_name !== bare &&
                              sec.en_name !== displayName ? (
                                <span className="ml-1.5 text-[0.62rem] text-warm-400">
                                  {sec.en_name}
                                </span>
                              ) : null}
                            </span>
                            <span className="shrink-0 text-[0.6rem] text-warm-400">
                              {sec.market}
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
                      打开数据源通道配置 →
                    </button>
                  )}
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="dialog__foot">
          <span className="mr-auto text-[0.68rem] text-warm-500">
            目标：<strong className="num text-warm-900">{effectiveCount} 只</strong> · 模式{' '}
            <strong className="text-warm-900">
              {dateMode === 'all_history'
                ? 'ALL 全历史'
                : dateMode === 'smart_incremental'
                  ? '智能增量'
                  : dateMode === 'preset'
                    ? presetRange.toUpperCase()
                    : '自定义区间'}
            </strong>
          </span>
          <button type="button" className="btn btn--ghost" onClick={onClose}>
            取消
          </button>
          <button type="submit" className="btn btn--primary" disabled={submitting}>
            {submitting ? (
              <>
                <RefreshCw size={12} className="spin" /> 创建任务中…
              </>
            ) : (
              <>
                <Download size={12} /> 开始异步采集
              </>
            )}
          </button>
        </div>
      </form>
    </div>
  );
};
