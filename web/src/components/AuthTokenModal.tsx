import React, { useRef, useState } from 'react';
import { KeyRound, Lock, ShieldCheck, X } from 'lucide-react';
import { createAuthSession } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { useI18n } from '../i18n/I18nContext';

interface AuthTokenModalProps {
  isOpen: boolean;
  onClose: () => void;
  onAuthenticated: () => void;
}

export const AuthTokenModal: React.FC<AuthTokenModalProps> = ({
  isOpen,
  onClose,
  onAuthenticated,
}) => {
  const { t } = useI18n();
  const modalRef = useRef<HTMLDivElement | null>(null);
  const [token, setToken] = useState('');
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useModalBehavior(isOpen, onClose, { containerRef: modalRef });

  if (!isOpen) return null;

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const clean = token.trim();
    if (!clean || busy) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      await createAuthSession(clean);
      setToken('');
      onAuthenticated();
    } catch {
      setErrorMsg(t('auth.invalidError'));
    } finally {
      setBusy(false);
    }
  };

  return (
    <div
      className="modal-backdrop"
      role="presentation"
      onMouseDown={(e) => {
        if (e.target === e.currentTarget && !busy) onClose();
      }}
    >
      <div
        ref={modalRef}
        className="modal max-w-md"
        role="dialog"
        aria-modal="true"
        aria-labelledby="auth-modal-title"
        data-testid="auth-token-modal"
      >
        <div className="modal__head">
          <div className="flex items-center gap-2">
            <Lock size={15} className="text-[var(--accent)]" />
            <h2 id="auth-modal-title" className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
              {t('auth.title')}
            </h2>
          </div>
          <button
            type="button"
            className="btn btn--icon h-7 w-7"
            onClick={onClose}
            aria-label={t('auth.cancelBtn')}
          >
            <X size={14} />
          </button>
        </div>

        <form className="modal__body flex flex-col gap-3" onSubmit={(e) => void handleSubmit(e)}>
          <p className="text-[length:var(--text-sm)] leading-relaxed text-[var(--ink-soft)]">
            {t('auth.desc')}
          </p>

          <label className="flex flex-col gap-1.5">
            <span className="eyebrow">{t('auth.tokenLabel')}</span>
            <div className="flex items-center gap-2 rounded-md border border-[var(--line-strong)] bg-[var(--surface-sunk)] px-3 py-2">
              <KeyRound size={14} className="shrink-0 text-[var(--ink-faint)]" />
              <input
                type="password"
                autoFocus
                autoComplete="off"
                value={token}
                onChange={(e) => setToken(e.target.value)}
                placeholder={t('auth.placeholder')}
                data-testid="auth-token-input"
                className="w-full bg-transparent text-[length:var(--text-sm)] text-[var(--ink)] outline-none placeholder:text-[var(--ink-faint)]"
              />
            </div>
          </label>

          {errorMsg && (
            <div
              role="alert"
              data-testid="auth-token-error"
              className="rounded border border-[var(--danger-ink)] bg-[var(--surface-sunk)] px-3 py-2 text-[length:var(--text-xs)] text-[var(--danger-ink)]"
            >
              {errorMsg}
            </div>
          )}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              className="btn btn--ghost"
              onClick={onClose}
              disabled={busy}
            >
              {t('auth.cancelBtn')}
            </button>
            <button
              type="submit"
              className="btn btn--primary"
              data-testid="auth-token-submit"
              disabled={busy || !token.trim()}
            >
              <ShieldCheck size={14} />
              <span>{busy ? t('auth.submittingBtn') : t('auth.submitBtn')}</span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
};
