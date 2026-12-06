import React from 'react';
import { useI18n } from '../i18n/I18nContext';

export interface SmartProgressBarProps {
  /** Whether the progress bar should currently be displayed (driven by useDelayedLoading). */
  active: boolean;
  /** `top`: 2.5px bar pinned beneath the top bar edge. `inline`: 3px compact panel bar. */
  variant?: 'top' | 'inline';
  /** Optional concise status caption shown alongside the inline variant. */
  label?: string;
  className?: string;
  testId?: string;
}

export const SmartProgressBar: React.FC<SmartProgressBarProps> = ({
  active,
  variant = 'inline',
  label,
  className = '',
  testId,
}) => {
  const { t } = useI18n();
  if (!active) return null;

  if (variant === 'top') {
    return (
      <div
        className={`smart-progress smart-progress--top ${className}`.trim()}
        role="progressbar"
        aria-label={label ?? t('prog.topAria')}
        aria-busy="true"
        data-testid={testId ?? 'smart-progress-top'}
      >
        <div className="smart-progress__track">
          <div className="smart-progress__bar" />
        </div>
      </div>
    );
  }

  return (
    <div
      className={`smart-progress smart-progress--inline ${className}`.trim()}
      role="progressbar"
      aria-label={label ?? t('prog.inlineAria')}
      aria-busy="true"
      data-testid={testId ?? 'smart-progress-inline'}
    >
      {label && <span className="smart-progress__label">{label}</span>}
      <div className="smart-progress__track">
        <div className="smart-progress__bar" />
      </div>
    </div>
  );
};
