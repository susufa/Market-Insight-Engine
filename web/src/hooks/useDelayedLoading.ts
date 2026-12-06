import { useEffect, useRef, useState } from 'react';

/**
 * Delays showing a loading indicator until `isLoading` lasts longer than `delayMs`
 * (default 250ms), eliminating flicker on fast SSDs and warm memory cache hits.
 * Once shown, keeps it visible for at least `minVisibleMs` (default 280ms) before fading out.
 */
export function useDelayedLoading(
  isLoading: boolean,
  delayMs: number = 250,
  minVisibleMs: number = 280,
): boolean {
  const [visible, setVisible] = useState(false);
  const visibleRef = useRef(false);
  const shownAtRef = useRef<number | null>(null);
  const delayTimerRef = useRef<number | null>(null);
  const hideTimerRef = useRef<number | null>(null);

  useEffect(() => {
    const clearDelay = () => {
      if (delayTimerRef.current !== null) {
        window.clearTimeout(delayTimerRef.current);
        delayTimerRef.current = null;
      }
    };
    const clearHide = () => {
      if (hideTimerRef.current !== null) {
        window.clearTimeout(hideTimerRef.current);
        hideTimerRef.current = null;
      }
    };

    const safeDelay = Math.max(0, delayMs);
    const safeMinVisible = Math.max(0, minVisibleMs);

    if (isLoading) {
      clearHide();
      if (visibleRef.current) {
        return;
      }
      if (safeDelay === 0) {
        visibleRef.current = true;
        shownAtRef.current = Date.now();
        setVisible(true);
        return;
      }
      clearDelay();
      delayTimerRef.current = window.setTimeout(() => {
        delayTimerRef.current = null;
        visibleRef.current = true;
        shownAtRef.current = Date.now();
        setVisible(true);
      }, safeDelay);
      return;
    }

    clearDelay();
    if (!visibleRef.current) {
      return;
    }

    const elapsed = shownAtRef.current !== null ? Date.now() - shownAtRef.current : safeMinVisible;
    const remaining = Math.max(0, safeMinVisible - elapsed);
    if (remaining === 0) {
      visibleRef.current = false;
      shownAtRef.current = null;
      setVisible(false);
      return;
    }

    clearHide();
    hideTimerRef.current = window.setTimeout(() => {
      hideTimerRef.current = null;
      visibleRef.current = false;
      shownAtRef.current = null;
      setVisible(false);
    }, remaining);
  }, [isLoading, delayMs, minVisibleMs]);

  useEffect(() => {
    return () => {
      if (delayTimerRef.current !== null) {
        window.clearTimeout(delayTimerRef.current);
      }
      if (hideTimerRef.current !== null) {
        window.clearTimeout(hideTimerRef.current);
      }
    };
  }, []);

  return visible;
}
