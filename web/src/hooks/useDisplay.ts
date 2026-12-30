import { useEffect, useLayoutEffect, useRef, useState } from 'react';

export interface Size {
  width: number;
  height: number;
}

/**
 * Observes an element with ResizeObserver (rAF-throttled) so canvas geometry
 * follows the CSS box instead of guessing from window.innerHeight.
 */
export function useElementSize<T extends HTMLElement>() {
  const ref = useRef<T | null>(null);
  const [size, setSize] = useState<Size>({ width: 0, height: 0 });
  const frame = useRef<number>(0);

  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;

    const measure = () => {
      const rect = el.getBoundingClientRect();
      setSize((prev) => {
        const width = Math.max(0, Math.round(rect.width));
        const height = Math.max(0, Math.round(rect.height));
        return prev.width === width && prev.height === height
          ? prev
          : { width, height };
      });
    };

    measure();

    const observer = new ResizeObserver(() => {
      cancelAnimationFrame(frame.current);
      measure();
      frame.current = requestAnimationFrame(measure);
    });
    observer.observe(el);
    window.addEventListener('resize', measure);
    document.addEventListener('visibilitychange', measure);

    return () => {
      observer.disconnect();
      window.removeEventListener('resize', measure);
      document.removeEventListener('visibilitychange', measure);
      cancelAnimationFrame(frame.current);
    };
  }, []);

  return { ref, size };
}

/** Tracks devicePixelRatio + viewport, including live DPR changes (zoom / screen move). */
export function useDisplayProfile() {
  const read = () => ({
    dpr: window.devicePixelRatio || 1,
    width: window.innerWidth,
    height: window.innerHeight,
  });
  const [profile, setProfile] = useState(read);

  useEffect(() => {
    let frame = 0;
    const update = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        const next = read();
        setProfile((prev) =>
          prev.dpr === next.dpr && prev.width === next.width && prev.height === next.height
            ? prev
            : next,
        );
      });
    };

    window.addEventListener('resize', update);

    let mq: MediaQueryList | null = null;
    const watchDpr = () => {
      mq?.removeEventListener('change', onDpr);
      mq = window.matchMedia('(resolution: ' + (window.devicePixelRatio || 1) + 'dppx)');
      try {
        mq.addEventListener('change', onDpr);
      } catch {
        mq.addListener(onDpr);
      }
    };
    const onDpr = () => {
      update();
      watchDpr();
    };

    watchDpr();

    return () => {
      window.removeEventListener('resize', update);
      cancelAnimationFrame(frame);
      try {
        mq?.removeEventListener('change', onDpr);
      } catch {
        mq?.removeListener(onDpr);
      }
    };
  }, []);

  return profile;
}

const FOCUSABLE_SELECTOR = [
  'a[href]',
  'button:not([disabled]):not([aria-disabled="true"])',
  'input:not([disabled]):not([type="hidden"])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ');

/** Returns visible, keyboard-focusable descendants inside `container`. */
export function getFocusableElements(container: HTMLElement | null): HTMLElement[] {
  if (!container) return [];
  const nodes = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
  return nodes.filter((el) => {
    if (el.getAttribute('aria-hidden') === 'true') return false;
    if (el.hasAttribute('disabled') || el.getAttribute('aria-disabled') === 'true') return false;
    if (el.closest('[inert]')) return false;
    return true;
  });
}

export interface UseModalBehaviorOptions {
  containerRef?: React.RefObject<HTMLElement | null>;
  initialFocusRef?: React.RefObject<HTMLElement | null>;
  onBeforeEscape?: () => boolean | void;
}

function collectBackgroundElements(modalNode: HTMLElement | null): HTMLElement[] {
  if (typeof document === 'undefined') return [];
  const root = document.getElementById('root');
  if (!modalNode) return root ? [root] : [];
  if (!root || !root.contains(modalNode)) {
    return root ? [root] : [];
  }
  const hidden: HTMLElement[] = [];
  let cursor: HTMLElement | null = modalNode;
  while (cursor && cursor !== root) {
    const parent: HTMLElement | null = cursor.parentElement;
    if (!parent) break;
    for (const child of Array.from(parent.children)) {
      if (child !== cursor && child instanceof HTMLElement) {
        hidden.push(child);
      }
    }
    cursor = parent;
  }
  return hidden;
}

/**
 * Locks body scrolling, traps `Tab`/`Shift+Tab` inside `containerRef`,
 * marks background siblings/root `inert` + `aria-hidden`, handles Escape
 * (respecting optional `onBeforeEscape`), and restores trigger focus on close.
 */
const modalStack: symbol[] = [];

export function useModalBehavior(
  open: boolean,
  onClose: () => void,
  options?: UseModalBehaviorOptions,
) {
  const onCloseRef = useRef(onClose);
  const onBeforeEscapeRef = useRef(options?.onBeforeEscape);
  const containerRef = options?.containerRef;
  const initialFocusRef = options?.initialFocusRef;

  onCloseRef.current = onClose;
  onBeforeEscapeRef.current = options?.onBeforeEscape;

  useEffect(() => {
    if (!open || typeof document === 'undefined') return;

    const stackToken = Symbol('modal');
    modalStack.push(stackToken);

    const triggerEl = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const containerEl = containerRef?.current ?? null;

    // 1. Background inert + aria-hidden isolation
    const bgTargets = collectBackgroundElements(containerEl);
    const savedAttrs = bgTargets.map((el) => ({
      el,
      hadInert: el.hasAttribute('inert'),
      prevAriaHidden: el.getAttribute('aria-hidden'),
    }));
    for (const { el } of savedAttrs) {
      el.setAttribute('inert', '');
      try {
        (el as HTMLElement & { inert?: boolean }).inert = true;
      } catch {
        /* ignore jsdom readonly */
      }
      el.setAttribute('aria-hidden', 'true');
    }

    // 2. Focus initial target inside dialog (respecting autoFocus / initialFocusRef)
    const focusTimer = window.setTimeout(() => {
      const container = containerRef?.current ?? containerEl;
      if (!container) return;
      const active = document.activeElement;
      if (active instanceof HTMLElement && container.contains(active)) return;
      const preferred =
        initialFocusRef?.current ??
        container.querySelector<HTMLElement>('[data-autofocus], [autofocus]') ??
        getFocusableElements(container)[0];
      if (preferred) {
        preferred.focus();
      } else {
        if (!container.hasAttribute('tabindex')) {
          container.setAttribute('tabindex', '-1');
        }
        container.focus();
      }
    }, 0);

    // 3. Keyboard Escape & Focus Trap (topmost modal layer only)
    const onKey = (event: KeyboardEvent) => {
      if (modalStack[modalStack.length - 1] !== stackToken) return;
      if (event.key === 'Escape') {
        event.stopPropagation();
        if (onBeforeEscapeRef.current?.() === true) {
          return;
        }
        onCloseRef.current();
        return;
      }
      if (event.key === 'Tab') {
        const container = containerRef?.current ?? containerEl;
        if (!container) return;
        const focusables = getFocusableElements(container);
        if (focusables.length === 0) {
          event.preventDefault();
          container.focus();
          return;
        }
        const first = focusables[0];
        const last = focusables[focusables.length - 1];
        const active = document.activeElement as HTMLElement | null;
        if (event.shiftKey) {
          if (!active || active === first || !container.contains(active)) {
            event.preventDefault();
            last.focus();
          }
        } else if (!active || active === last || !container.contains(active)) {
          event.preventDefault();
          first.focus();
        }
      }
    };

    const previousOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    window.addEventListener('keydown', onKey, true);

    return () => {
      const stackIdx = modalStack.lastIndexOf(stackToken);
      if (stackIdx >= 0) modalStack.splice(stackIdx, 1);
      window.clearTimeout(focusTimer);
      document.body.style.overflow = previousOverflow;
      window.removeEventListener('keydown', onKey, true);
      for (const { el, hadInert, prevAriaHidden } of savedAttrs) {
        if (!hadInert) {
          el.removeAttribute('inert');
          try {
            (el as HTMLElement & { inert?: boolean }).inert = false;
          } catch {
            /* ignore */
          }
        }
        if (prevAriaHidden === null) {
          el.removeAttribute('aria-hidden');
        } else {
          el.setAttribute('aria-hidden', prevAriaHidden);
        }
      }
      window.setTimeout(() => {
        if (triggerEl && triggerEl.isConnected && typeof triggerEl.focus === 'function') {
          triggerEl.focus();
          return;
        }
        if (typeof document === 'undefined' || typeof document.querySelector !== 'function') {
          return;
        }
        const fallback = document.querySelector<HTMLElement>('main h1, [data-page-heading], main');
        if (fallback && typeof fallback.focus === 'function') {
          if (!fallback.hasAttribute('tabindex')) fallback.setAttribute('tabindex', '-1');
          fallback.focus();
        }
      }, 0);
    };
  }, [open, containerRef, initialFocusRef]);
}
