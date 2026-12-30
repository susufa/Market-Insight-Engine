import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ArrowDownLeft, ArrowUpRight, Coins, TriangleAlert, X } from 'lucide-react';
import { createPortfolioTrade, updatePortfolioTrade } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import {
  PORTFOLIO_CURRENCIES,
  inferDefaultCurrencyForSymbol,
} from '../lib/portfolioUtils';
import type {
  PortfolioAccount,
  PortfolioCurrencyCode,
  PortfolioTrade,
  PortfolioTradeType,
  Security,
} from '../types';

interface TradeEntryModalProps {
  isOpen: boolean;
  accounts: PortfolioAccount[];
  defaultAccountId: string;
  requireExplicitAccount?: boolean;
  initialSymbol?: string;
  editingTrade?: PortfolioTrade | null;
  securities: Security[];
  onClose: () => void;
  onSaved: (accountId?: string, accountLabel?: string) => void;
}

type TradeTabMode = 'BUY' | 'SELL' | 'CASH';

function todayIsoDate(): string {
  const d = new Date();
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

export const TradeEntryModal: React.FC<TradeEntryModalProps> = ({
  isOpen,
  accounts,
  defaultAccountId,
  requireExplicitAccount = false,
  initialSymbol = '',
  editingTrade = null,
  securities,
  onClose,
  onSaved,
}) => {
  const { locale, t } = useI18n();
  const { showToast } = useToast();
  const modalRef = useRef<HTMLDivElement | null>(null);

  const [tabMode, setTabMode] = useState<TradeTabMode>('BUY');
  const [cashKind, setCashKind] = useState<'CASH_IN' | 'CASH_OUT' | 'DIVIDEND'>('CASH_IN');
  const [accountId, setAccountId] = useState(defaultAccountId);
  const [symbol, setSymbol] = useState('');
  const [showSuggest, setShowSuggest] = useState(false);
  const [currency, setCurrency] = useState<PortfolioCurrencyCode>('CNY');
  const [price, setPrice] = useState('');
  const [quantity, setQuantity] = useState('');
  const [fee, setFee] = useState('0');
  const [tradeDate, setTradeDate] = useState(todayIsoDate());
  const [notes, setNotes] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);
  const [initialSnap, setInitialSnap] = useState('');
  const [confirmDiscard, setConfirmDiscard] = useState(false);
  const [shakeDirty, setShakeDirty] = useState(false);

  useEffect(() => {
    if (!isOpen) {
      setConfirmDiscard(false);
      setShakeDirty(false);
      return;
    }
    setError(null);
    setShowSuggest(false);
    setConfirmDiscard(false);
    setShakeDirty(false);

    if (editingTrade) {
      const nextTab: TradeTabMode =
        editingTrade.trade_type === 'BUY'
          ? 'BUY'
          : editingTrade.trade_type === 'SELL'
            ? 'SELL'
            : 'CASH';
      const nextCash: 'CASH_IN' | 'CASH_OUT' | 'DIVIDEND' =
        editingTrade.trade_type === 'CASH_OUT'
          ? 'CASH_OUT'
          : editingTrade.trade_type === 'DIVIDEND'
            ? 'DIVIDEND'
            : 'CASH_IN';
      const nextSym = editingTrade.symbol || '';
      const nextFee = editingTrade.fee || '0';
      const nextDate = editingTrade.trade_date || todayIsoDate();
      const nextNotes = editingTrade.notes || '';
      setAccountId(editingTrade.account_id);
      setTabMode(nextTab);
      setCashKind(nextCash);
      setSymbol(nextSym);
      setCurrency(editingTrade.currency);
      setPrice(editingTrade.price);
      setQuantity(editingTrade.quantity);
      setFee(nextFee);
      setTradeDate(nextDate);
      setNotes(nextNotes);
      setInitialSnap(
        JSON.stringify([
          nextTab,
          nextCash,
          editingTrade.account_id,
          nextSym,
          editingTrade.currency,
          editingTrade.price,
          editingTrade.quantity,
          nextFee,
          nextDate,
          nextNotes,
        ]),
      );
      return;
    }

    const fallbackAccId =
      defaultAccountId && accounts.some((a) => a.account_id === defaultAccountId)
        ? defaultAccountId
        : requireExplicitAccount && accounts.length > 1
          ? ''
          : accounts[0]?.account_id ?? '';
    setAccountId(fallbackAccId);
    const matchedAcc = accounts.find((a) => a.account_id === fallbackAccId);
    const initSym = initialSymbol.trim().toUpperCase();
    const initCur = initSym
      ? inferDefaultCurrencyForSymbol(initSym, matchedAcc?.base_currency ?? 'CNY')
      : matchedAcc?.base_currency ?? 'CNY';
    const initDate = todayIsoDate();
    setTabMode('BUY');
    setCashKind('CASH_IN');
    setSymbol(initSym);
    setCurrency(initCur);
    setPrice('');
    setQuantity('');
    setFee('0');
    setTradeDate(initDate);
    setNotes('');
    setInitialSnap(
      JSON.stringify(['BUY', 'CASH_IN', fallbackAccId, initSym, initCur, '', '', '0', initDate, '']),
    );
  }, [isOpen, editingTrade, defaultAccountId, requireExplicitAccount, initialSymbol, accounts]);

  const currentSnap = JSON.stringify([
    tabMode,
    cashKind,
    accountId,
    symbol,
    currency,
    price,
    quantity,
    fee,
    tradeDate,
    notes,
  ]);
  const isDirty = Boolean(isOpen && initialSnap && currentSnap !== initialSnap);

  const triggerDirtyShake = () => {
    setShakeDirty(true);
    window.setTimeout(() => setShakeDirty(false), 320);
  };

  useModalBehavior(isOpen, onClose, {
    containerRef: modalRef,
    onBeforeEscape: () => {
      if (!isDirty) return false;
      setConfirmDiscard(true);
      return true;
    },
  });

  const effectiveTradeType: PortfolioTradeType =
    tabMode === 'BUY' ? 'BUY' : tabMode === 'SELL' ? 'SELL' : cashKind;

  const needsSymbol =
    effectiveTradeType === 'BUY' ||
    effectiveTradeType === 'SELL' ||
    effectiveTradeType === 'DIVIDEND';
  const needsQty = effectiveTradeType === 'BUY' || effectiveTradeType === 'SELL';

  const symbolMatches = useMemo(() => {
    const q = symbol.trim().toLowerCase();
    const list = q
      ? securities.filter(
          (s) =>
            s.symbol.toLowerCase().includes(q) ||
            s.name.toLowerCase().includes(q) ||
            (s.en_name ?? '').toLowerCase().includes(q) ||
            (s.pinyin_initials ?? '').toLowerCase().includes(q),
        )
      : securities;
    return list.slice(0, 8);
  }, [securities, symbol]);

  if (!isOpen) return null;

  const handleSelectSymbol = (sym: string) => {
    const clean = sym.trim().toUpperCase();
    setSymbol(clean);
    const acc = accounts.find((a) => a.account_id === accountId);
    setCurrency(inferDefaultCurrencyForSymbol(clean, acc?.base_currency ?? 'CNY'));
    setShowSuggest(false);
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting) return;
    const boundAccountId = editingTrade ? editingTrade.account_id : accountId;
    if (!boundAccountId) {
      setError({
        code: 'ACCOUNT_REQUIRED',
        title: t('portfolio.tradeAccountLabel'),
        message: t('portfolio.tradeAccountRequiredError'),
        actionKind: 'none',
      });
      return;
    }
    const targetAcc = accounts.find((a) => a.account_id === boundAccountId);
    const targetLabel = targetAcc ? `${targetAcc.name} (${targetAcc.base_currency})` : boundAccountId;
    setSubmitting(true);
    setError(null);
    try {
      const cleanSym = needsSymbol ? symbol.trim().toUpperCase() : '';
      const safeQty = needsQty ? quantity.trim() || '0' : '1';
      if (editingTrade) {
        await updatePortfolioTrade(editingTrade.trade_id, {
          trade_type: effectiveTradeType,
          symbol: cleanSym,
          currency,
          price: price.trim() || '0',
          quantity: safeQty,
          fee: fee.trim() || '0',
          trade_date: tradeDate,
          notes: notes.trim(),
        });
      } else {
        await createPortfolioTrade({
          account_id: boundAccountId,
          trade_type: effectiveTradeType,
          symbol: cleanSym,
          currency,
          price: price.trim() || '0',
          quantity: safeQty,
          fee: fee.trim() || '0',
          trade_date: tradeDate,
          notes: notes.trim(),
        });
      }
      showToast({
        message: editingTrade
          ? t('portfolio.tradeUpdatedToast')
          : t('portfolio.tradeCreatedAccountToast', { account: targetLabel }),
        variant: 'success',
      });
      onSaved(boundAccountId, targetLabel);
      onClose();
    } catch (err) {
      setError(parseApiError(err, locale));
    } finally {
      setSubmitting(false);
    }
  };

  const modalContent = (
    <div
      role="presentation"
      data-testid="portfolio-trade-backdrop"
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1200,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
        background: 'rgba(0, 0, 0, 0.76)',
        backdropFilter: 'none',
        WebkitBackdropFilter: 'none',
      }}
      onMouseDown={(e) => {
        if (e.target !== e.currentTarget) return;
        if (isDirty) {
          triggerDirtyShake();
          return;
        }
        onClose();
      }}
    >
      <div
        ref={modalRef}
        className={`dialog${shakeDirty ? ' dialog--shake' : ''}`}
        role="dialog"
        aria-modal="true"
        aria-label={
          editingTrade ? t('portfolio.tradeModalEditTitle') : t('portfolio.tradeModalAddTitle')
        }
        data-testid="portfolio-trade-modal"
        style={{
          width: 'min(740px, 94vw)',
          maxHeight: 'min(90vh, 780px)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          margin: 0,
          backdropFilter: 'none',
          WebkitBackdropFilter: 'none',
        }}
      >
        <div className="dialog__head">
          <h2 className="dialog__title">
            {editingTrade ? t('portfolio.tradeModalEditTitle') : t('portfolio.tradeModalAddTitle')}
          </h2>
          <button
            type="button"
            className="icon-btn"
            onClick={() => (isDirty ? setConfirmDiscard(true) : onClose())}
            aria-label={t('portfolio.tradeCancelBtn')}
            data-testid="portfolio-trade-close-btn"
          >
            <X size={14} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="flex min-h-0 flex-1 flex-col">
          <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-6 py-5">
            {/* 3 Plain-language action tabs */}
            <div className="grid grid-cols-3 gap-3">
              <button
                type="button"
                className="btn h-9 justify-center text-[0.76rem]"
                data-active={tabMode === 'BUY'}
                data-testid="trade-tab-buy"
                style={{
                  borderColor: tabMode === 'BUY' ? 'var(--accent)' : 'var(--line)',
                  background: tabMode === 'BUY' ? 'var(--accent-soft)' : 'var(--surface-sunk)',
                  color: tabMode === 'BUY' ? 'var(--accent-text)' : 'var(--ink-soft)',
                }}
                onClick={() => setTabMode('BUY')}
              >
                <ArrowDownLeft size={13} />
                <span>{t('portfolio.tradeTabBuy')}</span>
              </button>
              <button
                type="button"
                className="btn h-9 justify-center text-[0.76rem]"
                data-active={tabMode === 'SELL'}
                data-testid="trade-tab-sell"
                style={{
                  borderColor: tabMode === 'SELL' ? 'var(--accent)' : 'var(--line)',
                  background: tabMode === 'SELL' ? 'var(--accent-soft)' : 'var(--surface-sunk)',
                  color: tabMode === 'SELL' ? 'var(--accent-text)' : 'var(--ink-soft)',
                }}
                onClick={() => setTabMode('SELL')}
              >
                <ArrowUpRight size={13} />
                <span>{t('portfolio.tradeTabSell')}</span>
              </button>
              <button
                type="button"
                className="btn h-9 justify-center text-[0.76rem]"
                data-active={tabMode === 'CASH'}
                data-testid="trade-tab-cash"
                style={{
                  borderColor: tabMode === 'CASH' ? 'var(--accent)' : 'var(--line)',
                  background: tabMode === 'CASH' ? 'var(--accent-soft)' : 'var(--surface-sunk)',
                  color: tabMode === 'CASH' ? 'var(--accent-text)' : 'var(--ink-soft)',
                }}
                onClick={() => setTabMode('CASH')}
              >
                <Coins size={13} />
                <span>{t('portfolio.tradeTabCash')}</span>
              </button>
            </div>

            {tabMode === 'CASH' && (
              <div className="flex flex-col gap-1">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.tradeCashKindLabel')}
                </label>
                <div className="seg seg--compact w-fit">
                  {(['CASH_IN', 'CASH_OUT', 'DIVIDEND'] as const).map((k) => (
                    <button
                      key={k}
                      type="button"
                      className="seg__item"
                      data-active={cashKind === k}
                      onClick={() => setCashKind(k)}
                    >
                      {t(`portfolio.type${k}`)}
                    </button>
                  ))}
                </div>
              </div>
            )}

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.tradeAccountLabel')}
                </label>
                <select
                  className="trade-entry-control text-[length:var(--text-xs)]"
                  data-testid="trade-account-select"
                  value={accountId}
                  disabled={Boolean(editingTrade)}
                  required
                  onChange={(e) => {
                    const nextId = e.target.value;
                    setAccountId(nextId);
                    const acc = accounts.find((a) => a.account_id === nextId);
                    if (acc && !symbol.trim()) {
                      setCurrency(acc.base_currency);
                    }
                  }}
                >
                  {!accountId && (
                    <option value="">{t('portfolio.tradeAccountPlaceholder')}</option>
                  )}
                  {accounts.map((acc) => (
                    <option key={acc.account_id} value={acc.account_id}>
                      {acc.name} ({acc.base_currency})
                    </option>
                  ))}
                </select>
              </div>

              <div className="flex flex-col gap-1.5">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.tradeCurrencyLabel')}
                </label>
                <select
                  className="trade-entry-control text-[length:var(--text-xs)]"
                  value={currency}
                  onChange={(e) => setCurrency(e.target.value as PortfolioCurrencyCode)}
                >
                  {PORTFOLIO_CURRENCIES.map((cur) => (
                    <option key={cur} value={cur}>
                      {cur}
                    </option>
                  ))}
                </select>
              </div>
            </div>

            {needsSymbol && (
              <div className="relative flex flex-col gap-1.5">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.tradeSymbolLabel')}
                </label>
                <input
                  type="text"
                  className="trade-entry-control font-mono text-[length:var(--text-sm)]"
                  data-testid="trade-symbol-input"
                  value={symbol}
                  placeholder={t('portfolio.tradeSymbolPlaceholder')}
                  onFocus={() => setShowSuggest(true)}
                  onBlur={() => {
                    window.setTimeout(() => setShowSuggest(false), 160);
                  }}
                  onChange={(e) => {
                    const next = e.target.value;
                    setSymbol(next);
                    setShowSuggest(true);
                    const upper = next.trim().toUpperCase();
                    if (upper.includes('.')) {
                      setCurrency(inferDefaultCurrencyForSymbol(upper, currency));
                    }
                  }}
                  required
                />
                {showSuggest && symbolMatches.length > 0 && (
                  <div
                    className="absolute left-0 right-0 top-full z-20 mt-1 max-h-44 overflow-y-auto rounded-md border border-[var(--line)] bg-[var(--surface-elevated)] p-1"
                    data-testid="trade-symbol-suggestions"
                  >
                    {symbolMatches.map((item) => (
                      <button
                        key={item.symbol}
                        type="button"
                        className="flex w-full items-center justify-between rounded px-2 py-1.5 text-left text-[length:var(--text-xs)] hover:bg-[var(--accent-soft)]"
                        onMouseDown={(ev) => {
                          ev.preventDefault();
                          handleSelectSymbol(item.symbol);
                        }}
                      >
                        <span className="font-mono font-medium text-[var(--ink)]">{item.symbol}</span>
                        <span className="truncate pl-2 text-[var(--ink-soft)]">{item.name}</span>
                      </button>
                    ))}
                  </div>
                )}
              </div>
            )}

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
              <div className="flex flex-col gap-1.5">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {needsQty ? t('portfolio.tradePriceLabel') : t('portfolio.tradeCashAmountLabel')}
                </label>
                <input
                  type="number"
                  step="any"
                  min="0"
                  required
                  data-testid="trade-price-input"
                  className="trade-entry-control font-mono text-[length:var(--text-sm)] num"
                  value={price}
                  onChange={(e) => setPrice(e.target.value)}
                  placeholder="0.00"
                />
              </div>

              {needsQty && (
                <div className="flex flex-col gap-1.5">
                  <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                    {t('portfolio.tradeQtyLabel')}
                  </label>
                  <input
                    type="number"
                    step="any"
                    min="0"
                    required
                    data-testid="trade-quantity-input"
                    className="trade-entry-control font-mono text-[length:var(--text-sm)] num"
                    value={quantity}
                    onChange={(e) => setQuantity(e.target.value)}
                    placeholder="100"
                  />
                </div>
              )}

              <div className="flex flex-col gap-1.5">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.tradeFeeLabel')}
                </label>
                <input
                  type="number"
                  step="any"
                  min="0"
                  data-testid="trade-fee-input"
                  className="trade-entry-control font-mono text-[length:var(--text-sm)] num"
                  value={fee}
                  onChange={(e) => setFee(e.target.value)}
                  placeholder="0"
                />
              </div>
            </div>

            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <div className="flex flex-col gap-1.5">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.tradeDateLabel')}
                </label>
                <input
                  type="date"
                  required
                  data-testid="trade-date-input"
                  className="trade-entry-control font-mono text-[length:var(--text-xs)]"
                  value={tradeDate}
                  onChange={(e) => setTradeDate(e.target.value)}
                />
              </div>
              <div className="flex flex-col gap-1.5">
                <label className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                  {t('portfolio.tradeNotesLabel')}
                </label>
                <input
                  type="text"
                  className="trade-entry-control text-[length:var(--text-xs)]"
                  value={notes}
                  maxLength={300}
                  onChange={(e) => setNotes(e.target.value)}
                  placeholder={t('portfolio.tradeNotesPlaceholder')}
                />
              </div>
            </div>

            {error && (
              <div
                className="flex items-start gap-2 rounded-md border border-[var(--err-ink)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)]"
                data-testid="trade-entry-error"
              >
                <TriangleAlert size={14} className="mt-0.5 shrink-0 text-[var(--err-ink)]" />
                <div>
                  <div className="font-semibold text-[var(--err-ink)]">{error.title}</div>
                  <div className="text-[var(--ink-soft)]">{error.message}</div>
                </div>
              </div>
            )}
          </div>

          {confirmDiscard && (
            <div
              className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--warn-ink)] bg-[var(--surface-elevated)] px-4 py-2 text-[length:var(--text-xs)]"
              data-testid="trade-dirty-confirm"
              role="alert"
            >
              <span className="font-medium text-[var(--warn-ink)]">{t('modal.dirtyConfirmTitle')}</span>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  className="btn btn--quiet h-7 px-2.5 text-[length:var(--text-xs)]"
                  onClick={() => setConfirmDiscard(false)}
                  data-testid="trade-dirty-keep-btn"
                >
                  {t('modal.dirtyKeepBtn')}
                </button>
                <button
                  type="button"
                  className="btn h-7 border-[var(--warn-ink)] px-2.5 text-[length:var(--text-xs)] text-[var(--warn-ink)]"
                  onClick={onClose}
                  data-testid="trade-dirty-discard-btn"
                >
                  {t('modal.dirtyDiscardBtn')}
                </button>
              </div>
            </div>
          )}

          <div className="flex items-center justify-end gap-3 border-t border-[var(--line)] bg-[var(--surface-sunk)] px-6 py-3.5">
            <button
              type="button"
              className={`btn btn--quiet h-8 px-3 text-[length:var(--text-xs)]${shakeDirty ? ' btn--dirty-highlight' : ''}`}
              data-testid="trade-cancel-btn"
              onClick={() => (isDirty ? setConfirmDiscard(true) : onClose())}
            >
              {t('portfolio.tradeCancelBtn')}
            </button>
            <button
              type="submit"
              disabled={submitting || !accountId}
              data-testid="trade-submit-btn"
              className="btn btn--primary h-8 px-4 text-[length:var(--text-xs)]"
            >
              {submitting ? t('portfolio.tradeSubmittingBtn') : t('portfolio.tradeSubmitBtn')}
            </button>
          </div>
        </form>
      </div>
    </div>
  );

  return createPortal(modalContent, document.body);
};
