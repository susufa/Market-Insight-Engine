import React, { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { BellPlus, X } from 'lucide-react';
import { createAlertRule } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import { parseApiError } from '../lib/errorMessages';
import type { AlertRuleItem, AlertRuleType } from '../types';

export interface AlertRuleModalProps {
  open: boolean;
  symbol: string;
  latestClose?: number | null;
  onClose: () => void;
  onCreated?: (rule: AlertRuleItem) => void;
}

/**
 * Pure matte modal for creating any of the 4 local alert rule types (`v0.9.9`).
 */
export const AlertRuleModal: React.FC<AlertRuleModalProps> = ({
  open,
  symbol,
  latestClose,
  onClose,
  onCreated,
}) => {
  const { locale, t } = useI18n();
  const [ruleType, setRuleType] = useState<AlertRuleType>('price_breakout');
  const [targetPrice, setTargetPrice] = useState('');
  const [breakoutDir, setBreakoutDir] = useState<'above' | 'below'>('above');
  const [thresholdPct, setThresholdPct] = useState('3.0');
  const [pctDir, setPctDir] = useState<'both' | 'up' | 'down'>('both');
  const [minImportance, setMinImportance] = useState<'high' | 'critical'>('high');
  const [lookbackHours, setLookbackHours] = useState('24');
  const [horizon, setHorizon] = useState('5');
  const [indCondition, setIndCondition] = useState('rsi_overbought');
  const [indThreshold, setIndThreshold] = useState('70');
  const [cooldownMinutes, setCooldownMinutes] = useState('60');
  const [desktopNotify, setDesktopNotify] = useState(false);
  const [note, setNote] = useState('');
  const [saving, setSaving] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [shake, setShake] = useState(false);

  const panelRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    setErrorText(null);
    setNote('');
    setTargetPrice(
      typeof latestClose === 'number' && Number.isFinite(latestClose) && latestClose > 0
        ? (latestClose * 1.03).toFixed(2)
        : '',
    );
  }, [open, latestClose, symbol]);

  const isDirty = note.trim() !== '';

  useModalBehavior(open, onClose, {
    containerRef: panelRef,
    onBeforeEscape: () => {
      if (isDirty) {
        setShake(true);
        window.setTimeout(() => setShake(false), 260);
        return true;
      }
      return false;
    },
  });

  if (!open) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setSaving(true);
    setErrorText(null);
    try {
      let params: Record<string, unknown> = {};
      if (ruleType === 'price_breakout') {
        params = { target_price: Number(targetPrice), direction: breakoutDir };
      } else if (ruleType === 'daily_pct_change') {
        params = { threshold_pct: Number(thresholdPct), direction: pctDir };
      } else if (ruleType === 'high_impact_news') {
        params = {
          min_importance: minImportance,
          lookback_hours: Math.max(1, Number(lookbackHours) || 24),
        };
      } else if (ruleType === 'indicator_signal') {
        params = {
          condition: indCondition,
          ...(indCondition.startsWith('rsi_') ? { threshold: Number(indThreshold) || 70 } : {}),
        };
      } else {
        params = { horizon: Math.max(1, Number(horizon) || 5) };
      }
      const created = await createAlertRule({
        symbol,
        rule_type: ruleType,
        params,
        cooldown_minutes: Math.max(0, Number(cooldownMinutes) || 60),
        desktop_notify: desktopNotify,
        note: note.trim(),
      });
      emitToast({
        variant: 'success',
        message: t('alert.createdToast', { symbol }),
      });
      onCreated?.(created);
      onClose();
    } catch (err) {
      setErrorText(parseApiError(err, locale).message);
    } finally {
      setSaving(false);
    }
  };

  return createPortal(
    <div
      className="scrim"
      style={{ zIndex: 1200 }}
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-label={t('alert.modalTitle')}
        data-testid="alert-rule-modal"
        className={`dialog max-w-[460px] ${shake ? 'dialog--shake' : ''}`}
      >
        <div className="dialog__head">
          <div className="flex flex-col gap-0.5">
            <div className="flex items-center gap-2">
              <BellPlus size={14} />
              <h2 className="text-[length:var(--text-sm)] font-semibold">
                {t('alert.modalTitle')}
              </h2>
            </div>
            <p className="text-[length:var(--text-xs)] text-[var(--ink-faint)]">
              {t('alert.modalSubtitle', { symbol })}
            </p>
          </div>
          <button
            type="button"
            className="icon-btn"
            aria-label={t('alert.cancelBtn')}
            onClick={onClose}
          >
            <X size={14} />
          </button>
        </div>

        <form onSubmit={(e) => void handleSubmit(e)}>
          <div className="dialog__body flex flex-col gap-3">
            {errorText && (
              <div className="rounded-lg border border-[var(--danger-ink)] bg-[var(--surface-soft)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--danger-ink)]">
                {errorText}
              </div>
            )}

            <label className="field">
              <span className="eyebrow">{t('alert.ruleTypeLabel')}</span>
              <select
                className="select"
                data-testid="alert-rule-type-select"
                value={ruleType}
                onChange={(e) => setRuleType(e.target.value as AlertRuleType)}
              >
                <option value="price_breakout">{t('alert.typePriceBreakout')}</option>
                <option value="daily_pct_change">{t('alert.typeDailyPct')}</option>
                <option value="high_impact_news">{t('alert.typeHighImpactNews')}</option>
                <option value="ai_direction_flip">{t('alert.typeAiFlip')}</option>
                <option value="indicator_signal">{t('alert.typeIndicator')}</option>
              </select>
            </label>

            {ruleType === 'price_breakout' && (
              <div className="grid grid-cols-2 gap-2">
                <label className="field">
                  <span className="eyebrow">{t('alert.targetPriceLabel')}</span>
                  <input
                    type="number"
                    step="0.01"
                    min="0.01"
                    required
                    className="input num"
                    value={targetPrice}
                    onChange={(e) => setTargetPrice(e.target.value)}
                  />
                </label>
                <label className="field">
                  <span className="eyebrow">{t('alert.directionLabel')}</span>
                  <select
                    className="select"
                    value={breakoutDir}
                    onChange={(e) => setBreakoutDir(e.target.value as 'above' | 'below')}
                  >
                    <option value="above">{t('alert.dirAbove')}</option>
                    <option value="below">{t('alert.dirBelow')}</option>
                  </select>
                </label>
              </div>
            )}

            {ruleType === 'daily_pct_change' && (
              <div className="grid grid-cols-2 gap-2">
                <label className="field">
                  <span className="eyebrow">{t('alert.thresholdPctLabel')}</span>
                  <input
                    type="number"
                    step="0.1"
                    min="0.1"
                    max="100"
                    required
                    className="input num"
                    value={thresholdPct}
                    onChange={(e) => setThresholdPct(e.target.value)}
                  />
                </label>
                <label className="field">
                  <span className="eyebrow">{t('alert.directionLabel')}</span>
                  <select
                    className="select"
                    value={pctDir}
                    onChange={(e) => setPctDir(e.target.value as 'both' | 'up' | 'down')}
                  >
                    <option value="both">{t('alert.dirBoth')}</option>
                    <option value="up">{t('alert.dirUp')}</option>
                    <option value="down">{t('alert.dirDown')}</option>
                  </select>
                </label>
              </div>
            )}

            {ruleType === 'high_impact_news' && (
              <div className="grid grid-cols-2 gap-2">
                <label className="field">
                  <span className="eyebrow">{t('alert.minImportanceLabel')}</span>
                  <select
                    className="select"
                    value={minImportance}
                    onChange={(e) => setMinImportance(e.target.value as 'high' | 'critical')}
                  >
                    <option value="high">{t('alert.impHigh')}</option>
                    <option value="critical">{t('alert.impCritical')}</option>
                  </select>
                </label>
                <label className="field">
                  <span className="eyebrow">{t('alert.lookbackHoursLabel')}</span>
                  <input
                    type="number"
                    min="1"
                    max="168"
                    className="input num"
                    value={lookbackHours}
                    onChange={(e) => setLookbackHours(e.target.value)}
                  />
                </label>
              </div>
            )}

            {ruleType === 'ai_direction_flip' && (
              <label className="field">
                <span className="eyebrow">{t('alert.horizonLabel')}</span>
                <input
                  type="number"
                  min="1"
                  max="60"
                  className="input num"
                  value={horizon}
                  onChange={(e) => setHorizon(e.target.value)}
                />
              </label>
            )}

            {ruleType === 'indicator_signal' && (
              <div className="grid grid-cols-2 gap-2">
                <label className="field">
                  <span className="eyebrow">{t('alert.indCondition')}</span>
                  <select className="select" value={indCondition} onChange={(e) => setIndCondition(e.target.value)}>
                    <option value="rsi_overbought">{t('alert.indRsiOverbought')}</option>
                    <option value="rsi_oversold">{t('alert.indRsiOversold')}</option>
                    <option value="macd_golden_cross">{t('alert.indMacdGolden')}</option>
                    <option value="macd_death_cross">{t('alert.indMacdDeath')}</option>
                    <option value="ma20_break_above">{t('alert.indMa20Above')}</option>
                    <option value="ma20_break_below">{t('alert.indMa20Below')}</option>
                  </select>
                </label>
                {indCondition.startsWith('rsi_') && (
                  <label className="field">
                    <span className="eyebrow">{t('alert.indThreshold')}</span>
                    <input type="number" min="1" max="99" className="input num" value={indThreshold} onChange={(e) => setIndThreshold(e.target.value)} />
                  </label>
                )}
              </div>
            )}

            <div className="grid grid-cols-2 gap-2">
              <label className="field">
                <span className="eyebrow">{t('alert.cooldownLabel')}</span>
                <input
                  type="number"
                  min="0"
                  max="10080"
                  className="input num"
                  value={cooldownMinutes}
                  onChange={(e) => setCooldownMinutes(e.target.value)}
                />
              </label>
              <label className="mt-5 flex cursor-pointer items-center gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
                <input
                  type="checkbox"
                  className="checkbox"
                  checked={desktopNotify}
                  onChange={(e) => setDesktopNotify(e.target.checked)}
                />
                <span>{t('alert.desktopNotifyLabel')}</span>
              </label>
            </div>

            <label className="field">
              <span className="eyebrow">{t('alert.noteLabel')}</span>
              <input
                type="text"
                maxLength={200}
                className="input"
                value={note}
                onChange={(e) => setNote(e.target.value)}
                placeholder={t('alert.notePlaceholder')}
              />
            </label>
          </div>

          <div className="dialog__foot">
            <button type="button" className="btn btn--quiet" onClick={onClose} disabled={saving}>
              {t('alert.cancelBtn')}
            </button>
            <button
              type="submit"
              className="btn btn--primary"
              data-testid="alert-rule-save-btn"
              disabled={saving}
            >
              {saving ? t('alert.savingBtn') : t('alert.saveBtn')}
            </button>
          </div>
        </form>
      </div>
    </div>,
    document.body,
  );
};
