import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it, vi } from 'vitest';

async function loadSource(relPath: string): Promise<string> {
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
  return fsMod.readFileSync(pathMod.resolve(pathMod.dirname(urlMod.fileURLToPath(import.meta.url)), relPath), 'utf8');
}
import { ChartWorkspace } from '../../components/ChartWorkspace';
import {
  renderChartBaseCanvas,
  renderChartOverlayCanvas,
} from '../../components/chartCanvasRenderer';
import { overlaySeries, readChartThemeTokens } from '../../components/chartHelpers';
import { I18nProvider } from '../../i18n/I18nContext';
import {
  buildPreflightRequestKey,
  clearAllSelection,
  computeSelectionSummary,
  evaluateAcquisitionDispatch,
  selectRegionSymbols,
  type SelectionState,
} from '../../lib/selectionState';
import type { IndicatorRow } from '../../types';

function makeSyntheticBars(count: number, intraday = false): IndicatorRow[] {
  const out: IndicatorRow[] = [];
  let price = 100;
  for (let i = 0; i < count; i += 1) {
    const delta = ((i % 7) - 3) * 0.45;
    const open = price;
    const close = Math.max(1, Number((open + delta).toFixed(2)));
    const high = Number((Math.max(open, close) + 1.1).toFixed(2));
    const low = Number((Math.min(open, close) - 0.9).toFixed(2));
    const hh = 9 + Math.floor((30 + i) / 60);
    const mm = (30 + i) % 60;
    const ts = intraday
      ? `2026-12-30T${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}:00+08:00`
      : `2026-01-${String((i % 28) + 1).padStart(2, '0')}`;
    out.push({
      ts,
      open,
      high,
      low,
      close,
      volume: 10000 + i * 25,
      amount: close * (10000 + i * 25),
      ma_5: close,
      vwap: close,
    });
    price = close;
  }
  return out;
}

function createMockCanvas() {
  let clears = 0;
  let fills = 0;
  let strokes = 0;
  const ctx = {
    font: '',
    textBaseline: 'middle',
    textAlign: 'left',
    fillStyle: '',
    strokeStyle: '',
    lineWidth: 1,
    globalAlpha: 1,
    setTransform: vi.fn(),
    clearRect: vi.fn(() => {
      clears += 1;
    }),
    fillRect: vi.fn(() => {
      fills += 1;
    }),
    beginPath: vi.fn(),
    moveTo: vi.fn(),
    lineTo: vi.fn(),
    closePath: vi.fn(),
    arc: vi.fn(),
    roundRect: vi.fn(),
    fill: vi.fn(),
    stroke: vi.fn(() => {
      strokes += 1;
    }),
    setLineDash: vi.fn(),
    fillText: vi.fn(),
    measureText: vi.fn((text: string) => ({ width: text.length * 7 })),
    save: vi.fn(),
    restore: vi.fn(),
  } as unknown as CanvasRenderingContext2D;
  const canvas = {
    width: 0,
    height: 0,
    getContext: vi.fn(() => ctx),
  } as unknown as HTMLCanvasElement;
  return {
    canvas,
    getCounts: () => ({ clears, fills, strokes }),
  };
}

describe('v0.12.5 U15: Dual-layer chart rendering & coordinate consistency', () => {
  it('U15-1: keeps base draws constant while hovering overlay 50 times (500 & 2500 bars)', () => {
    const theme = readChartThemeTokens('CN');
    const series = overlaySeries('MA', theme);
    const t = (k: string) => k;

    for (const barCount of [500, 2500]) {
      const bars = makeSyntheticBars(barCount);
      const base = createMockCanvas();
      const overlay = createMockCanvas();
      const t0 = performance.now();
      const layout = renderChartBaseCanvas({
        canvas: base.canvas,
        width: 1200,
        height: 520,
        chartTheme: theme,
        visibleBars: bars,
        series,
        overlay: 'MA',
        sub: 'VOL',
        upColor: theme.up,
        downColor: theme.down,
        activePrediction: null,
        projSlots: 0,
        totalSlots: bars.length,
        isIntraday: false,
        showVwap: false,
        eventBarMap: new Map(),
        calendarBarMap: new Map(),
        fmtBarTs: (ts) => ts.slice(0, 10),
        locale: 'zh-CN',
        t,
      });
      const baseMs = performance.now() - t0;
      expect(layout).not.toBeNull();
      const afterBase = base.getCounts();
      expect(afterBase.clears).toBe(1);
      expect(baseMs).toBeLessThan(2000);

      const t1 = performance.now();
      for (let i = 0; i < 50; i += 1) {
        const idx = i % bars.length;
        renderChartOverlayCanvas({
          canvas: overlay.canvas,
          layout,
          chartTheme: theme,
          visibleBars: bars,
          upColor: theme.up,
          downColor: theme.down,
          hoverBar: bars[idx],
          hoverIndex: idx,
          cursor: { x: layout!.cx(idx), y: layout!.priceY(bars[idx].close) },
          fmtBarTs: (ts) => ts.slice(0, 10),
        });
      }
      const overlayMs = performance.now() - t1;
      expect(overlay.getCounts().clears).toBe(50);
      // Base canvas must NOT be redrawn on hover motion
      expect(base.getCounts().clears).toBe(1);
      expect(base.getCounts().fills).toBe(afterBase.fills);
      expect(overlayMs).toBeLessThan(2000);
    }
  });

  it('U15-2: preserves distinct 09:30 and 09:31 intraday anchors in shared layout', () => {
    const theme = readChartThemeTokens('CN');
    const bars = makeSyntheticBars(2, true);
    expect(bars[0].ts).toContain('09:30');
    expect(bars[1].ts).toContain('09:31');
    const base = createMockCanvas();
    const layout = renderChartBaseCanvas({
      canvas: base.canvas,
      width: 900,
      height: 460,
      chartTheme: theme,
      visibleBars: bars,
      series: [],
      overlay: 'NONE',
      sub: 'VOL',
      upColor: theme.up,
      downColor: theme.down,
      activePrediction: null,
      projSlots: 0,
      totalSlots: bars.length,
      isIntraday: true,
      showVwap: true,
      eventBarMap: new Map(),
      calendarBarMap: new Map(),
      fmtBarTs: (ts) => ts.slice(11, 16),
      locale: 'zh-CN',
      t: (k) => k,
    });
    expect(layout).not.toBeNull();
    expect(layout!.cx(1)).toBeGreaterThan(layout!.cx(0));
    expect(layout!.cx(1) - layout!.cx(0)).toBeCloseTo(layout!.barSpace, 5);
  });

  it('U15-3: ChartWorkspace SSR renders dual canvases, keyboard live region & copy-visible control', () => {
    const html = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          bars: makeSyntheticBars(10),
          timeframe: '1d',
          adjType: 'qfq',
          colorScheme: 'CN',
          theme: 'dark',
          symbol: '600519.SH',
          qualityStatus: 'PASS',
          isLoading: false,
          viewKey: '600519.SH:1d:qfq',
          visible: true,
          hasLocalMarketData: true,
          isWatchlisted: false,
          onToggleWatchlist: () => undefined,
          onTimeframeChange: () => undefined,
          onAdjTypeChange: () => undefined,
          onColorSchemeChange: () => undefined,
          onOpenProviders: () => undefined,
          onQuickDemoPull: () => undefined,
          onCustomPull: () => undefined,
        }),
      ),
    );
    expect(html).toContain('data-testid="chart-base-canvas"');
    expect(html).toContain('data-testid="chart-overlay-canvas"');
    expect(html).toContain('aria-hidden="true"');
    expect(html).toContain('data-testid="chart-kb-readout"');
    expect(html).toContain('data-testid="chart-copy-visible-btn"');
    expect(html).toContain('role="img"');
    expect(html).toContain('tabindex="0"');
  });

  it('U15-4: ChartWorkspace pauses redraw when hidden and MarketMainView passes visible', async () => {
    const chartSrc = await loadSource('../../components/ChartWorkspace.tsx');
    const marketSrc = await loadSource('../../components/MarketMainView.tsx');
    expect(chartSrc).toContain('if (!visible) return;');
    expect(chartSrc).toContain('React.lazy(() =>');
    expect(chartSrc).toContain('BacktestLabModal');
    expect(chartSrc).toContain('AlertRuleModal');
    expect(marketSrc).toContain('visible={visible}');
  });
});

describe('v0.12.5 U16: Acquisition scope breakdown, preflight revision & dispatch guards', () => {
  it('U16-1: computes matched, cross-region retained & deduplicated final counts', () => {
    const sel: SelectionState = {
      scope: 'symbols',
      poolName: undefined,
      allSecuritiesFlag: false,
      selectedSymbols: ['600519.SH', '000858.SZ', 'AAPL.US', 'aapl.us'],
    };
    const summary = computeSelectionSummary({
      selection: sel,
      visibleSymbols: ['600519.SH', '300750.SZ'],
    });
    expect(summary.matchedCount).toBe(2);
    expect(summary.selectedInMatchedCount).toBe(1);
    expect(summary.crossRegionRetainedCount).toBe(2); // 000858.SZ + AAPL.US
    expect(summary.finalTargetCount).toBe(3);

    const cleared = clearAllSelection();
    expect(cleared.selectedSymbols).toEqual([]);
    const withRegion = selectRegionSymbols(sel, ['300750.SZ', '600519.SH']);
    expect(withRegion.selectedSymbols).toEqual(['600519.SH', '000858.SZ', 'AAPL.US', '300750.SZ']);
  });

  it('U16-2: preflight key tracks order-independent symbols and ignores pool reconcile churn', () => {
    const k1 = buildPreflightRequestKey({
      scope: 'symbols',
      symbols: ['B.US', 'A.SH'],
      timeframe: '1d',
      dateMode: 'preset',
      presetRange: '3m',
      provider: 'auto',
      forceRefresh: false,
    });
    const k2 = buildPreflightRequestKey({
      scope: 'symbols',
      symbols: ['a.sh', 'b.us'],
      timeframe: '1d',
      dateMode: 'preset',
      presetRange: '3m',
      provider: 'auto',
      forceRefresh: false,
    });
    const k3 = buildPreflightRequestKey({
      scope: 'symbols',
      symbols: ['A.SH', 'B.US'],
      timeframe: '1d',
      dateMode: 'preset',
      presetRange: '1y',
      provider: 'auto',
      forceRefresh: false,
    });
    expect(k1).toBe(k2);
    expect(k1).not.toBe(k3);

    const pool1 = buildPreflightRequestKey({
      scope: 'pool',
      poolName: 'hs300',
      symbols: ['600519.SH'],
      timeframe: '1d',
      dateMode: 'smart_incremental',
    });
    const pool2 = buildPreflightRequestKey({
      scope: 'pool',
      poolName: 'hs300',
      symbols: ['600519.SH', '000858.SZ'],
      timeframe: '1d',
      dateMode: 'smart_incremental',
    });
    expect(pool1).toBe(pool2);
  });

  it('U16-3: separates target confirmation from ETA availability on dispatch', () => {
    expect(
      evaluateAcquisitionDispatch({
        scope: 'symbols',
        selectedCount: 0,
        preflightStatus: 'idle',
        preflightKeyMatches: false,
      }),
    ).toBe('blocked_empty');

    expect(
      evaluateAcquisitionDispatch({
        scope: 'symbols',
        selectedCount: 3,
        preflightStatus: 'unavailable',
        preflightKeyMatches: false,
      }),
    ).toBe('ready_no_eta');

    expect(
      evaluateAcquisitionDispatch({
        scope: 'all',
        selectedCount: 0,
        preflightStatus: 'unavailable',
        preflightKeyMatches: false,
      }),
    ).toBe('blocked_unconfirmed');

    expect(
      evaluateAcquisitionDispatch({
        scope: 'all',
        selectedCount: 0,
        preflightStatus: 'ready',
        preflightKeyMatches: true,
        preflightResolvedCount: 120,
      }),
    ).toBe('ready');
  });

  it('U16-4: DataUpdateDialog wires monotonic preflight guard, double-submit lock & explicit controls', async () => {
    const src = await loadSource('../../components/DataUpdateDialog.tsx');
    expect(src).toContain('preflightSeqRef');
    expect(src).toContain('submitInFlightRef');
    expect(src).toContain('data-testid="preflight-scope-breakdown"');
    expect(src).toContain('data-testid="clear-all-selection-btn"');
    expect(src).toContain('data-testid="select-current-region-btn"');
    expect(src).toContain('data-testid="preflight-retry-btn"');
    expect(src).toContain('data-testid="preflight-unavailable-note"');
    expect(src).toContain("t('update.submittedToast'");
  });
});

describe('v0.12.5 U17: Import preview table navigation & Logs windowed retention', () => {
  it('U17-1: TradeImportModal provides paged semantic table, next-error, jump-row & last-row without altering commit set', async () => {
    const src = await loadSource('../../components/TradeImportModal.tsx');
    expect(src).toContain('const IMPORT_PAGE_SIZE = 50;');
    expect(src).toContain('data-testid="trade-import-preview-table"');
    expect(src).toContain('data-testid="trade-import-next-error-btn"');
    expect(src).toContain('data-testid="trade-import-jump-last-btn"');
    expect(src).toContain('data-testid="trade-import-jump-row-input"');
    expect(src).toContain('data-testid="trade-import-unparsed-count"');
    expect(src).toContain('data-testid="trade-import-copy-error-btn"');
    expect(src).toContain('rows: locked.rows.map((r) => ({ ...r }))');
  });

  it('U17-2: LogsPage shows retention summary, paused new-entry counter & windowed loading', async () => {
    const src = await loadSource('../../components/LogsPage.tsx');
    expect(src).toContain('const LOG_RENDER_WINDOW = 250;');
    expect(src).toContain('pendingWhilePaused');
    expect(src).toContain('data-testid="logs-meta-bar"');
    expect(src).toContain('data-testid="logs-resume-new-btn"');
    expect(src).toContain('data-testid="logs-load-earlier-btn"');
  });
});
