import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Check, Plus, RotateCcw, Search, X } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';
import { fmtPct, fmtPrice, tone } from '../lib/format';
import type { ColorScheme, IndexQuote, TopbarIndexCandidate } from '../types';

export interface TopbarIndexStripProps {
  indices: IndexQuote[];
  candidates: TopbarIndexCandidate[];
  selectedSymbol: string;
  colorScheme: ColorScheme;
  isMutating?: boolean;
  maxIndices?: number;
  onSelectSymbol: (symbol: string) => void;
  onAddIndex: (symbol: string) => void | Promise<void>;
  onRemoveIndex: (symbol: string) => void | Promise<void>;
  onResetDefaultIndices: () => void | Promise<void>;
}

export function filterIndexCandidates(
  candidates: readonly TopbarIndexCandidate[],
  query: string,
): TopbarIndexCandidate[] {
  const kw = query.trim().toLowerCase();
  if (!kw) return [...candidates];
  return candidates.filter(
    (c) =>
      c.symbol.toLowerCase().includes(kw) ||
      c.name_zh_cn.toLowerCase().includes(kw) ||
      c.name_zh_tw.toLowerCase().includes(kw) ||
      c.name_en.toLowerCase().includes(kw) ||
      c.region.toLowerCase().includes(kw),
  );
}

export function applyHorizontalWheelScroll(
  el: { scrollWidth: number; clientWidth: number; scrollLeft: number },
  deltaX: number,
  deltaY: number,
): boolean {
  if (el.scrollWidth > el.clientWidth && Math.abs(deltaY) > Math.abs(deltaX)) {
    el.scrollLeft += deltaY * 0.9;
    return true;
  }
  return false;
}

/**
 * Chrome-tab-style horizontal index strip with wheel-to-scroll, overflow edge fades,
 * close buttons with stopPropagation, empty-state reset, and portal quick-picker popover.
 */
export const TopbarIndexStrip: React.FC<TopbarIndexStripProps> = ({
  indices,
  candidates,
  selectedSymbol,
  colorScheme,
  isMutating = false,
  maxIndices = 20,
  onSelectSymbol,
  onAddIndex,
  onRemoveIndex,
  onResetDefaultIndices,
}) => {
  const { locale, t } = useI18n();
  const [pickerOpen, setPickerOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [canScrollLeft, setCanScrollLeft] = useState(false);
  const [canScrollRight, setCanScrollRight] = useState(false);
  const [popPos, setPopPos] = useState<{ top: number; left: number; width: number }>({
    top: 56,
    left: 240,
    width: 340,
  });

  const viewportRef = useRef<HTMLDivElement | null>(null);
  const addBtnRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);
  const searchInputRef = useRef<HTMLInputElement | null>(null);

  void colorScheme;
  const idxToneClass = (pct: number | null | undefined) => tone(pct);

  const updateScrollIndicators = useCallback(() => {
    const el = viewportRef.current;
    if (!el) {
      setCanScrollLeft(false);
      setCanScrollRight(false);
      return;
    }
    const maxScroll = el.scrollWidth - el.clientWidth;
    setCanScrollLeft(maxScroll > 2 && el.scrollLeft > 2);
    setCanScrollRight(maxScroll > 2 && el.scrollLeft < maxScroll - 2);
  }, []);

  useEffect(() => {
    updateScrollIndicators();
  }, [indices.length, updateScrollIndicators]);

  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;

    const onWheel = (event: WheelEvent) => {
      if (applyHorizontalWheelScroll(el, event.deltaX, event.deltaY)) {
        event.preventDefault();
      }
    };
    const onScroll = () => updateScrollIndicators();

    el.addEventListener('wheel', onWheel, { passive: false });
    el.addEventListener('scroll', onScroll, { passive: true });

    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(() => updateScrollIndicators());
      ro.observe(el);
    }

    return () => {
      el.removeEventListener('wheel', onWheel);
      el.removeEventListener('scroll', onScroll);
      ro?.disconnect();
    };
  }, [updateScrollIndicators]);

  const updatePopoverPosition = useCallback(() => {
    const btn = addBtnRef.current;
    if (!btn || typeof window === 'undefined') return;
    const rect = btn.getBoundingClientRect();
    const popWidth = Math.min(344, Math.max(260, window.innerWidth - 24));
    const clampedLeft = Math.max(
      12,
      Math.min(rect.right - popWidth, window.innerWidth - popWidth - 12),
    );
    const clampedTop = Math.min(rect.bottom + 8, window.innerHeight - 360);
    setPopPos({
      top: Math.max(12, clampedTop),
      left: clampedLeft,
      width: popWidth,
    });
  }, []);

  useEffect(() => {
    if (!pickerOpen) return;
    updatePopoverPosition();
    const focusTimer = window.requestAnimationFrame(() => {
      searchInputRef.current?.focus();
    });
    const onResize = () => updatePopoverPosition();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setPickerOpen(false);
        window.requestAnimationFrame(() => addBtnRef.current?.focus());
      }
    };
    const onPointerDown = (event: PointerEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (addBtnRef.current?.contains(target) || popoverRef.current?.contains(target)) {
        return;
      }
      setPickerOpen(false);
    };
    window.addEventListener('resize', onResize);
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('pointerdown', onPointerDown, true);
    return () => {
      window.cancelAnimationFrame(focusTimer);
      window.removeEventListener('resize', onResize);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('pointerdown', onPointerDown, true);
    };
  }, [pickerOpen, updatePopoverPosition]);

  useEffect(() => {
    if (!pickerOpen) setSearchQuery('');
  }, [pickerOpen]);

  const addedSymbols = useMemo(() => new Set(indices.map((it) => it.symbol)), [indices]);
  const filteredCandidates = useMemo(
    () => filterIndexCandidates(candidates, searchQuery),
    [candidates, searchQuery],
  );
  const atMaxLimit = indices.length >= maxIndices;

  const getCandidateName = (cand: TopbarIndexCandidate): string =>
    locale === 'zh-TW' ? cand.name_zh_tw : locale === 'en-US' ? cand.name_en : cand.name_zh_cn;

  const viewportClasses = [
    'moss-index-strip__viewport',
    canScrollLeft ? 'moss-index-strip--fade-left' : '',
    canScrollRight ? 'moss-index-strip--fade-right' : '',
  ]
    .filter(Boolean)
    .join(' ');

  return (
    <div
      className="moss-index-strip"
      data-testid="topbar-index-strip"
      role="region"
      aria-label={t('top.indicesAria')}
    >
      <div
        ref={viewportRef}
        className={viewportClasses}
        data-testid="topbar-index-viewport"
      >
        {indices.length === 0 ? (
          <div className="moss-index-strip__empty" data-no-drag="true" data-testid="topbar-indices-empty">
            <span className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">
              {t('top.indicesEmptyHint')}
            </span>
            <button
              type="button"
              className="moss-pill h-[1.55rem] px-2.5 text-[0.75rem]"
              data-testid="topbar-indices-empty-reset"
              disabled={isMutating}
              onClick={() => void onResetDefaultIndices()}
            >
              <RotateCcw size={11} />
              <span>{t('top.indicesRestoreDefaultShort')}</span>
            </button>
          </div>
        ) : (
          indices.map((item) => (
            <div
              key={item.symbol}
              className="moss-index-tab"
              data-no-drag="true"
              data-testid="topbar-index-cell"
              data-symbol={item.symbol}
              data-active={selectedSymbol === item.symbol}
            >
              <button
                type="button"
                className="moss-index-tab__main"
                onClick={() => onSelectSymbol(item.symbol)}
                title={`${item.label} (${item.symbol})${item.lastTradeDate ? ` · ${item.lastTradeDate}` : ''}`}
              >
                <div className="moss-index-tab__top">
                  <span className="moss-index-tab__name">{item.label}</span>
                  <span className="moss-index-tab__code">{item.symbol}</span>
                </div>
                <div className="moss-index-tab__bot">
                  <span className="text-[var(--ink-soft)]">
                    {item.price === null ? '—' : fmtPrice(item.price)}
                  </span>
                  <span className={item.price === null ? 'flat' : idxToneClass(item.pct)}>
                    {item.price === null ? '—' : fmtPct(item.pct)}
                  </span>
                </div>
              </button>
              <button
                type="button"
                className="moss-index-tab__close"
                data-testid="topbar-index-close"
                data-symbol={item.symbol}
                disabled={isMutating}
                aria-label={t('top.indexRemoveAria', {
                  label: item.label,
                  symbol: item.symbol,
                })}
                title={t('top.indexRemoveAria', {
                  label: item.label,
                  symbol: item.symbol,
                })}
                onClick={(event) => {
                  event.stopPropagation();
                  void onRemoveIndex(item.symbol);
                }}
              >
                <X size={11} strokeWidth={2.2} />
              </button>
            </div>
          ))
        )}
      </div>

      <button
        ref={addBtnRef}
        type="button"
        className="moss-index-add"
        data-no-drag="true"
        data-testid="topbar-index-add-btn"
        data-open={pickerOpen}
        aria-label={t('top.indexAddTitle')}
        aria-expanded={pickerOpen}
        title={t('top.indexAddTitle')}
        onClick={() => setPickerOpen((prev) => !prev)}
      >
        <Plus size={14} strokeWidth={2.2} />
      </button>

      {pickerOpen &&
        typeof document !== 'undefined' &&
        createPortal(
          <div
            ref={popoverRef}
            className="moss-index-pop"
            data-no-drag="true"
            data-testid="topbar-index-picker"
            role="dialog"
            aria-label={t('top.indexPickerAria')}
            style={{
              top: `${popPos.top}px`,
              left: `${popPos.left}px`,
              width: `${popPos.width}px`,
            }}
          >
            <div className="moss-index-pop__head">
              <div className="search__box h-[2rem]">
                <Search size={13} strokeWidth={1.8} className="shrink-0 text-[var(--ink-faint)]" />
                <input
                  ref={searchInputRef}
                  className="search__input"
                  data-testid="topbar-index-search-input"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  placeholder={t('top.indexSearchPlaceholder')}
                  spellCheck={false}
                  autoComplete="off"
                />
              </div>
              {atMaxLimit && (
                <div className="mt-1.5 text-[0.75rem] text-[var(--warn-ink)]">
                  {t('top.indexLimitReached', { max: maxIndices })}
                </div>
              )}
            </div>

              <div className="moss-index-pop__list">
              {filteredCandidates.length === 0 ? (
                <div className="px-2 py-4 text-center text-[length:var(--text-xs)] text-[var(--ink-faint)]">
                  {t('top.indexNoMatch')}
                </div>
              ) : (
                filteredCandidates.map((cand) => {
                  const added = addedSymbols.has(cand.symbol);
                  const disabled = (!added && atMaxLimit) || isMutating;
                  return (
                    <button
                      type="button"
                      key={cand.symbol}
                      className="moss-index-pop__item"
                      data-testid={`topbar-index-cand-${cand.symbol}`}
                      data-added={added}
                      disabled={disabled}
                      title={added ? t('top.indexUnpinHint') : undefined}
                      onClick={() => {
                        if (disabled) return;
                        if (added) {
                          void onRemoveIndex(cand.symbol);
                        } else {
                          void onAddIndex(cand.symbol);
                        }
                      }}
                    >
                      <span className="flex min-w-0 items-baseline gap-2">
                        <span className="truncate text-[length:var(--text-xs)] font-medium text-[var(--ink)]">
                          {getCandidateName(cand)}
                        </span>
                        <span className="num shrink-0 text-[0.75rem] text-[var(--ink-faint)]">
                          {cand.symbol}
                        </span>
                      </span>
                      <span className="flex shrink-0 items-center gap-1.5">
                        <span className="eyebrow">{cand.region}</span>
                        {added ? (
                          <span className="chip chip--ok h-[1.3rem] px-1.5 text-[0.75rem]">
                            <Check size={10} />
                            {t('top.indexAddedBadge')}
                          </span>
                        ) : (
                          <Plus size={13} className="text-[var(--accent)]" />
                        )}
                      </span>
                    </button>
                  );
                })
              )}
            </div>

            <div className="moss-index-pop__foot">
              <button
                type="button"
                className="btn btn--ghost h-[1.85rem] w-full justify-center text-[length:var(--text-xs)]"
                data-testid="topbar-index-reset-btn"
                disabled={isMutating}
                onClick={() => {
                  void onResetDefaultIndices();
                  setPickerOpen(false);
                }}
              >
                <RotateCcw size={12} />
                <span>{t('top.indicesResetDefaultBtn')}</span>
              </button>
            </div>
          </div>,
          document.body,
        )}
    </div>
  );
};
