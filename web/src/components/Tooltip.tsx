import React, { useCallback, useEffect, useId, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

export type TooltipSide = 'top' | 'right' | 'bottom' | 'left';

export interface TooltipProps {
  content: React.ReactNode;
  shortcut?: string;
  side?: TooltipSide;
  delayMs?: number;
  disabled?: boolean;
  children: React.ReactElement<Record<string, unknown>>;
}

interface TooltipCoords {
  top: number;
  left: number;
  actualSide: TooltipSide;
}

export function computeTooltipPosition(
  triggerRect: { top: number; left: number; right: number; bottom: number; width: number; height: number },
  tipSize: { width: number; height: number },
  preferredSide: TooltipSide,
  viewport: { width: number; height: number },
): TooltipCoords {
  const offset = 8;
  const margin = 8;
  const w = Math.max(40, tipSize.width);
  const h = Math.max(24, tipSize.height);

  let actualSide: TooltipSide = preferredSide;
  if (preferredSide === 'top' && triggerRect.top - h - offset < margin) {
    actualSide = 'bottom';
  } else if (preferredSide === 'bottom' && triggerRect.bottom + h + offset > viewport.height - margin) {
    actualSide = 'top';
  } else if (preferredSide === 'right' && triggerRect.right + w + offset > viewport.width - margin) {
    actualSide = 'left';
  } else if (preferredSide === 'left' && triggerRect.left - w - offset < margin) {
    actualSide = 'right';
  }

  let top = 0;
  let left = 0;
  if (actualSide === 'top') {
    top = triggerRect.top - h - offset;
    left = triggerRect.left + triggerRect.width / 2 - w / 2;
  } else if (actualSide === 'bottom') {
    top = triggerRect.bottom + offset;
    left = triggerRect.left + triggerRect.width / 2 - w / 2;
  } else if (actualSide === 'right') {
    top = triggerRect.top + triggerRect.height / 2 - h / 2;
    left = triggerRect.right + offset;
  } else {
    top = triggerRect.top + triggerRect.height / 2 - h / 2;
    left = triggerRect.left - w - offset;
  }

  const clampedLeft = Math.max(margin, Math.min(left, Math.max(margin, viewport.width - w - margin)));
  const clampedTop = Math.max(margin, Math.min(top, Math.max(margin, viewport.height - h - margin)));
  return { top: clampedTop, left: clampedLeft, actualSide };
}

/**
 * Pure-matte instant tooltip rendered via React Portal with <=150ms hover/focus delay,
 * viewport auto-flipping/clamping, Escape dismissal, and aria-describedby binding.
 */
export const Tooltip: React.FC<TooltipProps> = ({
  content,
  shortcut,
  side = 'top',
  delayMs = 100,
  disabled = false,
  children,
}) => {
  const tooltipId = useId();
  const [open, setOpen] = useState(false);
  const [coords, setCoords] = useState<TooltipCoords>({ top: -9999, left: -9999, actualSide: side });
  const timerRef = useRef<number | null>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const tipRef = useRef<HTMLDivElement | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null && typeof window !== 'undefined') {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const hide = useCallback(() => {
    clearTimer();
    setOpen(false);
  }, [clearTimer]);

  const scheduleShow = useCallback(
    (targetEl: EventTarget | null) => {
      if (disabled || !content) return;
      if (targetEl && targetEl instanceof HTMLElement) {
        triggerRef.current = targetEl;
      }
      clearTimer();
      const clampedDelay = Math.max(0, Math.min(150, delayMs));
      if (clampedDelay === 0 || typeof window === 'undefined') {
        setOpen(true);
        return;
      }
      timerRef.current = window.setTimeout(() => {
        timerRef.current = null;
        setOpen(true);
      }, clampedDelay);
    },
    [disabled, content, delayMs, clearTimer],
  );

  useEffect(() => clearTimer, [clearTimer]);

  useEffect(() => {
    if (disabled) hide();
  }, [disabled, hide]);

  useEffect(() => {
    if (!open || typeof window === 'undefined') return;
    const syncPosition = () => {
      const el = triggerRef.current;
      if (!el || typeof el.getBoundingClientRect !== 'function') return;
      const rect = el.getBoundingClientRect();
      const tipRect = tipRef.current?.getBoundingClientRect();
      setCoords(
        computeTooltipPosition(
          rect,
          { width: tipRect?.width ?? 160, height: tipRect?.height ?? 28 },
          side,
          { width: window.innerWidth, height: window.innerHeight },
        ),
      );
    };
    syncPosition();
    const raf = window.requestAnimationFrame(syncPosition);
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') hide();
    };
    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('scroll', syncPosition, true);
    window.addEventListener('resize', syncPosition);
    return () => {
      window.cancelAnimationFrame(raf);
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('scroll', syncPosition, true);
      window.removeEventListener('resize', syncPosition);
    };
  }, [open, side, hide]);

  const childProps = children.props;
  const origMouseEnter = childProps.onMouseEnter as ((e: React.MouseEvent) => void) | undefined;
  const origMouseLeave = childProps.onMouseLeave as ((e: React.MouseEvent) => void) | undefined;
  const origFocus = childProps.onFocus as ((e: React.FocusEvent) => void) | undefined;
  const origBlur = childProps.onBlur as ((e: React.FocusEvent) => void) | undefined;

  const trigger = React.cloneElement(children, {
    'aria-describedby': open && content ? tooltipId : childProps['aria-describedby'],
    onMouseEnter: (e: React.MouseEvent) => {
      scheduleShow(e.currentTarget);
      origMouseEnter?.(e);
    },
    onMouseLeave: (e: React.MouseEvent) => {
      hide();
      origMouseLeave?.(e);
    },
    onFocus: (e: React.FocusEvent) => {
      scheduleShow(e.currentTarget);
      origFocus?.(e);
    },
    onBlur: (e: React.FocusEvent) => {
      hide();
      origBlur?.(e);
    },
  });

  const portalTarget =
    open && content && !disabled && typeof document !== 'undefined' && document.body
      ? document.body
      : null;

  return (
    <>
      {trigger}
      {portalTarget &&
        createPortal(
          <div
            ref={tipRef}
            id={tooltipId}
            role="tooltip"
            data-testid="moss-tooltip"
            data-side={coords.actualSide}
            className="moss-tooltip"
            style={{ top: `${coords.top}px`, left: `${coords.left}px` }}
          >
            <span>{content}</span>
            {shortcut && <kbd className="moss-tooltip__kbd">{shortcut}</kbd>}
          </div>,
          portalTarget,
        )}
    </>
  );
};
