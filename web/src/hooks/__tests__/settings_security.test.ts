// Consolidated domain test suite: settings_security.test.ts
// Sources: v0910SecurityPluginAndUiFixes.test.ts, v093ScheduleDqAndFreshness.test.ts, v099MarketSseAlertsAndProviders.test.ts

import React from 'react';
import { describe, expect, it, vi, afterEach } from 'vitest';
import { renderToStaticMarkup } from 'react-dom/server';
import { I18nProvider } from '../../i18n/I18nContext';
import { ChartWorkspace } from '../../components/ChartWorkspace';
import { InsightDock } from '../../components/InsightDock';
import { SettingsPage } from '../../components/SettingsPage';
import { SettingsQualityTab } from '../../components/SettingsQualityTab';
import { SettingsScheduleTab } from '../../components/SettingsScheduleTab';
import { evaluateMarketFreshness } from '../../lib/marketFreshness';
import type { BarItem, Security } from '../../types';
import { MARKET_SSE_BACKOFF_SCHEDULE_MS } from '../../api';

// --- Merged from v0910SecurityPluginAndUiFixes.test.ts ---
async function _v0910SecurityPluginAndUiFixes_loadSource(relPath: string): Promise<string> {
  const fsModName = 'node:' + 'fs';
  const pathModName = 'node:' + 'path';
  const urlModName = 'node:' + 'url';
  const fs = (await import(/* @vite-ignore */ fsModName)) as {
    readFileSync: (p: string, enc: string) => string;
  };
  const path = (await import(/* @vite-ignore */ pathModName)) as {
    dirname: (p: string) => string;
    resolve: (...parts: string[]) => string;
  };
  const url = (await import(/* @vite-ignore */ urlModName)) as {
    fileURLToPath: (u: string) => string;
  };
  const here = path.dirname(url.fileURLToPath(import.meta.url));
  return fs.readFileSync(path.resolve(here, relPath), 'utf-8');
}

describe('v0.9.10 Security Vault, Audit Logs, Plugin Sandbox & R1 UI Fixes', () => {
  it('keeps App.tsx strictly <= 380 lines', async () => {
    const appSrc = await _v0910SecurityPluginAndUiFixes_loadSource('../../App.tsx');
    const lines = appSrc.replace(/\r\n/g, '\n').split('\n').length;
    expect(lines).toBeLessThanOrEqual(380);
  });

  it('keeps new security & plugin components free of forbidden CSS and undefined tokens', async () => {
    const files = [
      '../../components/SecurityAuditSettingsPanel.tsx',
      '../../components/PluginSandboxList.tsx',
    ];
    for (const f of files) {
      const src = await _v0910SecurityPluginAndUiFixes_loadSource(f);
      expect(src).not.toMatch(/backdrop-filter/i);
      expect(src).not.toMatch(/backdrop-blur/i);
      expect(src).not.toMatch(/text-\[var\(--text-/);
      expect(src).not.toMatch(/--(bg-elevated|bg-surface|line-subtle|ink-primary|ink-secondary|bg-canvas|status-bad)|chip--bad|dialog-backdrop/);
    }
  });

  it('mounts SecurityAuditSettingsPanel in SettingsPage and PluginSandboxList in ModelTrainingModal', async () => {
    const settingsSrc = await _v0910SecurityPluginAndUiFixes_loadSource('../../components/SettingsPage.tsx');
    const modalSrc = await _v0910SecurityPluginAndUiFixes_loadSource('../../components/ModelTrainingModal.tsx');
    expect(settingsSrc).toContain("id: 'security'");
    expect(settingsSrc).toContain('SecurityAuditSettingsPanel');
    expect(modalSrc).toContain('PluginSandboxList');
  });

  it('applies all four v0.9.9 R1 UI fixes cleanly', async () => {
    const css = await _v0910SecurityPluginAndUiFixes_loadSource('../../index.css');
    const chartSrc = await _v0910SecurityPluginAndUiFixes_loadSource('../../components/ChartWorkspace.tsx');
    const displaySrc = await _v0910SecurityPluginAndUiFixes_loadSource('../../hooks/useDisplay.ts');
    const railSrc = await _v0910SecurityPluginAndUiFixes_loadSource('../../components/MossbeamLayout.tsx');

    // 1. TopBar search widened so Ctrl+K does not clip placeholder
    expect(css).toContain('clamp(12.4rem, 15vw, 16.5rem)');
    // 2. Chart floating tools moved to Hero bar in v0.10.8; legend sits cleanly at top: 0.4rem
    expect(css).toMatch(/\.chart-legend\s*\{[^}]*top:\s*0\.4rem;/s);
    // 3. Left rail expand toggle marks data-no-drag and toggles aria-expanded
    expect(railSrc).toContain('data-testid="rail-expand-toggle"');
    expect(railSrc).toContain('data-no-drag="true"');
    expect(railSrc).toContain('e.stopPropagation();');
    // 4. Canvas auto-redraw listens to resize & visibilitychange
    expect(displaySrc).toContain("window.addEventListener('resize', measure)");
    expect(displaySrc).toContain("document.addEventListener('visibilitychange', measure)");
    expect(chartSrc).toContain('redrawNonce');
  });
});

// --- Merged from v093ScheduleDqAndFreshness.test.ts ---
const SAMPLE_SECURITY: Security = {
  symbol: '600519.SH',
  name: '贵州茅台',
  en_name: 'Kweichow Moutai',
  market: 'CN_A',
  asset_type: 'stock',
  listing_status: 'listed',
  region: 'CN',
  currency: 'CNY',
};

const SAMPLE_BARS: BarItem[] = [
  {
    ts: '2026-04-08T00:00:00Z',
    open: 1500,
    high: 1520,
    low: 1490,
    close: 1510,
    volume: 20000,
    amount: 30200000,
  },
  {
    ts: '2026-04-09T00:00:00Z',
    open: 1510,
    high: 1530,
    low: 1500,
    close: 1525,
    volume: 22000,
    amount: 33550000,
  },
];

describe('v0.9.3 Schedules, DQ Quarantine & Chart Freshness C12', () => {
  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('evaluates trading/closed exchange status and weekend-aware C12 staleness accurately', () => {
    // 1. Friday bar checked on Saturday afternoon CST -> NOT stale, market closed
    const satAfternoon = new Date('2026-04-11T07:00:00Z'); // Saturday 15:00 CST
    const resWeekend = evaluateMarketFreshness({
      symbol: '600519.SH',
      market: 'cn_a',
      region: 'CN',
      latestBarTs: '2026-04-10T00:00:00Z', // Friday
      hasBars: true,
      now: satAfternoon,
    });
    expect(resWeekend.marketStatus).toBe('closed');
    expect(resWeekend.isStale).toBe(false);
    expect(resWeekend.expectedLatestDate).toBe('2026-04-10');

    // 2. Tuesday 10:30 CST (in session) -> marketStatus === 'trading'
    const tueSession = new Date('2026-04-14T02:30:00Z'); // Tuesday 10:30 CST
    const resTrading = evaluateMarketFreshness({
      symbol: '600519.SH',
      market: 'cn_a',
      region: 'CN',
      latestBarTs: '2026-04-13T00:00:00Z', // Monday settled
      hasBars: true,
      now: tueSession,
    });
    expect(resTrading.marketStatus).toBe('trading');
    expect(resTrading.isStale).toBe(false);

    // 3. Tuesday 16:00 CST (post close settlement) with Friday bar -> STALE
    const tuePostClose = new Date('2026-04-14T08:00:00Z'); // Tuesday 16:00 CST
    const resStale = evaluateMarketFreshness({
      symbol: '600519.SH',
      market: 'cn_a',
      region: 'CN',
      latestBarTs: '2026-04-10T00:00:00Z',
      hasBars: true,
      now: tuePostClose,
    });
    expect(resStale.marketStatus).toBe('closed');
    expect(resStale.expectedLatestDate).toBe('2026-04-14');
    expect(resStale.isStale).toBe(true);
  });

  it('renders C12 exchange status in ChartWorkspace without stale quick-update button', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-04-15T08:00:00Z'));

    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          bars: SAMPLE_BARS,
          timeframe: '1d',
          adjType: 'none',
          colorScheme: 'CN',
          theme: 'dark',
          symbol: '600519.SH',
          qualityStatus: 'PASS',
          isLoading: false,
          viewKey: 'k1',
          hasLocalMarketData: true,
          isWatchlisted: false,
          onToggleWatchlist: vi.fn(),
          prediction: null,
          quote: null,
          security: SAMPLE_SECURITY,
          isCached: false,
          dataOrigin: 'real_provider',
          onTimeframeChange: vi.fn(),
          onAdjTypeChange: vi.fn(),
          onColorSchemeChange: vi.fn(),
          onOpenProviders: vi.fn(),
          onQuickDemoPull: vi.fn(),
          onCustomPull: vi.fn(),
          onOpenUpdate: vi.fn(),
        }),
      ),
    );

    expect(html).toContain('data-testid="chart-market-status"');
    expect(html).not.toContain('data-testid="chart-stale-update-btn"');
    expect(html).not.toContain('data-testid="chart-stale-notice"');
  });

  it('renders SettingsScheduleTab, SettingsQualityTab, full storage breakdown & InsightDock jump', () => {
    const schedHtml = renderToStaticMarkup(
      React.createElement(I18nProvider, null, React.createElement(SettingsScheduleTab)),
    );
    expect(schedHtml).toContain('data-testid="settings-panel-schedules"');

    const qualHtml = renderToStaticMarkup(
      React.createElement(I18nProvider, null, React.createElement(SettingsQualityTab)),
    );
    expect(qualHtml).toContain('data-testid="settings-panel-quality"');

    const storageHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(SettingsPage, {
          activeTab: 'storage_risk',
          onTabChange: vi.fn(),
          theme: 'dark',
          onToggleTheme: vi.fn(),
          colorScheme: 'CN',
          onColorSchemeChange: vi.fn(),
          fontScale: 'standard',
          onFontScaleChange: vi.fn(),
          dockCollapsed: false,
          onDockCollapsedChange: vi.fn(),
          health: 'live',
          onHealthUpdate: vi.fn(),
          isDesktop: false,
          onResetDefaultIndices: vi.fn(),
        }),
      ),
    );
    expect(storageHtml).toContain('data-testid="settings-storage-full-breakdown"');

    const dockHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(InsightDock, {
          quote: null,
          security: SAMPLE_SECURITY,
          breadth: null,
          sectors: [],
          relative: null,
          latestIndicator: null,
          colorScheme: 'CN',
          qualityStatus: 'PASS',
          isCached: false,
          dataOrigin: 'real_provider',
          sourceInterface: 'local_store',
          totalBars: 2,
          activeTab: 'governance',
          onOpenSettings: vi.fn(),
        }),
      ),
    );
    expect(dockHtml).toContain('data-testid="dock-dq-summary"');
    expect(dockHtml).toContain('data-testid="dock-open-quality-settings"');
  });

});

// --- Merged from v099MarketSseAlertsAndProviders.test.ts ---
async function _v099MarketSseAlertsAndProviders_loadSource(relPath: string): Promise<string> {
  const fsModName = 'node:' + 'fs';
  const pathModName = 'node:' + 'path';
  const urlModName = 'node:' + 'url';
  const fs = (await import(/* @vite-ignore */ fsModName)) as {
    readFileSync: (p: string, enc: string) => string;
  };
  const path = (await import(/* @vite-ignore */ pathModName)) as {
    dirname: (p: string) => string;
    resolve: (...parts: string[]) => string;
  };
  const url = (await import(/* @vite-ignore */ urlModName)) as {
    fileURLToPath: (u: string) => string;
  };
  const here = path.dirname(url.fileURLToPath(import.meta.url));
  return fs.readFileSync(path.resolve(here, relPath), 'utf-8');
}

describe('v0.9.9 Market SSE, Alert Center & Provider Failover UI invariants', () => {
  it('uses exact exponential backoff schedule [1s, 2s, 4s, 8s, 30s]', () => {
    expect([...MARKET_SSE_BACKOFF_SCHEDULE_MS]).toEqual([1000, 2000, 4000, 8000, 30000]);
  });

  it('keeps App.tsx <= 380 lines', async () => {
    const appSrc = await _v099MarketSseAlertsAndProviders_loadSource('../../App.tsx');
    const lines = appSrc.replace(/\r\n/g, '\n').split('\n').length;
    expect(lines).toBeLessThanOrEqual(380);
  });

  it('keeps AlertCenterPopover, AlertRuleModal and ProviderSettingsForm free of backdrop-filter and Tailwind font bugs', async () => {
    const files = [
      '../../components/AlertCenterPopover.tsx',
      '../../components/AlertRuleModal.tsx',
      '../../components/ProviderSettingsForm.tsx',
    ];
    for (const f of files) {
      const src = await _v099MarketSseAlertsAndProviders_loadSource(f);
      expect(src).not.toMatch(/backdrop-filter/i);
      expect(src).not.toMatch(/backdrop-blur/i);
      expect(src).not.toMatch(/text-\[var\(--text-/);
    }
  });

  it('mounts AlertCenterPopover with data-no-drag in TopBar and AlertRuleModal in ChartWorkspace', async () => {
    const topBarSrc = await _v099MarketSseAlertsAndProviders_loadSource('../../components/TopBar.tsx');
    const chartSrc = await _v099MarketSseAlertsAndProviders_loadSource('../../components/ChartWorkspace.tsx');
    const alertSrc = await _v099MarketSseAlertsAndProviders_loadSource('../../components/AlertCenterPopover.tsx');
    expect(topBarSrc).toContain('AlertCenterPopover');
    expect(alertSrc).toContain('data-no-drag="true"');
    expect(alertSrc).toContain('createPortal');
    expect(chartSrc).toContain('AlertRuleModal');
    expect(chartSrc).toContain('SHOW_CHART_ALERT_BUTTON = false');
  });
});
