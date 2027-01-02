import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n/I18nContext';
import { NewsBriefModal } from '../../components/NewsBriefModal';
import { PortfolioHealthBriefModal } from '../../components/PortfolioHealthBriefModal';
import { BriefModalShell } from '../../components/BriefModalShell';
import { drawEquityDrawdownChart, prepareHiDpiCanvas } from '../../lib/canvasUtils';

async function readText(relFromTestDir: string): Promise<string> {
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
    pathMod.resolve(pathMod.dirname(urlMod.fileURLToPath(import.meta.url)), relFromTestDir),
    'utf-8',
  );
}

interface MockCanvasEnv {
  canvas: HTMLCanvasElement;
  calls: Array<{ method: string; args: unknown[] }>;
  setThemeTokens: (tokens: Record<string, string>) => void;
}

function createMockCanvasEnv(dpr = 1.5, tokens: Record<string, string> = {}): MockCanvasEnv {
  const calls: Array<{ method: string; args: unknown[] }> = [];
  let activeTokens = { ...tokens };

  const record = (method: string) => (...args: unknown[]) => {
    calls.push({ method, args });
  };

  const ctx = {
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    font: '',
    globalAlpha: 1,
    save: record('save'),
    restore: record('restore'),
    setTransform: record('setTransform'),
    scale: record('scale'),
    fillRect: record('fillRect'),
    strokeRect: record('strokeRect'),
    beginPath: record('beginPath'),
    closePath: record('closePath'),
    moveTo: record('moveTo'),
    lineTo: record('lineTo'),
    stroke: record('stroke'),
    fill: record('fill'),
    fillText: record('fillText'),
    setLineDash: record('setLineDash'),
    arc: record('arc'),
  };

  const canvas = {
    width: 0,
    height: 0,
    getContext: (kind: string) => (kind === '2d' ? ctx : null),
  } as unknown as HTMLCanvasElement;

  vi.stubGlobal('window', { devicePixelRatio: dpr });
  vi.stubGlobal('document', { documentElement: {} });
  vi.stubGlobal('getComputedStyle', () => ({
    getPropertyValue: (name: string) => activeTokens[name] ?? '',
  }));

  return {
    canvas,
    calls,
    setThemeTokens: (next) => {
      activeTokens = { ...next };
    },
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('v0.13.8 C12: Brief modal outer shell & single focus registration', () => {
  it('NewsBriefModal and PortfolioHealthBriefModal keep SSR invariants and single useModalBehavior', async () => {
    const newsClosed = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(NewsBriefModal, {
          isOpen: false,
          watchlistSymbols: ['600519.SH'],
          hasCloudLlmReady: false,
          onClose: () => undefined,
          onOpenLlmSettings: () => undefined,
          onSelectMarketSymbol: () => undefined,
        }),
      ),
    );
    expect(newsClosed).toBe('');

    const newsOpen = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(NewsBriefModal, {
          isOpen: true,
          watchlistSymbols: ['600519.SH'],
          hasCloudLlmReady: false,
          onClose: () => undefined,
          onOpenLlmSettings: () => undefined,
          onSelectMarketSymbol: () => undefined,
        }),
      ),
    );
    expect(newsOpen).toContain('role="presentation"');
    expect(newsOpen).toContain('z-index:1250');
    expect(newsOpen).toContain('role="dialog"');
    expect(newsOpen).toContain('aria-modal="true"');
    expect(newsOpen).toContain('class="dialog selectable"');
    expect(newsOpen).toContain('data-testid="news-brief-modal"');
    expect(newsOpen).toContain('data-testid="news-brief-close-btn"');
    expect(newsOpen).toContain('data-testid="news-brief-need-llm"');
    expect(newsOpen).toContain('width:min(740px, 92vw)');
    expect(newsOpen).toContain('max-height:min(86vh, 740px)');
    expect(newsOpen).toContain('backdrop-filter:none');

    // Note: PortfolioHealthBriefModal now gains SSR document guard via BriefModalShell.
    const pfOpen = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PortfolioHealthBriefModal, {
          isOpen: true,
          accountId: 'acc-1',
          baseCurrency: 'CNY',
          colorScheme: 'CN',
          hasCloudLlmReady: false,
          onClose: () => undefined,
          onOpenLlmSettings: () => undefined,
          onSelectMarketSymbol: () => undefined,
        }),
      ),
    );
    expect(pfOpen).toContain('data-testid="portfolio-brief-backdrop"');
    expect(pfOpen).toContain('data-testid="portfolio-brief-modal"');
    expect(pfOpen).toContain('data-testid="portfolio-brief-close-btn"');
    expect(pfOpen).toContain('data-testid="portfolio-brief-need-llm"');
    expect(pfOpen).toContain('width:min(780px, 92vw)');
    expect(pfOpen).toContain('max-height:min(86vh, 760px)');

    for (const rel of ['../../components/NewsBriefModal.tsx', '../../components/PortfolioHealthBriefModal.tsx']) {
      const src = await readText(rel);
      expect(src.match(/useModalBehavior\(/g)).toHaveLength(1);
      expect(src).toContain('containerRef: modalRef');
    }
  });

  it('BriefModalShell renders inline progress slot and closes only on direct backdrop mousedown', () => {
    const html = renderToStaticMarkup(
      React.createElement(BriefModalShell, {
        modalRef: { current: null },
        onClose: () => undefined,
        backdropTestId: 'test-backdrop',
        dialogTestId: 'test-dialog',
        closeTestId: 'test-close',
        closeAriaLabel: 'Close',
        ariaLabel: 'Brief',
        width: 'min(700px, 90vw)',
        maxHeight: 'min(80vh, 640px)',
        icon: React.createElement('span', null, 'I'),
        title: 'Title',
        subtitle: 'Sub',
        toolbar: React.createElement('div', null, 'Bar'),
        showProgress: true,
        progressLabel: 'Loading...',
        children: React.createElement('div', null, 'Body'),
      }),
    );
    expect(html).toContain('data-testid="test-backdrop"');
    expect(html).toContain('data-testid="test-dialog"');
    expect(html).toContain('data-testid="test-close"');
    expect(html).toContain('Loading...');

    const onClose = vi.fn();
    const element = BriefModalShell({
      modalRef: { current: null },
      onClose,
      dialogTestId: 'd',
      closeTestId: 'c',
      closeAriaLabel: 'Close',
      ariaLabel: 'Brief',
      width: '100px',
      maxHeight: '100px',
      icon: null,
      title: 'T',
      subtitle: 'S',
      toolbar: null,
      showProgress: false,
      progressLabel: '',
      children: null,
    }) as React.ReactElement<{ onMouseDown: (e: { target: object; currentTarget: object }) => void }>;
    const outer = {};
    const inner = {};
    element.props.onMouseDown({ target: inner, currentTarget: outer });
    expect(onClose).not.toHaveBeenCalled();
    element.props.onMouseDown({ target: outer, currentTarget: outer });
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe('v0.13.8 C13: prepareHiDpiCanvas & drawEquityDrawdownChart behavior', () => {
  it('caps DPR at 2, skips redundant resize, resets transform, and snaps theme tokens', () => {
    const env = createMockCanvasEnv(3.5, {
      '--surface-sunk': '#F7F5F0',
      '--accent': '#E86A24',
      '--accent-text': '#C24E10',
    });
    expect(prepareHiDpiCanvas(env.canvas, 0, 200)).toBeNull();
    expect(prepareHiDpiCanvas(env.canvas, 200, 0)).toBeNull();

    const first = prepareHiDpiCanvas(env.canvas, 300.9, 150.4);
    expect(first).not.toBeNull();
    expect(first!.dpr).toBe(2);
    expect(first!.w).toBe(300);
    expect(first!.h).toBe(150);
    expect(env.canvas.width).toBe(600);
    expect(env.canvas.height).toBe(300);
    expect(first!.colors.surfaceBg).toBe('#F7F5F0');
    expect(first!.colors.accent).toBe('#E86A24');
    expect(first!.colors.accentText).toBe('#C24E10');
    expect(env.calls.slice(0, 3)).toEqual([
      { method: 'save', args: [] },
      { method: 'setTransform', args: [1, 0, 0, 1, 0, 0] },
      { method: 'scale', args: [2, 2] },
    ]);

    // Theme switch + redraw at same dimensions resets transform without stacking scale
    env.setThemeTokens({ '--surface-sunk': '#050505', '--accent': '#C8F135' });
    const second = prepareHiDpiCanvas(env.canvas, 300, 150);
    expect(second!.colors.surfaceBg).toBe('#050505');
    expect(second!.colors.accentText).toBe('#C8F135');
    expect(env.calls.filter((c) => c.method === 'setTransform')).toHaveLength(2);
    expect(env.calls.filter((c) => c.method === 'scale')).toHaveLength(2);
  });

  it('handles empty, single-point, flat, missing benchmark gap, negative drawdown, and hover crosshair', () => {
    const env = createMockCanvasEnv(1.25);

    // Empty set: fills background and balances save/restore
    drawEquityDrawdownChart({
      canvas: env.canvas,
      width: 400,
      height: 240,
      points: [],
      getNav: (p: { nav: number; trade_date: string; drawdown_pct: number }) => p.nav,
      hoverIdx: null,
      minPoints: 1,
      padL: 54,
      ddRatio: 0.24,
      ddMinH: 32,
      navMinH: 56,
      flatPad: 0.03,
      showBaseline: true,
    });
    expect(env.calls.filter((c) => c.method === 'save')).toHaveLength(
      env.calls.filter((c) => c.method === 'restore').length,
    );
    expect(env.calls.filter((c) => c.method === 'fillRect')).toHaveLength(1);
    expect(env.calls.filter((c) => c.method === 'fillText')).toHaveLength(0);

    // Single point: Portfolio (minPoints=1) draws, Backtest (minPoints=2) stops after fillRect
    env.calls.length = 0;
    const single = [{ trade_date: '2026-01-02', nav: 1.0, benchmark_nav: 1.0, drawdown_pct: 0 }];
    drawEquityDrawdownChart({
      canvas: env.canvas,
      width: 400,
      height: 240,
      points: single,
      getNav: (p) => p.nav,
      hoverIdx: 0,
      minPoints: 2,
      padL: 52,
      ddRatio: 0.25,
      ddMinH: 36,
      navMinH: 64,
    });
    expect(env.calls.filter((c) => c.method === 'arc')).toHaveLength(0);

    drawEquityDrawdownChart({
      canvas: env.canvas,
      width: 400,
      height: 240,
      points: single,
      getNav: (p) => p.nav,
      hoverIdx: 0,
      minPoints: 1,
      padL: 54,
      ddRatio: 0.24,
      ddMinH: 32,
      navMinH: 56,
      flatPad: 0.03,
      showBaseline: true,
    });
    expect(env.calls.filter((c) => c.method === 'arc')).toHaveLength(1);
    // Flat range +/- 0.03 around 1.00 => top label 1.03, bottom label 0.97
    const texts = env.calls.filter((c) => c.method === 'fillText').map((c) => c.args[0]);
    expect(texts).toContain('1.03');
    expect(texts).toContain('0.97');
    expect(texts).toContain('-1.0%');

    // Missing middle benchmark + negative drawdown + hover
    env.calls.length = 0;
    const series = [
      { trade_date: '2026-01-02', nav: 1.0, benchmark_nav: 1.0, drawdown_pct: 0 },
      { trade_date: '2026-01-05', nav: 1.05, benchmark_nav: null, drawdown_pct: -2.5 },
      { trade_date: '2026-01-06', nav: 0.96, benchmark_nav: 1.02, drawdown_pct: -8.57 },
    ];
    drawEquityDrawdownChart({
      canvas: env.canvas,
      width: 400,
      height: 240,
      points: series,
      getNav: (p) => p.nav,
      hoverIdx: 2,
      minPoints: 2,
      padL: 52,
      ddRatio: 0.25,
      ddMinH: 36,
      navMinH: 64,
    });
    const seriesTexts = env.calls.filter((c) => c.method === 'fillText').map((c) => c.args[0]);
    expect(seriesTexts).toContain('-8.6%');
    expect(seriesTexts).toContain('2026-01-02');
    expect(seriesTexts).toContain('2026-01-06');
    expect(env.calls.filter((c) => c.method === 'arc')).toHaveLength(1);
    expect(env.calls.filter((c) => c.method === 'save')).toHaveLength(
      env.calls.filter((c) => c.method === 'restore').length,
    );
  });

  it('all four secondary canvases preserve >40 size guard and ResizeObserver cleanup', async () => {
    for (const rel of [
      '../../components/NewsEventStudyView.tsx',
      '../../components/EventStudyDrilldownDrawer.tsx',
      '../../components/BacktestLabModal.tsx',
    ]) {
      const src = await readText(rel);
      expect(src, `${rel} must guard <= 40`).toContain('<= 40');
      expect(src, `${rel} must disconnect ResizeObserver`).toContain('obs.disconnect()');
    }
    const navSrc = await readText('../../components/PortfolioNavCard.tsx');
    expect(navSrc, 'PortfolioNavCard must guard <= 40').toContain('<= 40');
    expect(navSrc, 'PortfolioNavCard must reuse useElementSize').toContain('useElementSize');
    const useDisplaySrc = await readText('../../hooks/useDisplay.ts');
    expect(useDisplaySrc).toContain('.disconnect()');
  });
});

describe('v0.13.8 C14: Theme boot and custom-theme.css load order invariants', () => {
  it('keeps theme-init.js before boot screen, external custom-theme.css post-inject, and commented override template', async () => {
    const indexHtml = await readText('../../../index.html');
    const themeScriptPos = indexHtml.indexOf('./theme-init.js');
    const bootDivPos = indexHtml.indexOf('id="boot"');
    expect(themeScriptPos).toBeGreaterThan(-1);
    expect(bootDivPos).toBeGreaterThan(themeScriptPos);

    const viteCfg = await readText('../../../vite.config.ts');
    expect(viteCfg).toContain("name: 'mie-external-custom-theme'");
    expect(viteCfg).toContain("order: 'post'");
    expect(viteCfg).toContain('<link rel="stylesheet" href="./custom-theme.css" />');

    const themeInit = await readText('../../../public/theme-init.js');
    expect(themeInit).toContain("localStorage.getItem('mie.theme')");
    expect(themeInit).toContain('document.documentElement.dataset.theme = theme');

    const customTheme = await readText('../../../../config/custom_theme.css');
    expect(customTheme).toContain(':root[data-theme="dark"]');
    expect(customTheme).toContain(':root[data-theme="light"]');
  });
});
