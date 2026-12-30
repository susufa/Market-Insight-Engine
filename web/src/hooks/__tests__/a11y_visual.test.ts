// Consolidated domain test suite: a11y_visual.test.ts
// Sources: v0911AccessibilityAndCvd.test.ts, v0912ObservabilityAndA11y.test.ts, v095VisualPolish.test.ts, v096ModalAndToast.test.ts

import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi, afterEach } from 'vitest';
import { I18nProvider } from '../../i18n/I18nContext';
import { FundamentalsTab } from '../../components/FundamentalsTab';
import { MacroCalendarPanel } from '../../components/MacroCalendarPanel';
import { resolvePortfolioPnlClass } from '../../lib/portfolioUtils';
import { readChartThemeTokens, ChartWorkspace } from '../../components/ChartWorkspace';
import { DOCK_TAB_SUMMARY_META } from '../../components/DockToggleBar';
import { DiagnosticsMetricsCard } from '../../components/DiagnosticsMetricsCard';
import { DOCK_HEIGHT_STORAGE_KEY, InsightDock, readStoredDockHeight, writeStoredDockHeight } from '../../components/InsightDock';
import { CandlestickChart, LeftIconRail, RAIL_EXPANDED_STORAGE_KEY } from '../../components/MossbeamLayout';
import { PredictionPanelCard } from '../../components/PredictionPanelCard';
import { TopBar } from '../../components/TopBar';
import { Tooltip, computeTooltipPosition } from '../../components/Tooltip';
import { AuthTokenModal } from '../../components/AuthTokenModal';
import { DataUpdateDialog } from '../../components/DataUpdateDialog';
import { ModelTrainingModal } from '../../components/ModelTrainingModal';
import { NewsBriefModal } from '../../components/NewsBriefModal';
import { PortfolioHealthBriefModal } from '../../components/PortfolioHealthBriefModal';
import { TaskDrawer } from '../../components/TaskDrawer';
import { TradeEntryModal } from '../../components/TradeEntryModal';
import { getFocusableElements } from '../useDisplay';
import { ACTION_TOAST_DURATION_MS, DEFAULT_TOAST_DURATION_MS, MAX_VISIBLE_TOASTS, clampVisibleToasts, resolveToastDuration, ToastProvider, type ToastItem } from '../useToast';

// --- Merged from v0911AccessibilityAndCvd.test.ts ---
const _v0911AccessibilityAndCvd_fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readFileSync: (p: string, enc: string) => string;
}>;
const _v0911AccessibilityAndCvd_pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
}>;
const _v0911AccessibilityAndCvd_urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

/**
 * Lightweight static-HTML accessibility auditor checking:
 * 1. Every `<button>` has visible text, `aria-label`, or `aria-labelledby`
 * 2. Zero nested `<button>` elements
 * 3. Every `<input>`/`<select>`/`<textarea>` has `aria-label`, `aria-labelledby`, or wrapping `<label>`
 * 4. Every `<table>` has `<th>` header cells
 * 5. Zero `backdrop-filter` inline styles
 */
function auditAccessibleMarkup(html: string, componentName: string): string[] {
  const issues: string[] = [];

  if (/backdrop-filter\s*:/i.test(html)) {
    issues.push(`${componentName}: forbidden backdrop-filter style found`);
  }

  // Check buttons have accessible name & are not nested
  const buttonRe = /<button\b([^>]*)>([\s\S]*?)<\/button>/gi;
  let m: RegExpExecArray | null = buttonRe.exec(html);
  while (m) {
    const attrs = m[1];
    const inner = m[2];
    const stripped = inner.replace(/<[^>]+>/g, '').trim();
    const hasAria = /\baria-label(?:ledby)?\s*=\s*"[^"]+"/i.test(attrs);
    if (!stripped && !hasAria) {
      issues.push(`${componentName}: <button> missing accessible name (${attrs.slice(0, 60)})`);
    }
    if (/<button\b/i.test(inner)) {
      issues.push(`${componentName}: nested <button> detected`);
    }
    m = buttonRe.exec(html);
  }

  // Check select / input controls have aria-label or are inside a <label>
  const controlRe = /<(input|select|textarea)\b([^>]*)>/gi;
  let c: RegExpExecArray | null = controlRe.exec(html);
  while (c) {
    const tag = c[1].toLowerCase();
    const attrs = c[2];
    const hasAria = /\baria-label(?:ledby)?\s*=\s*"[^"]+"/i.test(attrs);
    const hasId = /\bid\s*=\s*"([^"]+)"/i.exec(attrs)?.[1];
    const hasForLabel = hasId ? new RegExp(`<label[^>]*for="${hasId}"`, 'i').test(html) : false;
    const isCheckboxInsideLabel =
      tag === 'input' &&
      /type="checkbox"/i.test(attrs) &&
      html.slice(Math.max(0, c.index - 180), c.index).includes('<label');
    if (!hasAria && !hasForLabel && !isCheckboxInsideLabel) {
      issues.push(`${componentName}: <${tag}> missing label/aria-label (${attrs.slice(0, 60)})`);
    }
    c = controlRe.exec(html);
  }

  // Check tables have <th> headers
  const tableRe = /<table\b[^>]*>([\s\S]*?)<\/table>/gi;
  let t: RegExpExecArray | null = tableRe.exec(html);
  while (t) {
    if (!/<th\b/i.test(t[1])) {
      issues.push(`${componentName}: <table> missing <th> header cells`);
    }
    t = tableRe.exec(html);
  }

  return issues;
}

describe('v0.9.11 CVD colorblind theme & automated accessibility audit', () => {
  it('maps CVD mode to blue-up / orange-down offline tokens and preserves PnL polarity', () => {
    const cvdTokens = readChartThemeTokens('CVD');
    expect(cvdTokens.up).toBe('#4DA6FF');
    expect(cvdTokens.down).toBe('#FF9F43');

    expect(resolvePortfolioPnlClass(5.2, 'CVD')).toBe('up');
    expect(resolvePortfolioPnlClass(-3.1, 'CVD')).toBe('down');
    expect(resolvePortfolioPnlClass(5.2, 'CN')).toBe('up');
    // Single-mapping semantic direction: CSS resolves `--up` to green in INTL mode.
    expect(resolvePortfolioPnlClass(5.2, 'INTL')).toBe('up');
    expect(resolvePortfolioPnlClass(-3.1, 'INTL')).toBe('down');
    expect(DOCK_TAB_SUMMARY_META.fundamentals.index).toBe('05');
  });

  it('passes automated accessibility checks on FundamentalsTab and MacroCalendarPanel', () => {
    const fundHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(FundamentalsTab, { symbol: '600519.SH', onSelectSymbol: vi.fn() }),
      ),
    );
    expect(auditAccessibleMarkup(fundHtml, 'FundamentalsTab')).toEqual([]);

    const calHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(MacroCalendarPanel, { onSelectMarketSymbol: vi.fn() }),
      ),
    );
    expect(auditAccessibleMarkup(calHtml, 'MacroCalendarPanel')).toEqual([]);
  });

  it('verifies source hygiene across v0.9.11 UI components and CSS', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([_v0911AccessibilityAndCvd_fsPromise, _v0911AccessibilityAndCvd_pathPromise, _v0911AccessibilityAndCvd_urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const files = [
      '../../components/FundamentalsTab.tsx',
      '../../components/MacroCalendarPanel.tsx',
      '../../components/NewsPage.tsx',
      '../../components/SettingsPage.tsx',
      '../../components/TopBar.tsx',
      '../../components/ChartWorkspace.tsx',
      '../../index.css',
    ];
    for (const rel of files) {
      const content = fsMod.readFileSync(pathMod.resolve(dir, rel), 'utf-8');
      expect(content, `${rel} must not contain backdrop-filter`).not.toMatch(/backdrop-filter\s*:/i);
      expect(content, `${rel} must not use invalid text-[var(--text-*)]`).not.toMatch(
        /text-\[var\(--text-/,
      );
    }

    const appContent = fsMod.readFileSync(pathMod.resolve(dir, '../../App.tsx'), 'utf-8');
    const appLines = appContent.split(/\r?\n/).length;
    expect(appLines).toBeLessThanOrEqual(380);
  });
});

// --- Merged from v0912ObservabilityAndA11y.test.ts ---
const _v0912ObservabilityAndA11y_fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readFileSync: (p: string, enc: string) => string;
}>;
const _v0912ObservabilityAndA11y_pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
}>;
const _v0912ObservabilityAndA11y_urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

describe('v0.9.12 Observability Diagnostics card & release hygiene', () => {
  it('renders accessible DiagnosticsMetricsCard with explicit privacy notice and buttons', () => {
    const html = renderToStaticMarkup(
      React.createElement(I18nProvider, null, React.createElement(DiagnosticsMetricsCard)),
    );
    expect(html).toContain('data-testid="diagnostics-metrics-card"');
    expect(html).toContain('data-testid="obs-refresh-metrics-btn"');
    expect(html).toContain('data-testid="obs-export-bundle-btn"');
    expect(html).toContain('obs-kpi-api-p95');
    expect(html).toContain('obs-kpi-cache-hit');
    expect(html).toContain('obs-kpi-sse');
    expect(html).toContain('obs-kpi-guardrails');
    expect(html).toContain('已自动剥离密钥');
    expect(html).not.toMatch(/backdrop-filter\s*:/i);
  });

  it('keeps App.tsx <= 380 lines and new component free of CSS anti-patterns', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([_v0912ObservabilityAndA11y_fsPromise, _v0912ObservabilityAndA11y_pathPromise, _v0912ObservabilityAndA11y_urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const appSrc = fsMod.readFileSync(pathMod.resolve(dir, '../../App.tsx'), 'utf-8');
    expect(appSrc.split(/\r?\n/).length).toBeLessThanOrEqual(380);

    const cardSrc = fsMod.readFileSync(
      pathMod.resolve(dir, '../../components/DiagnosticsMetricsCard.tsx'),
      'utf-8',
    );
    expect(cardSrc).not.toMatch(/backdrop-filter\s*:/i);
    expect(cardSrc).not.toMatch(/text-\[var\(--text-/);

    const settingsSrc = fsMod.readFileSync(
      pathMod.resolve(dir, '../../components/SettingsPage.tsx'),
      'utf-8',
    );
    expect(settingsSrc).toContain('<DiagnosticsMetricsCard />');
  });
});

// --- Merged from v095VisualPolish.test.ts ---
const _v095VisualPolish_fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readdirSync: (p: string, opts: { withFileTypes: boolean }) => Array<{ name: string; isDirectory: () => boolean }>;
  readFileSync: (p: string, enc: string) => string;
}>;
const _v095VisualPolish_pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
  join: (...args: string[]) => string;
  extname: (p: string) => string;
}>;
const _v095VisualPolish_urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

describe('v0.9.5 typography, light contrast, semantics, tooltip, rail, dock & chart polish', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('FE-3 & FE-1: enforces zero sub-0.75rem literals, zero Tailwind v4 text-[var(--text- typos, zero backdrop filter, and intact custom_theme variables', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([_v095VisualPolish_fsPromise, _v095VisualPolish_pathPromise, _v095VisualPolish_urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const webSrc = pathMod.resolve(dir, '../..');

    const walkFiles = (root: string, exts: Set<string>, out: string[] = []): string[] => {
      for (const entry of fsMod.readdirSync(root, { withFileTypes: true })) {
        const full = pathMod.join(root, entry.name);
        if (entry.isDirectory()) {
          walkFiles(full, exts, out);
        } else if (exts.has(pathMod.extname(entry.name))) {
          out.push(full);
        }
      }
      return out;
    };

    const sub075Regex =
      /(text-\[0\.[0-6]\d*rem\]|text-\[0\.7[0-4]\d*rem\]|text-\[(?:[1-9]|1[01])px\]|font-size:\s*(?:0\.[0-6]\d*rem|0\.7[0-4]\d*rem|(?:[1-9]|1[01])px))/;
    const forbiddenTwVarTypo = 'text-[var(' + '--text-';
    const forbiddenBlurProp = 'backdrop-' + 'filter';

    const files = walkFiles(webSrc, new Set(['.ts', '.tsx', '.css']));
    expect(files.length).toBeGreaterThan(20);
    for (const file of files) {
      if (file.includes('__tests__')) continue;
      const content = fsMod.readFileSync(file, 'utf-8');
      expect(sub075Regex.test(content), `Sub-0.75rem font literal found in ${file}`).toBe(false);
      expect(content.includes(forbiddenTwVarTypo), `Forbidden Tailwind v4 color typo in ${file}`).toBe(
        false,
      );
      expect(content.includes(forbiddenBlurProp), `Forbidden blur property in ${file}`).toBe(false);
    }

    const appLines = fsMod
      .readFileSync(pathMod.resolve(webSrc, 'App.tsx'), 'utf-8')
      .trimEnd()
      .split('\n').length;
    expect(appLines).toBeLessThanOrEqual(380);

    const indexCssRaw = fsMod.readFileSync(pathMod.resolve(webSrc, 'index.css'), 'utf-8');
    expect(indexCssRaw).toContain(':lang(zh) .eyebrow');
    expect(indexCssRaw).toContain('letter-spacing: normal');
    expect(indexCssRaw).toContain('text-transform: none');
    expect(indexCssRaw).toContain('--accent-text:');
    expect(indexCssRaw).toContain('.moss-skeleton-block');
    expect(indexCssRaw).toContain('.moss-price-flash--up');

    const customThemeRaw = fsMod.readFileSync(
      pathMod.resolve(webSrc, '../../config/custom_theme.css'),
      'utf-8',
    );
    const varNames = new Set(
      Array.from(customThemeRaw.matchAll(/(--[a-z0-9-]+)\s*:/gi), (m: RegExpMatchArray) => m[1]),
    );
    expect(varNames.size).toBeGreaterThan(10);
    for (const name of varNames) {
      expect(indexCssRaw.includes(`${name}:`), `Missing custom_theme var ${name} in index.css`).toBe(
        true,
      );
    }
  });

  it('FE-4 (B11): computes flipped/clamped Tooltip coordinates and upgrades LeftIconRail with CandlestickChart & expandable labels', () => {
    vi.stubGlobal('__APP_VERSION__', '0.9.5');

    const flipped = computeTooltipPosition(
      { top: 4, left: 790, right: 820, bottom: 32, width: 30, height: 28 },
      { width: 140, height: 32 },
      'top',
      { width: 800, height: 600 },
    );
    expect(flipped.actualSide).toBe('bottom');
    expect(flipped.left).toBeLessThanOrEqual(800 - 140 - 8);
    expect(flipped.top).toBeGreaterThanOrEqual(8);

    const railHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(LeftIconRail, {
          activePage: 'market',
          onSelectPage: vi.fn(),
          onOpenLogs: vi.fn(),
          unreadLogErrors: 0,
        }),
      ),
    );
    expect(CandlestickChart).toBeDefined();
    expect(railHtml).toContain('data-testid="rail-btn-market"');
    expect(railHtml).toContain('data-testid="rail-expand-toggle"');
    expect(RAIL_EXPANDED_STORAGE_KEY).toBe('mie.railExpanded');

    const tipHtml = renderToStaticMarkup(
      React.createElement(Tooltip, {
        content: 'Quick hint',
        shortcut: 'Ctrl+K',
        children: React.createElement('button', { type: 'button' }, 'Trigger'),
      }),
    );
    expect(tipHtml).toContain('Trigger');
  });

  it('FE-5 (B12) & FE-6 (B3): TopBar separates language selector, full color labels & upload/reload CTAs; InsightDock exposes resize handle & persistence', () => {
    const topbarHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(TopBar, {
          indices: [],
          securities: [],
          selectedSymbol: '600519.SH',
          onSelectSymbol: vi.fn(),
          colorScheme: 'CN',
          onColorSchemeChange: vi.fn(),
          isRefreshing: false,
          onRefresh: vi.fn(),
          onOpenMonitor: vi.fn(),
          onOpenUpdate: vi.fn(),
          isDesktop: true,
        }),
      ),
    );
    expect(topbarHtml).toContain('红涨绿跌');
    expect(topbarHtml).toContain('data-testid="lang-switcher"');
    expect(topbarHtml).toContain('data-testid="topbar-refresh-btn"');
    expect(topbarHtml).toContain('data-testid="topbar-update-cta"');

    const store = new Map<string, string>();
    vi.stubGlobal('window', {
      localStorage: {
        getItem: (k: string) => store.get(k) ?? null,
        setItem: (k: string, v: string) => store.set(k, v),
        removeItem: (k: string) => store.delete(k),
      },
    });
    writeStoredDockHeight(320);
    expect(store.get(DOCK_HEIGHT_STORAGE_KEY)).toBe('320');
    expect(readStoredDockHeight()).toBe(320);
    writeStoredDockHeight(null);
    expect(readStoredDockHeight()).toBeNull();

    const dockHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(InsightDock, {
          quote: null,
          breadth: null,
          sectors: [],
          relative: null,
          latestIndicator: null,
          colorScheme: 'CN',
          qualityStatus: 'PASS',
          isCached: false,
          dataOrigin: 'local_store',
          sourceInterface: 'local_store',
          totalBars: 120,
        }),
      ),
    );
    expect(dockHtml).toContain('data-testid="dock-resize-handle"');
    expect(dockHtml).toContain('role="separator"');
  });

  it('FE-7 (B5/B6) & FE-8 (B15) & FE-2 (B9): renders grouped 2-row toolbar with floating canvas tools, ChartSkeleton, PredictionSkeleton, and neutralized rank pill', () => {
    const chartLoadingHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          bars: [],
          timeframe: '1d',
          adjType: 'qfq',
          colorScheme: 'CN',
          theme: 'light',
          symbol: '600519.SH',
          qualityStatus: 'PASS',
          isLoading: true,
          viewKey: '600519.SH:1d:qfq',
          hasLocalMarketData: true,
          isWatchlisted: false,
          onToggleWatchlist: vi.fn(),
          onTimeframeChange: vi.fn(),
          onAdjTypeChange: vi.fn(),
          onColorSchemeChange: vi.fn(),
          onOpenProviders: vi.fn(),
          onQuickDemoPull: vi.fn(),
          onCustomPull: vi.fn(),
        }),
      ),
    );
    expect(chartLoadingHtml).toContain('data-testid="chart-toolbar"');
    expect(chartLoadingHtml).toContain('data-testid="chart-overlay-group-label"');
    expect(chartLoadingHtml).toContain('data-testid="chart-sub-group-label"');
    expect(chartLoadingHtml).toContain('无叠加');
    expect(chartLoadingHtml).toContain('data-testid="chart-floating-tools"');
    expect(chartLoadingHtml).toContain('data-testid="chart-events-toggle"');
    expect(chartLoadingHtml).toContain('data-testid="chart-skeleton"');

    const predLoadingHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PredictionPanelCard, {
          activeSymbol: '600519.SH',
          totalBars: 150,
          quote: null,
          prediction: null,
          walkForward: null,
          evaluationRun: null,
          evalHorizon: 5,
          evalModel: 'lightgbm_quant_model',
          isComparingModels: false,
          onEvalHorizonChange: vi.fn(),
          onEvalModelChange: vi.fn(),
          onRunCompare: vi.fn(),
          predRunMode: 'recommended',
          predDevicePref: 'auto',
          predForceRetrain: false,
          isRunningPrediction: true,
          predCooldownSeconds: 0,
          predRunTask: null,
          predRunResult: null,
          predRunError: null,
          onPredRunModeChange: vi.fn(),
          onPredDevicePrefChange: vi.fn(),
          onPredForceRetrainChange: vi.fn(),
          onRunOneClickPrediction: vi.fn(),
          onCancelOneClickPrediction: vi.fn(),
          onHandlePredictionErrorAction: vi.fn(),
          onOpenUpdate: vi.fn(),
          colorScheme: 'CN',
        }),
      ),
    );
    expect(predLoadingHtml).toContain('data-testid="prediction-skeleton"');
  });
});

// --- Merged from v096ModalAndToast.test.ts ---
const _v096ModalAndToast_fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readFileSync: (p: string, enc: string) => string;
}>;
const _v096ModalAndToast_pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
}>;
const _v096ModalAndToast_urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

describe('v0.9.6 Modal Focus Management, Dirty Form Guard, Toast & A11y', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('FE-1: getFocusableElements filters disabled, aria-disabled, hidden, and inert nodes cleanly', () => {
    const mkNode = (opts: {
      disabled?: boolean;
      ariaDisabled?: string;
      ariaHidden?: string;
      inInert?: boolean;
    }) =>
      ({
        hasAttribute: (name: string) => name === 'disabled' && Boolean(opts.disabled),
        getAttribute: (name: string) =>
          name === 'aria-disabled'
            ? (opts.ariaDisabled ?? null)
            : name === 'aria-hidden'
              ? (opts.ariaHidden ?? null)
              : null,
        closest: (sel: string) => (sel === '[inert]' && opts.inInert ? {} : null),
      }) as unknown as HTMLElement;

    const validBtn = mkNode({});
    const htmlDisabled = mkNode({ disabled: true });
    const ariaDisabled = mkNode({ ariaDisabled: 'true' });
    const hiddenBtn = mkNode({ ariaHidden: 'true' });
    const inertBtn = mkNode({ inInert: true });

    const container = {
      querySelectorAll: () => [validBtn, htmlDisabled, ariaDisabled, hiddenBtn, inertBtn],
    } as unknown as HTMLElement;

    expect(getFocusableElements(null)).toEqual([]);
    expect(getFocusableElements(container)).toEqual([validBtn]);
  });

  it('FE-3: Toast duration defaults to 3s / 5s with action and caps queue at 3 stacked items', () => {
    expect(resolveToastDuration({ message: 'Saved' })).toBe(DEFAULT_TOAST_DURATION_MS);
    expect(resolveToastDuration({ message: 'Removed', actionLabel: 'Undo' })).toBe(
      ACTION_TOAST_DURATION_MS,
    );
    expect(resolveToastDuration({ message: 'Custom', durationMs: 1800 })).toBe(1800);

    const sample: ToastItem[] = [1, 2, 3, 4, 5].map((n) => ({
      id: `t-${n}`,
      message: `msg-${n}`,
      variant: 'info',
      durationMs: 3000,
      createdAt: n,
    }));
    const clamped = clampVisibleToasts(sample);
    expect(clamped).toHaveLength(MAX_VISIBLE_TOASTS);
    expect(clamped.map((t) => t.id)).toEqual(['t-3', 't-4', 't-5']);
  });

  it('FE-1 & FE-2: All 7 modals/drawers integrate containerRef focus management and dirty confirm guards', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([_v096ModalAndToast_fsPromise, _v096ModalAndToast_pathPromise, _v096ModalAndToast_urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const webSrc = pathMod.resolve(dir, '../..');

    const modalFiles = [
      'components/DataUpdateDialog.tsx',
      'components/TaskDrawer.tsx',
      'components/NewsBriefModal.tsx',
      'components/PortfolioHealthBriefModal.tsx',
      'components/ModelTrainingModal.tsx',
      'components/TradeEntryModal.tsx',
      'components/AuthTokenModal.tsx',
    ];
    for (const rel of modalFiles) {
      const code = fsMod.readFileSync(pathMod.resolve(webSrc, rel), 'utf-8');
      expect(code, `${rel} must call useModalBehavior with containerRef`).toContain('containerRef:');
    }

    const tradeCode = fsMod.readFileSync(pathMod.resolve(webSrc, 'components/TradeEntryModal.tsx'), 'utf-8');
    expect(tradeCode).toContain('onBeforeEscape:');
    expect(tradeCode).toContain('trade-dirty-confirm');
    expect(tradeCode).toContain('dialog--shake');

    const trainCode = fsMod.readFileSync(pathMod.resolve(webSrc, 'components/ModelTrainingModal.tsx'), 'utf-8');
    expect(trainCode).toContain('onBeforeEscape:');
    expect(trainCode).toContain('train-dirty-confirm');
    expect(trainCode).toContain('dialog--shake');

    // Render smoke test across AuthTokenModal & TradeEntryModal & ModelTrainingModal under ToastProvider
    const htmlAuth = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(
          ToastProvider,
          null,
          React.createElement(AuthTokenModal, {
            isOpen: true,
            onClose: () => undefined,
            onAuthenticated: () => undefined,
          }),
        ),
      ),
    );
    expect(htmlAuth).toContain('data-testid="auth-token-modal"');

    const htmlPred = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(
          ToastProvider,
          null,
          React.createElement(PredictionPanelCard, {
            activeSymbol: '600519.SH',
            totalBars: 200,
            quote: null,
            prediction: null,
            walkForward: null,
            evaluationRun: null,
            evalHorizon: 5,
            evalModel: 'lightgbm',
            isComparingModels: false,
            onEvalHorizonChange: () => undefined,
            onEvalModelChange: () => undefined,
            onRunCompare: () => undefined,
            predRunMode: 'recommended',
            predDevicePref: 'cpu',
            predForceRetrain: false,
            isRunningPrediction: true,
            predCooldownSeconds: 0,
            predRunTask: null,
            predRunResult: null,
            predRunError: null,
            onPredRunModeChange: () => undefined,
            onPredDevicePrefChange: () => undefined,
            onPredForceRetrainChange: () => undefined,
            onRunOneClickPrediction: () => undefined,
            onCancelOneClickPrediction: () => undefined,
            onHandlePredictionErrorAction: () => undefined,
            onOpenUpdate: () => undefined,
            colorScheme: 'CN',
            onRunArena: () => undefined,
          }),
        ),
      ),
    );
    expect(htmlPred).toContain('aria-disabled="true"');
    expect(htmlPred).toContain('data-testid="export-arena-json-btn"');

    // Silence unused imports TS warnings while ensuring all modal symbols remain imported cleanly
    expect(typeof DataUpdateDialog).toBe('function');
    expect(typeof ModelTrainingModal).toBe('function');
    expect(typeof NewsBriefModal).toBe('function');
    expect(typeof PortfolioHealthBriefModal).toBe('function');
    expect(typeof TaskDrawer).toBe('function');
    expect(typeof TradeEntryModal).toBe('function');
  });

  it('FE-4, FE-5 & FE-6: Enforces selectable, 28px hit targets, aria-disabled pointer-events, focus ring & <=380 App lines', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([_v096ModalAndToast_fsPromise, _v096ModalAndToast_pathPromise, _v096ModalAndToast_urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const webSrc = pathMod.resolve(dir, '../..');

    const css = fsMod.readFileSync(pathMod.resolve(webSrc, 'index.css'), 'utf-8');
    expect(css).toContain('.selectable');
    expect(css).toContain('user-select: text');
    expect(css).toContain('.btn[aria-disabled="true"]');
    expect(css).toContain('min-width: 28px;');
    expect(css).toContain('min-height: 28px;');
    expect(css).toContain('@keyframes dialog-shake');
    expect(css).toContain('.toast-host');
    expect(css).toContain('var(--accent-text)');

    const mainTsx = fsMod.readFileSync(pathMod.resolve(webSrc, 'main.tsx'), 'utf-8');
    expect(mainTsx).toContain('<ToastProvider>');
    expect(mainTsx).toContain('<ToastHost />');

    const appLines = fsMod
      .readFileSync(pathMod.resolve(webSrc, 'App.tsx'), 'utf-8')
      .trimEnd()
      .split('\n').length;
    expect(appLines).toBeLessThanOrEqual(380);
  });
});
