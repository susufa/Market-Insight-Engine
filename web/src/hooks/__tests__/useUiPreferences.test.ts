import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

type CleanupFn = () => void;

interface HookRuntime {
  states: unknown[];
  effectCleanups: Array<CleanupFn | undefined>;
  pendingEffects: Array<{ index: number; deps?: unknown[]; create: () => void | CleanupFn }>;
  prevDeps: Array<unknown[] | undefined>;
  cursorState: number;
  cursorEffect: number;
}

const runtime: HookRuntime = {
  states: [],
  effectCleanups: [],
  pendingEffects: [],
  prevDeps: [],
  cursorState: 0,
  cursorEffect: 0,
};

function resetHookRuntime() {
  for (const cleanup of runtime.effectCleanups) {
    if (cleanup) cleanup();
  }
  runtime.states = [];
  runtime.effectCleanups = [];
  runtime.pendingEffects = [];
  runtime.prevDeps = [];
  runtime.cursorState = 0;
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
    useCallback: <T extends (...args: never[]) => unknown>(fn: T) => fn,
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

import { UI_PREF_KEYS, useUiPreferences, type UseUiPreferencesResult } from '../useUiPreferences';

function createMemoryStorage(initial: Record<string, string> = {}): Storage {
  const store = new Map<string, string>(Object.entries(initial));
  return {
    get length() {
      return store.size;
    },
    clear() {
      store.clear();
    },
    getItem(key: string) {
      return store.has(key) ? (store.get(key) ?? null) : null;
    },
    key(index: number) {
      return Array.from(store.keys())[index] ?? null;
    },
    removeItem(key: string) {
      store.delete(key);
    },
    setItem(key: string, value: string) {
      store.set(key, String(value));
    },
  };
}

function renderPreferences(): UseUiPreferencesResult {
  runtime.cursorState = 0;
  runtime.cursorEffect = 0;
  runtime.pendingEffects = [];
  const res = useUiPreferences();
  for (const eff of runtime.pendingEffects) {
    const oldCleanup = runtime.effectCleanups[eff.index];
    if (oldCleanup) oldCleanup();
    const nextCleanup = eff.create();
    runtime.effectCleanups[eff.index] = typeof nextCleanup === 'function' ? nextCleanup : undefined;
  }
  return res;
}

describe('useUiPreferences', () => {
  let dataset: Record<string, string | undefined>;

  beforeEach(() => {
    resetHookRuntime();
    dataset = {};
    const storage = createMemoryStorage();
    vi.stubGlobal('document', { documentElement: { dataset } });
    vi.stubGlobal('localStorage', storage);
    vi.stubGlobal('window', { localStorage: storage });
  });

  afterEach(() => {
    resetHookRuntime();
    vi.unstubAllGlobals();
  });

  it('returns safe defaults on first load with empty storage', () => {
    const prefs = renderPreferences();

    expect(prefs.colorScheme).toBe('CN');
    expect(prefs.fontScale).toBe('standard');
    expect(prefs.dockCollapsed).toBe(true);
    expect(dataset.fontScale).toBe('standard');
  });

  it('persists updates to localStorage and restores across remounts', () => {
    let prefs = renderPreferences();
    prefs.setColorScheme('INTL');
    prefs.setFontScale('comfortable');
    prefs.setDockCollapsed(false);

    prefs = renderPreferences();
    expect(prefs.colorScheme).toBe('INTL');
    expect(prefs.fontScale).toBe('comfortable');
    expect(prefs.dockCollapsed).toBe(false);
    expect(window.localStorage.getItem(UI_PREF_KEYS.colorScheme)).toBe('INTL');
    expect(window.localStorage.getItem(UI_PREF_KEYS.fontScale)).toBe('comfortable');
    expect(window.localStorage.getItem(UI_PREF_KEYS.dockCollapsed)).toBe('false');

    // Simulate full unmount + fresh mount
    resetHookRuntime();
    dataset = {};
    vi.stubGlobal('document', { documentElement: { dataset } });

    const remounted = renderPreferences();
    expect(remounted.colorScheme).toBe('INTL');
    expect(remounted.fontScale).toBe('comfortable');
    expect(remounted.dockCollapsed).toBe(false);
    expect(dataset.fontScale).toBe('comfortable');
  });

  it('synchronizes document.documentElement.dataset.fontScale on init and updates', () => {
    const preseeded = createMemoryStorage({
      [UI_PREF_KEYS.fontScale]: 'comfortable',
    });
    vi.stubGlobal('localStorage', preseeded);
    vi.stubGlobal('window', { localStorage: preseeded });

    let prefs = renderPreferences();
    expect(prefs.fontScale).toBe('comfortable');
    expect(dataset.fontScale).toBe('comfortable');

    prefs.setFontScale('standard');
    expect(dataset.fontScale).toBe('standard');
    prefs = renderPreferences();
    expect(prefs.fontScale).toBe('standard');
    expect(dataset.fontScale).toBe('standard');

    prefs.toggleFontScale();
    expect(dataset.fontScale).toBe('comfortable');
    prefs = renderPreferences();
    expect(prefs.fontScale).toBe('comfortable');
  });

  it('falls back to valid defaults when localStorage contains corrupted or invalid values', () => {
    const corrupted = createMemoryStorage({
      [UI_PREF_KEYS.colorScheme]: 'RAINBOW',
      [UI_PREF_KEYS.fontScale]: 'giant-48px',
      [UI_PREF_KEYS.dockCollapsed]: '{invalid-json',
    });
    vi.stubGlobal('localStorage', corrupted);
    vi.stubGlobal('window', { localStorage: corrupted });

    const prefs = renderPreferences();
    expect(prefs.colorScheme).toBe('CN');
    expect(prefs.fontScale).toBe('standard');
    expect(prefs.dockCollapsed).toBe(true);
    expect(dataset.fontScale).toBe('standard');
  });

  it('degrades gracefully to in-memory state when localStorage throws exceptions', () => {
    const throwingStorage: Storage = {
      length: 0,
      clear: () => {
        throw new Error('SecurityError');
      },
      getItem: () => {
        throw new Error('PrivateModeError');
      },
      key: () => null,
      removeItem: () => {
        throw new Error('PrivateModeError');
      },
      setItem: () => {
        throw new Error('QuotaExceededError');
      },
    };
    vi.stubGlobal('localStorage', throwingStorage);
    vi.stubGlobal('window', { localStorage: throwingStorage });

    expect(() => renderPreferences()).not.toThrow();
    let prefs = renderPreferences();
    expect(prefs.colorScheme).toBe('CN');
    expect(prefs.fontScale).toBe('standard');
    expect(prefs.dockCollapsed).toBe(true);

    expect(() => {
      prefs.setColorScheme('INTL');
      prefs.setFontScale('comfortable');
      prefs.toggleDockCollapsed();
    }).not.toThrow();

    prefs = renderPreferences();
    expect(prefs.colorScheme).toBe('INTL');
    expect(prefs.fontScale).toBe('comfortable');
    expect(prefs.dockCollapsed).toBe(false);
    expect(dataset.fontScale).toBe('comfortable');
  });
});
