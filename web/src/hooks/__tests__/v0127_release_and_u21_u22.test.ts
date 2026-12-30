import { describe, expect, it } from 'vitest';
import { createFormDraftReducer, type FormDraftState } from '../useFormDraft';
import {
  computeEffectiveMarketLayout,
  parseChartOverlay,
  parseChartSub,
} from '../useUiPreferences';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { enUS } from '../../i18n/enUS';

async function loadText(relPath: string): Promise<string> {
  const fsMod = (await import(/* @vite-ignore */ 'node:' + 'fs')) as {
    readFileSync: (p: string, enc: string) => string;
  };
  const pathMod = (await import(/* @vite-ignore */ 'node:' + 'path')) as {
    dirname: (p: string) => string;
    resolve: (...parts: string[]) => string;
  };
  const urlMod = (await import(/* @vite-ignore */ 'node:' + 'url')) as {
    fileURLToPath: (u: string) => string;
  };
  return fsMod.readFileSync(
    pathMod.resolve(pathMod.dirname(urlMod.fileURLToPath(import.meta.url)), relPath),
    'utf8',
  );
}

function extractPlaceholders(value: string): string[] {
  const matches = value.match(/\{([a-zA-Z0-9_]+)\}/g) ?? [];
  return Array.from(new Set(matches)).sort();
}

describe('v0.12.7 U21–U22 release readiness, form draft guards & i18n parity', () => {
  it('U21: useFormDraft reducer preserves unsaved edits on save failure and supports retry/commit/reset', () => {
    const eq = (a: { single: string; sector: string }, b: { single: string; sector: string }) =>
      a.single.trim() === b.single.trim() && a.sector.trim() === b.sector.trim();
    const reducer = createFormDraftReducer(eq);

    let state: FormDraftState<{ single: string; sector: string }> = {
      baseline: { single: '30.00', sector: '50.00' },
      draft: { single: '30.00', sector: '50.00' },
      dirty: false,
      error: null,
    };

    // Edit draft -> dirty=true
    state = reducer(state, { type: 'PATCH', partial: { single: '25.00' } });
    expect(state.dirty).toBe(true);
    expect(state.draft).toEqual({ single: '25.00', sector: '50.00' });
    expect(state.baseline).toEqual({ single: '30.00', sector: '50.00' });

    // Simulated save failure preserves draft verbatim for retry
    state = reducer(state, { type: 'SET_ERROR', error: 'Network timeout' });
    expect(state.dirty).toBe(true);
    expect(state.draft).toEqual({ single: '25.00', sector: '50.00' });
    expect(state.error).toBe('Network timeout');

    // Trailing whitespace matching baseline resolves dirty cleanly
    state = reducer(state, { type: 'PATCH', partial: { single: ' 30.00 ' } });
    expect(state.dirty).toBe(false);
    expect(state.error).toBeNull();

    // Edit again and commit -> updates baseline & clears dirty
    state = reducer(state, { type: 'PATCH', partial: { sector: '40.00' } });
    expect(state.dirty).toBe(true);
    state = reducer(state, { type: 'COMMIT' });
    expect(state.dirty).toBe(false);
    expect(state.baseline).toEqual({ single: ' 30.00 ', sector: '40.00' });

    // Explicit reset replaces baseline and draft
    state = reducer(state, { type: 'RESET', value: { single: '20.00', sector: '35.00' } });
    expect(state.dirty).toBe(false);
    expect(state.draft).toEqual({ single: '20.00', sector: '35.00' });
    expect(state.error).toBeNull();
  });

  it('U21: PortfolioPage adopts useFormDraft and config forms guard against late server overwrites', async () => {
    const portfolioSrc = await loadText('../../components/PortfolioPage.tsx');
    expect(portfolioSrc).toContain("from '../hooks/useFormDraft'");
    expect(portfolioSrc).toContain('const riskDraft = useFormDraft');
    expect(portfolioSrc).toContain('data-testid="risk-single-limit-input"');
    expect(portfolioSrc).toContain('data-testid="risk-sector-limit-input"');
    expect(portfolioSrc).toContain('data-testid="risk-retry-save-btn"');
    expect(portfolioSrc).toContain('data-testid="risk-conflict-banner"');
    expect(portfolioSrc).toContain('data-testid="risk-accept-server-btn"');

    const newsLlmSrc = await loadText('../../components/NewsLlmConfigForm.tsx');
    expect(newsLlmSrc).toContain('hydratedOnceRef');
    expect(newsLlmSrc).toContain('dirtyRef.current');
    expect(newsLlmSrc).toMatch(/if\s*\(!hydratedOnceRef\.current\s*\|\|\s*!dirtyRef\.current\)/);

    const providerSrc = await loadText('../../components/ProviderSettingsForm.tsx');
    expect(providerSrc).toContain("from '../lib/requestGuard'");
    expect(providerSrc).toContain('loadGuardRef.current.next');
    expect(providerSrc).toContain('loadGuardRef.current.isCurrent');
    expect(providerSrc).toMatch(/if\s*\(!hydratedOnceRef\.current\s*\|\|\s*!dirtyRef\.current\)/);
  });

  it('U21: trilingual dictionaries stay strictly aligned on keys and placeholder parameters', () => {
    const zhKeys = Object.keys(zhCN).sort();
    const twKeys = Object.keys(zhTW).sort();
    const enKeys = Object.keys(enUS).sort();

    expect(twKeys).toEqual(zhKeys);
    expect(enKeys).toEqual(zhKeys);
    expect(zhKeys.length).toBeGreaterThanOrEqual(1865);

    const mismatches: string[] = [];
    for (const key of zhKeys) {
      const k = key as keyof typeof zhCN;
      const pZh = extractPlaceholders(zhCN[k]);
      const pTw = extractPlaceholders(zhTW[k]);
      const pEn = extractPlaceholders(enUS[k]);
      if (pZh.join(',') !== pTw.join(',') || pZh.join(',') !== pEn.join(',')) {
        mismatches.push(`${key}: zh=[${pZh}] tw=[${pTw}] en=[${pEn}]`);
      }
    }
    expect(mismatches).toEqual([]);
  });

  it('U21: custom-theme.css remains CSP-safe external link and App.tsx respects <=380 line budget', async () => {
    const settingsSrc = await loadText('../../components/SettingsPage.tsx');
    expect(settingsSrc).toContain('custom-theme.css?t=');

    const indexCss = await loadText('../../index.css');
    expect(indexCss).toContain('@layer base');
    expect(indexCss).toContain('--focus-ring');
    expect(indexCss).toContain('--space-1');

    const appSrc = await loadText('../../App.tsx');
    const appLines = appSrc.split(/\r?\n/).length;
    expect(appLines).toBeLessThanOrEqual(380);
  });

  it('U22: corrupted/missing UI preferences fall back safely without mutating layout mode', () => {
    expect(parseChartOverlay(null)).toBe('MA');
    expect(parseChartOverlay('CORRUPTED')).toBe('MA');
    expect(parseChartOverlay('BOLL')).toBe('BOLL');

    expect(parseChartSub(undefined)).toBe('VOL');
    expect(parseChartSub('INVALID')).toBe('VOL');
    expect(parseChartSub('MACD')).toBe('MACD');

    const narrow = computeEffectiveMarketLayout({
      viewportWidth: 1024,
      viewportHeight: 640,
      userFocusMode: false,
      userDockCollapsed: false,
    });
    expect(narrow.columns).toBe('stacked');
    expect(narrow.autoCollapsedDock).toBe(true);
    expect(narrow.effectiveDockCollapsed).toBe(true);

    const hysteresisSplit = computeEffectiveMarketLayout({
      viewportWidth: 1179,
      viewportHeight: 800,
      userFocusMode: false,
      userDockCollapsed: false,
      prevColumns: 'split',
    });
    expect(hysteresisSplit.columns).toBe('split');
    expect(hysteresisSplit.effectiveDockCollapsed).toBe(false);
  });

  it('U22: web package.json and package-lock.json match coordinated release version 0.12.7', async () => {
    const pkg = JSON.parse(await loadText('../../../package.json')) as { version: string };
    const lock = JSON.parse(await loadText('../../../package-lock.json')) as {
      version: string;
      packages: Record<string, { version?: string }>;
    };
    expect(pkg.version).toBe('0.12.7');
    expect(lock.version).toBe('0.12.7');
    expect(lock.packages['']?.version).toBe('0.12.7');
  });
});
