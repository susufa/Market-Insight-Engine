import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createMemoryStorage,
  type HookRuntimeInstance,
} from '../../test-utils/hookRuntime';

const rt = vi.hoisted(() => ({ current: undefined as unknown as HookRuntimeInstance }));
const resetHookRuntime = () => rt.current.reset();

vi.mock('react', async (importOriginal) => {
  const actual = await importOriginal<typeof import('react')>();
  const { createHookRuntime } = await vi.importActual<typeof import('../../test-utils/hookRuntime')>(
    '../../test-utils/hookRuntime',
  );
  rt.current = createHookRuntime({ effectTiming: 'eager' });
  return { ...actual, ...rt.current.hooks };
});

import { UI_PREF_KEYS, useUiPreferences, type UseUiPreferencesResult } from '../useUiPreferences';

function renderPreferences(): UseUiPreferencesResult {
  return rt.current.render(() => useUiPreferences(), { clearPending: true });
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
