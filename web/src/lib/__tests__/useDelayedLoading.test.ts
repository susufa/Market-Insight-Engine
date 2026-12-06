import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type CleanupFn = () => void;

interface HookRuntime {
  states: unknown[];
  refs: Array<{ current: unknown }>;
  effectCleanups: Array<CleanupFn | undefined>;
  pendingEffects: Array<{ index: number; deps?: unknown[]; create: () => void | CleanupFn }>;
  prevDeps: Array<unknown[] | undefined>;
  cursorState: number;
  cursorRef: number;
  cursorEffect: number;
}

const runtime: HookRuntime = {
  states: [],
  refs: [],
  effectCleanups: [],
  pendingEffects: [],
  prevDeps: [],
  cursorState: 0,
  cursorRef: 0,
  cursorEffect: 0,
};

function resetHookRuntime() {
  for (const cleanup of runtime.effectCleanups) {
    if (cleanup) cleanup();
  }
  runtime.states = [];
  runtime.refs = [];
  runtime.effectCleanups = [];
  runtime.pendingEffects = [];
  runtime.prevDeps = [];
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorEffect = 0;
}

vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  return {
    ...actual,
    useState: <T,>(initial: T | (() => T)) => {
      const idx = runtime.cursorState++;
      if (!(idx in runtime.states)) {
        runtime.states[idx] = typeof initial === 'function' ? (initial as () => T)() : initial;
      }
      const setter = (next: T | ((prev: T) => T)) => {
        const cur = runtime.states[idx] as T;
        runtime.states[idx] = typeof next === 'function' ? (next as (prev: T) => T)(cur) : next;
      };
      return [runtime.states[idx] as T, setter] as const;
    },
    useRef: <T,>(initial: T) => {
      const idx = runtime.cursorRef++;
      if (!(idx in runtime.refs)) {
        runtime.refs[idx] = { current: initial };
      }
      return runtime.refs[idx] as { current: T };
    },
    useEffect: (create: () => void | CleanupFn, deps?: unknown[]) => {
      const idx = runtime.cursorEffect++;
      const prev = runtime.prevDeps[idx];
      const changed =
        prev === undefined ||
        deps === undefined ||
        deps.length !== prev.length ||
        deps.some((d, i) => !Object.is(d, prev[i]));
      if (changed) {
        runtime.prevDeps[idx] = deps;
        runtime.pendingEffects.push({ index: idx, deps, create });
      }
    },
  };
});

import { useDelayedLoading } from '../../hooks/useDelayedLoading';

function renderDelayed(isLoading: boolean, delayMs = 250, minVisibleMs = 280): boolean {
  runtime.cursorState = 0;
  runtime.cursorRef = 0;
  runtime.cursorEffect = 0;
  runtime.pendingEffects = [];
  const res = useDelayedLoading(isLoading, delayMs, minVisibleMs);
  for (const eff of runtime.pendingEffects) {
    const oldCleanup = runtime.effectCleanups[eff.index];
    if (oldCleanup) oldCleanup();
    const nextCleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof nextCleanup === 'function' ? nextCleanup : undefined;
  }
  return res;
}

describe('useDelayedLoading', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('window', globalThis);
    resetHookRuntime();
  });

  afterEach(() => {
    resetHookRuntime();
    vi.unstubAllGlobals();
    vi.useRealTimers();
  });

  it('never flickers when fast SSD/cache request completes under 250ms', () => {
    expect(renderDelayed(false)).toBe(false);
    expect(renderDelayed(true)).toBe(false);

    vi.advanceTimersByTime(120);
    expect(renderDelayed(true)).toBe(false);

    // Completes at 180ms (< 250ms)
    vi.advanceTimersByTime(60);
    expect(renderDelayed(false)).toBe(false);

    // Even after advancing past 250ms + 280ms, it stays false
    vi.advanceTimersByTime(500);
    expect(renderDelayed(false)).toBe(false);
  });

  it('shows after 250ms on slow HDD load and enforces 280ms minimum visible window', () => {
    expect(renderDelayed(true)).toBe(false);

    vi.advanceTimersByTime(249);
    expect(renderDelayed(true)).toBe(false);

    // Crosses 250ms threshold -> becomes visible
    vi.advanceTimersByTime(1);
    expect(renderDelayed(true)).toBe(true);

    // Completes shortly after at 310ms (visible for only 60ms so far)
    vi.advanceTimersByTime(60);
    expect(renderDelayed(false)).toBe(true);

    // Must remain visible until 250ms + 280ms = 530ms (still true at 529ms)
    vi.advanceTimersByTime(219);
    expect(renderDelayed(false)).toBe(true);

    // Hides cleanly right at 530ms
    vi.advanceTimersByTime(1);
    expect(renderDelayed(false)).toBe(false);
  });

  it('cancels pending hide cleanly if loading restarts within minVisible window', () => {
    renderDelayed(true);
    vi.advanceTimersByTime(260);
    expect(renderDelayed(true)).toBe(true);

    // Stop loading at 300ms -> hold until 540ms
    vi.advanceTimersByTime(40);
    expect(renderDelayed(false)).toBe(true);

    // Restart loading at 400ms before hide fires
    vi.advanceTimersByTime(100);
    expect(renderDelayed(true)).toBe(true);

    vi.advanceTimersByTime(300);
    expect(renderDelayed(true)).toBe(true);
  });
});
