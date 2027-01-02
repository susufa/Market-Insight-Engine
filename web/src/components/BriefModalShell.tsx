import React from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';
import { SmartProgressBar } from './SmartProgressBar';

export interface BriefModalShellProps {
  modalRef: React.RefObject<HTMLDivElement | null>;
  onClose: () => void;
  backdropTestId?: string;
  dialogTestId: string;
  closeTestId: string;
  closeAriaLabel: string;
  ariaLabel: string;
  width: string;
  maxHeight: string;
  icon: React.ReactNode;
  title: string;
  subtitle: string;
  toolbar: React.ReactNode;
  showProgress: boolean;
  progressLabel: string;
  children: React.ReactNode;
}

const BACKDROP_STYLE: React.CSSProperties = {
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
};

const DIALOG_STYLE: React.CSSProperties = {
  display: 'flex',
  flexDirection: 'column',
  overflow: 'hidden',
  margin: 0,
  backdropFilter: 'none',
  WebkitBackdropFilter: 'none',
};

export const BriefModalShell: React.FC<BriefModalShellProps> = ({
  modalRef, onClose, backdropTestId, dialogTestId, closeTestId, closeAriaLabel,
  ariaLabel, width, maxHeight, icon, title, subtitle, toolbar, showProgress, progressLabel, children,
}) => {
  const modalNode = (
    <div
      role="presentation"
      data-testid={backdropTestId}
      style={BACKDROP_STYLE}
      onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}
    >
      <div
        ref={modalRef}
        className="dialog selectable"
        role="dialog"
        aria-modal="true"
        aria-label={ariaLabel}
        data-testid={dialogTestId}
        style={{ width, maxHeight, ...DIALOG_STYLE }}
      >
        <div className="dialog__head">
          <div className="flex items-center gap-2">
            {icon}
            <div>
              <h2 className="dialog__title">{title}</h2>
              <p className="text-[length:var(--text-xs)] text-[var(--ink-soft)]">{subtitle}</p>
            </div>
          </div>
          <button
            type="button"
            className="icon-btn"
            onClick={onClose}
            aria-label={closeAriaLabel}
            data-testid={closeTestId}
          >
            <X size={14} />
          </button>
        </div>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] bg-[var(--surface-sunk)] px-4 py-2">
          {toolbar}
        </div>
        {showProgress && <SmartProgressBar active variant="inline" label={progressLabel} />}
        <div className="dialog__body flex min-h-0 flex-1 flex-col gap-3.5 overflow-y-auto p-4">
          {children}
        </div>
      </div>
    </div>
  );
  return typeof document !== 'undefined' ? createPortal(modalNode, document.body) : modalNode;
};
