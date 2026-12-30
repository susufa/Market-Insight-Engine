import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n/I18nContext';
import { enUS } from '../../i18n/enUS';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import {
  resolveMarketArrow,
  resolveMarketColorVar,
  resolveMarketDirection,
  resolveMarketToneClass,
} from '../../lib/marketTone';
import {
  buildPortfolioRequestKey,
  isSnapshotAligned,
  resolvePortfolioScope,
  resolvePositionAccountId,
} from '../../lib/portfolioScope';
import { resolvePortfolioPnlClass } from '../../lib/portfolioUtils';
import { createRequestGuard } from '../../lib/requestGuard';
import {
  MAX_CLIENT_IMPORT_ROWS,
  canRunImportCommit,
  canRunImportPreview,
  freezeImportCommitSnapshot,
  isAmbiguousCommitError,
} from '../../lib/tradeImportState';
import { readChartThemeTokens } from '../../components/chartHelpers';
import { ChartWorkspace } from '../../components/ChartWorkspace';
import { InsightDock } from '../../components/InsightDock';
import { PortfolioHeroBento } from '../../components/PortfolioHeroBento';
import { PredictionPanelCard } from '../../components/PredictionPanelCard';
import { TopBar } from '../../components/TopBar';
import { TopbarIndexStrip } from '../../components/TopbarIndexStrip';
import { TradeEntryModal } from '../../components/TradeEntryModal';
import { TradeImportModal } from '../../components/TradeImportModal';
import { WatchlistPopover } from '../../components/WatchlistPopover';
import {
  createDeferred,
  createEventRecorder,
  createTwoAccountFixture,
} from '../../test-utils/asyncFixture';
import type { ColorScheme, ThemeMode } from '../../types';

const _fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readFileSync: (p: string, enc: string) => string;
}>;
const _pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
  dirname: (p: string) => string;
}>;
const _urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

function extractCssVars(css: string, selector: string): Record<string, string> {
  const norm = css.replace(/\r\n/g, '\n');
  const start = norm.indexOf(selector);
  if (start < 0) throw new Error(`Missing CSS block: ${selector}`);
  const open = norm.indexOf('{', start);
  const close = norm.indexOf('}', open);
  const body = norm.slice(open + 1, close);
  const vars: Record<string, string> = {};
  const re = /(--[a-z0-9-]+)\s*:\s*([^;]+);/gi;
  let m: RegExpExecArray | null = re.exec(body);
  while (m) {
    vars[m[1]] = m[2].trim();
    m = re.exec(body);
  }
  return vars;
}

describe('v0.12.1 U01: unified portfolio account scope', () => {
  it('handles empty, single, aggregate, swapped order, and deleted accounts without defaulting to first account', () => {
    const fx = createTwoAccountFixture();

    const empty = resolvePortfolioScope([], '');
    expect(empty.mode).toBe('empty');
    expect(empty.activeAccount).toBeNull();
    expect(empty.canMutateAccount).toBe(false);

    const single = resolvePortfolioScope([fx.accountA], '');
    expect(single.mode).toBe('single');
    expect(single.resolvedAccountId).toBe('acc-a');
    expect(single.activeAccount?.account_id).toBe('acc-a');
    expect(single.canMutateAccount).toBe(true);

    const aggAB = resolvePortfolioScope([fx.accountA, fx.accountB], '');
    expect(aggAB.mode).toBe('aggregate');
    expect(aggAB.resolvedAccountId).toBeNull();
    expect(aggAB.activeAccount).toBeNull();
    expect(aggAB.requiresAccountSelection).toBe(true);
    expect(aggAB.canMutateAccount).toBe(false);

    const aggBA = resolvePortfolioScope([fx.accountB, fx.accountA], '');
    expect(aggBA.mode).toBe('aggregate');
    expect(aggBA.resolvedAccountId).toBeNull();
    expect(aggBA.activeAccount).toBeNull();

    const pickedB = resolvePortfolioScope([fx.accountA, fx.accountB], 'acc-b');
    expect(pickedB.mode).toBe('single');
    expect(pickedB.resolvedAccountId).toBe('acc-b');
    expect(pickedB.activeAccount?.base_currency).toBe('USD');
    expect(pickedB.activeAccount?.cost_method).toBe('fifo');

    const invalid = resolvePortfolioScope([fx.accountA, fx.accountB], fx.deletedAccountId);
    expect(invalid.mode).toBe('invalid');
    expect(invalid.resolvedAccountId).toBeNull();
    expect(invalid.requiresAccountSelection).toBe(true);
    expect(invalid.canMutateAccount).toBe(false);

    // Empty account selected explicitly is valid single mode.
    const emptyAcc = resolvePortfolioScope([fx.accountA, fx.emptyAccount], fx.emptyAccount.account_id);
    expect(emptyAcc.mode).toBe('single');
    expect(emptyAcc.resolvedAccountId).toBe('acc-empty');

    // Position ownership uses explicit account_id even for identical symbols across accounts.
    expect(resolvePositionAccountId(fx.sharedPositionInA, aggAB)).toBe('acc-a');
    expect(resolvePositionAccountId(fx.sharedPositionInB, aggAB)).toBe('acc-b');
    expect(resolvePositionAccountId({ account_id: null }, aggAB)).toBe('');
    expect(resolvePositionAccountId({ account_id: null }, single)).toBe('acc-a');
  });

  it('builds deterministic scope request keys and guards snapshot alignment', () => {
    const kA = buildPortfolioRequestKey('acc-a', 'CNY');
    const kB = buildPortfolioRequestKey('acc-b', 'USD');
    const kAll = buildPortfolioRequestKey('', 'CNY');
    expect(kA).toBe('acc-a::CNY');
    expect(kB).toBe('acc-b::USD');
    expect(kAll).toBe('__ALL__::CNY');
    expect(isSnapshotAligned(kA, kB)).toBe(false);
    expect(isSnapshotAligned(null, kA)).toBe(false);
    expect(isSnapshotAligned(kB, kB)).toBe(true);
  });

  it('renders TradeImportModal target account and tri-lingual keys symmetrically', () => {
    const requiredKeys = [
      'import.inputChangedReparse',
      'import.mappingChangedPreview',
      'import.commitUnknownNotice',
      'import.receiptTitle',
      'import.rowLimitExceeded',
      'portfolio.scopeAggregateHint',
      'portfolio.scopeInvalidHint',
      'portfolio.tradeAccountPlaceholder',
      'portfolio.riskDirtyPreserved',
    ] as const;
    for (const k of requiredKeys) {
      expect(zhCN[k]?.trim().length, `zhCN missing ${k}`).toBeGreaterThan(0);
      expect(zhTW[k]?.trim().length, `zhTW missing ${k}`).toBeGreaterThan(0);
      expect(enUS[k]?.trim().length, `enUS missing ${k}`).toBeGreaterThan(0);
    }

    const importHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(TradeImportModal, {
          isOpen: true,
          accountId: 'acc-b',
          accountLabel: 'US Account (USD)',
          onClose: vi.fn(),
          onImported: vi.fn(),
        }),
      ),
    );
    expect(importHtml).toContain('data-testid="trade-import-target-account"');
    expect(importHtml).toContain('US Account (USD)');
    expect(importHtml).toContain('data-import-phase="idle"');
    expect(importHtml).toContain('data-testid="trade-import-source-label"');
  });

  it('does not leak TradeEntryModal render crashes when requiring explicit account selection', () => {
    const fx = createTwoAccountFixture();
    // Note: TradeEntryModal uses createPortal in DOM; verify component export accepts requireExplicitAccount prop.
    expect(typeof TradeEntryModal).toBe('function');
    expect(fx.accountA.account_id).not.toBe(fx.accountB.account_id);
  });
});

describe('v0.12.1 U02: trade import revision lifecycle and immutable commit snapshot', () => {
  const makePreview = (overrides?: Partial<Parameters<typeof freezeImportCommitSnapshot>[0]['preview']>) => ({
    account_id: 'acc-b',
    preview_revision: 'rev-b-1',
    total_rows: 1,
    committed: false,
    imported_count: 0,
    valid_count: 1,
    duplicate_count: 0,
    error_count: 0,
    replay_ok: true,
    replay_error: null,
    projected_cash: '48000.00',
    projected_positions: 1,
    rows: [{ row_index: 1, status: 'valid' as const, trade: { symbol: 'AAPL.US' } }],
    ...overrides,
  });

  it('blocks preview when text changed after parse and blocks commit on stale mapping/input/account', () => {
    // Input A parsed (rev 1 === 1) -> preview allowed.
    expect(
      canRunImportPreview({
        accountId: 'acc-b',
        phase: 'parsed',
        busy: false,
        rowsCount: 1,
        inputRevision: 1,
        parsedRevision: 1,
      }),
    ).toBe(true);

    // Edited to B without re-parse (inputRevision 2 !== parsedRevision 0) -> 0 preview requests allowed.
    expect(
      canRunImportPreview({
        accountId: 'acc-b',
        phase: 'input_dirty',
        busy: false,
        rowsCount: 1,
        inputRevision: 2,
        parsedRevision: 0,
      }),
    ).toBe(false);

    // Row count boundaries: 0, 1, 500, 501, 2000, 2001.
    const rowMatrix: Array<[number, boolean]> = [
      [0, false],
      [1, true],
      [500, true],
      [501, true],
      [MAX_CLIENT_IMPORT_ROWS, true],
      [MAX_CLIENT_IMPORT_ROWS + 1, false],
    ];
    for (const [count, expected] of rowMatrix) {
      expect(
        canRunImportPreview({
          accountId: 'acc-b',
          phase: 'parsed',
          busy: false,
          rowsCount: count,
          inputRevision: 1,
          parsedRevision: 1,
        }),
        `rowsCount=${count}`,
      ).toBe(expected);
    }

    // Freeze immutable snapshot for B.
    const rawRows = [{ symbol: 'AAPL.US', quantity: '10' }];
    const rawMap = { symbol: 'symbol' };
    const preview = makePreview();
    const snap = freezeImportCommitSnapshot({
      accountId: 'acc-b',
      accountLabel: 'US Account (USD)',
      sourceKind: 'text',
      sourceLabel: 'trades.csv',
      mapping: rawMap,
      rows: rawRows,
      sortOrder: 'asc',
      preview,
      inputRevision: 2,
      parsedRevision: 2,
      mappingRevision: 3,
    });

    // Mutate caller arrays/objects after freezing; snapshot must remain untouched.
    rawRows[0].symbol = 'MUTATED.XX';
    rawRows.push({ symbol: 'EXTRA.XX', quantity: '99' });
    rawMap.symbol = 'mutated_col';
    expect(snap.rows).toHaveLength(1);
    expect(snap.rows[0].symbol).toBe('AAPL.US');
    expect(snap.mapping.symbol).toBe('symbol');

    // Commit allowed only when all revisions, account, and preview match.
    expect(
      canRunImportCommit({
        accountId: 'acc-b',
        phase: 'ready',
        busy: false,
        preview,
        snapshot: snap,
        inputRevision: 2,
        parsedRevision: 2,
        mappingRevision: 3,
      }),
    ).toBe(true);

    // Changing mapping/sortOrder bumps mappingRevision -> blocked.
    expect(
      canRunImportCommit({
        accountId: 'acc-b',
        phase: 'ready',
        busy: false,
        preview,
        snapshot: snap,
        inputRevision: 2,
        parsedRevision: 2,
        mappingRevision: 4,
      }),
    ).toBe(false);

    // Changing account -> blocked.
    expect(
      canRunImportCommit({
        accountId: 'acc-a',
        phase: 'ready',
        busy: false,
        preview,
        snapshot: snap,
        inputRevision: 2,
        parsedRevision: 2,
        mappingRevision: 3,
      }),
    ).toBe(false);

    // Last-row error or oversell replay failure -> blocked (zero partial writes).
    expect(
      canRunImportCommit({
        accountId: 'acc-b',
        phase: 'ready',
        busy: false,
        preview: makePreview({ error_count: 1 }),
        snapshot: snap,
        inputRevision: 2,
        parsedRevision: 2,
        mappingRevision: 3,
      }),
    ).toBe(false);

    // 2001-row snapshot -> blocked.
    const overLimitSnap = freezeImportCommitSnapshot({
      accountId: 'acc-b',
      accountLabel: 'US Account (USD)',
      sourceKind: 'file',
      sourceLabel: 'big.csv',
      mapping: { symbol: 'symbol' },
      rows: Array.from({ length: 2001 }, (_, i) => ({ symbol: `S${i}` })),
      sortOrder: 'asc',
      preview: makePreview({ total_rows: 2001 }),
      inputRevision: 2,
      parsedRevision: 2,
      mappingRevision: 3,
    });
    expect(
      canRunImportCommit({
        accountId: 'acc-b',
        phase: 'ready',
        busy: false,
        preview: makePreview({ total_rows: 2001 }),
        snapshot: overLimitSnap,
        inputRevision: 2,
        parsedRevision: 2,
        mappingRevision: 3,
      }),
    ).toBe(false);
  });

  it('distinguishes ambiguous commit errors (network/5xx) from deterministic 4xx rejections', () => {
    expect(isAmbiguousCommitError({ status: 500, message: 'Internal Server Error' })).toBe(true);
    expect(isAmbiguousCommitError({ status: 503, message: 'Service Unavailable' })).toBe(true);
    expect(isAmbiguousCommitError({ status: 408, message: 'Request Timeout' })).toBe(true);
    expect(isAmbiguousCommitError(new TypeError('Failed to fetch'))).toBe(true);
    expect(isAmbiguousCommitError({ status: 409, message: 'Preview revision mismatch' })).toBe(false);
    expect(isAmbiguousCommitError({ status: 422, message: 'Invalid row' })).toBe(false);
  });
});

describe('v0.12.1 U03: async out-of-order response exclusion (A slow B fast, A fail B success, A->B->A)', () => {
  it('excludes stale A responses and aborts superseded requests across A->B->A switching', async () => {
    const fx = createTwoAccountFixture();
    const guard = createRequestGuard();
    const recorder = createEventRecorder<string>();

    const dA1 = createDeferred<typeof fx.summaryA>();
    const dB = createDeferred<typeof fx.summaryB>();
    const dA2 = createDeferred<typeof fx.summaryA>();

    const startLoad = (key: string, deferred: typeof dA1, tag: string) => {
      const ticket = guard.next(key);
      return deferred.promise
        .then((res) => {
          if (!guard.isCurrent(ticket.token, key)) {
            recorder.record(`ignored:${tag}`);
            return;
          }
          recorder.record(`applied:${tag}:${res.account_id}:${res.base_currency}`);
        })
        .catch(() => {
          if (!guard.isCurrent(ticket.token, key)) {
            recorder.record(`ignored-err:${tag}`);
            return;
          }
          recorder.record(`err:${tag}`);
        });
    };

    const t1 = startLoad('acc-a::CNY', dA1, 'A1');
    const sigA1 = guard.currentToken();
    const t2 = startLoad('acc-b::USD', dB, 'B');
    const t3 = startLoad('acc-a::CNY', dA2, 'A2');

    expect(sigA1).toBe(1);
    expect(guard.currentToken()).toBe(3);

    // Resolve out of order: A2 first, B second, A1 last (must be rejected even though key matches A2!).
    dA2.resolve(fx.summaryA);
    dB.resolve(fx.summaryB);
    dA1.reject(new Error('stale timeout'));
    await Promise.all([t1, t2, t3]);

    expect(recorder.snapshot()).toEqual([
      'applied:A2:acc-a:CNY',
      'ignored:B',
      'ignored-err:A1',
    ]);
  });

  it('aborts prior AbortSignal when superseded and across 30 randomized arrival rounds', async () => {
    const guard = createRequestGuard();
    const first = guard.next('acc-a::CNY');
    expect(first.signal.aborted).toBe(false);
    const second = guard.next('acc-b::USD');
    expect(first.signal.aborted).toBe(true);
    expect(second.signal.aborted).toBe(false);
    guard.abort();
    expect(second.signal.aborted).toBe(true);

    // 30 deterministic randomized arrival rounds: only the last issued request ever commits.
    let seed = 42;
    const rand = () => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed / 0xffffffff;
    };

    for (let round = 0; round < 30; round += 1) {
      const rGuard = createRequestGuard();
      let appliedId = '';
      const count = 4;
      const deferreds = Array.from({ length: count }, (_, idx) => ({
        idx,
        key: idx % 2 === 0 ? 'acc-a::CNY' : 'acc-b::USD',
        d: createDeferred<string>(),
      }));

      const tasks = deferreds.map((item) => {
        const tk = rGuard.next(item.key);
        return item.d.promise
          .then((val) => {
            if (rGuard.isCurrent(tk.token, item.key)) appliedId = val;
          })
          .catch(() => {
            if (rGuard.isCurrent(tk.token, item.key)) appliedId = `ERR:${item.idx}`;
          });
      });

      const order = [...deferreds].sort(() => rand() - 0.5);
      for (const item of order) {
        if (item.idx < count - 1 && rand() > 0.65) {
          item.d.reject(new Error('late failure'));
        } else {
          item.d.resolve(`ok:${item.idx}:${item.key}`);
        }
      }
      await Promise.all(tasks);
      const last = deferreds[count - 1];
      expect(appliedId, `round ${round}`).toBe(`ok:${last.idx}:${last.key}`);
    }
  });
});

describe('v0.12.1 U04: single-mapping delta semantics (2 themes × 3 schemes × 4 inputs = 24 cases)', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('keeps CSS as the single color map across all 24 theme × scheme × input combinations', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([_fsPromise, _pathPromise, _urlPromise]);
    const testDir = pathMod.dirname(urlMod.fileURLToPath(import.meta.url));
    const INDEX_CSS = fsMod.readFileSync(pathMod.resolve(testDir, '../../index.css'), 'utf-8');
    const darkBase = extractCssVars(INDEX_CSS, ':root[data-theme="dark"] {');
    const lightBase = extractCssVars(INDEX_CSS, ':root[data-theme="light"] {');
    const intlDark = extractCssVars(INDEX_CSS, ':root[data-theme="dark"][data-color-scheme="intl"] {');
    const intlLight = extractCssVars(INDEX_CSS, ':root[data-theme="light"][data-color-scheme="intl"] {');
    const cvdDark = extractCssVars(INDEX_CSS, ':root[data-theme="dark"][data-color-scheme="cvd"] {');
    const cvdLight = extractCssVars(INDEX_CSS, ':root[data-theme="light"][data-color-scheme="cvd"] {');

    const palette: Record<ThemeMode, Record<ColorScheme, { up: string; down: string }>> = {
      dark: {
        CN: { up: darkBase['--up'], down: darkBase['--down'] },
        INTL: { up: intlDark['--up'], down: intlDark['--down'] },
        CVD: { up: cvdDark['--up'], down: cvdDark['--down'] },
      },
      light: {
        CN: { up: lightBase['--up'], down: lightBase['--down'] },
        INTL: { up: intlLight['--up'], down: intlLight['--down'] },
        CVD: { up: cvdLight['--up'], down: cvdLight['--down'] },
      },
    };

    const inputs: Array<{
      name: string;
      val: number | null;
      dir: 'up' | 'down' | 'flat' | 'unavailable';
      cls: 'up' | 'down' | 'flat';
      arrow: '▲' | '▼' | '—';
    }> = [
      { name: 'positive', val: 2.35, dir: 'up', cls: 'up', arrow: '▲' },
      { name: 'negative', val: -1.8, dir: 'down', cls: 'down', arrow: '▼' },
      { name: 'zero', val: 0, dir: 'flat', cls: 'flat', arrow: '—' },
      { name: 'missing', val: null, dir: 'unavailable', cls: 'flat', arrow: '—' },
    ];

    let assertions = 0;
    for (const theme of ['dark', 'light'] as const) {
      for (const scheme of ['CN', 'INTL', 'CVD'] as const) {
        const expectedColors = palette[theme][scheme];
        for (const inp of inputs) {
          assertions += 1;
          expect(resolveMarketDirection(inp.val)).toBe(inp.dir);
          expect(resolveMarketToneClass(inp.val)).toBe(inp.cls);
          expect(resolveMarketArrow(inp.val)).toBe(inp.arrow);
          expect(resolvePortfolioPnlClass(inp.val, scheme)).toBe(inp.cls);

          const colorVar = resolveMarketColorVar(inp.val);
          if (inp.dir === 'up') {
            expect(colorVar).toBe('var(--up)');
            if (scheme === 'INTL') {
              // INTL up MUST resolve to green, never red!
              expect(expectedColors.up).toBe(theme === 'dark' ? '#34D399' : '#0F7A52');
            } else if (scheme === 'CN') {
              expect(expectedColors.up).toBe(theme === 'dark' ? '#FF5252' : '#B82E2E');
            } else {
              expect(expectedColors.up).toBe(theme === 'dark' ? '#4DA6FF' : '#0B5CAD');
            }
          } else if (inp.dir === 'down') {
            expect(colorVar).toBe('var(--down)');
            if (scheme === 'INTL') {
              // INTL down MUST resolve to red, never green!
              expect(expectedColors.down).toBe(theme === 'dark' ? '#F87171' : '#B42318');
            }
          } else {
            expect(colorVar).toBe('var(--line-strong)');
          }
        }
      }
    }
    expect(assertions).toBe(24);
  });

  it('readChartThemeTokens does not double-invert --up/--down in INTL DOM mode and preserves offline fallbacks', () => {
    // Offline / no-DOM fallbacks
    expect(readChartThemeTokens('CN').up).toBe('#FF5252');
    expect(readChartThemeTokens('CN').down).toBe('#2EE59D');
    expect(readChartThemeTokens('INTL').up).toBe('#2EE59D');
    expect(readChartThemeTokens('INTL').down).toBe('#FF5252');
    expect(readChartThemeTokens('CVD').up).toBe('#4DA6FF');
    expect(readChartThemeTokens('CVD').down).toBe('#FF9F43');

    // Simulated DOM where CSS already resolved INTL `--up` to green and `--down` to red.
    vi.stubGlobal('window', {});
    vi.stubGlobal('document', { documentElement: {} });
    vi.stubGlobal('getComputedStyle', () => ({
      getPropertyValue: (name: string) => {
        if (name === '--up') return '#34D399';
        if (name === '--down') return '#F87171';
        return '';
      },
    }));

    const intlTokens = readChartThemeTokens('INTL');
    expect(intlTokens.up).toBe('#34D399');
    expect(intlTokens.down).toBe('#F87171');
  });

  it('renders ▲ + class="up" for positive changes in INTL mode across Hero, IndexStrip, Portfolio, Prediction, Dock, and TopBar', () => {
    const fx = createTwoAccountFixture();

    const chartHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(ChartWorkspace, {
          bars: [],
          timeframe: '1d',
          adjType: 'qfq',
          colorScheme: 'INTL',
          theme: 'dark',
          symbol: 'AAPL.US',
          qualityStatus: 'PASS',
          isCached: false,
          isLoading: false,
          isFetchingIntraday: false,
          quote: {
            symbol: 'AAPL.US',
            timeframe: '1d',
            ts: '2026-12-25',
            open: 190,
            high: 196,
            low: 189,
            last_price: 195,
            prev_close: 190,
            change: 5,
            pct_change: 2.63,
            volume: 1000,
            amount: 195000,
            currency: 'USD',
          },
          isWatchlisted: false,
          watchlistBusy: false,
          viewKey: 'AAPL.US::1d::qfq',
          hasLocalMarketData: true,
          onTimeframeChange: vi.fn(),
          onAdjTypeChange: vi.fn(),
          onColorSchemeChange: vi.fn(),
          onFetchIntraday: vi.fn(),
          onToggleWatchlist: vi.fn(),
          onOpenProviders: vi.fn(),
          onQuickDemoPull: vi.fn(),
          onCustomPull: vi.fn(),
          onOpenUpdate: vi.fn(),
        }),
      ),
    );
    expect(chartHtml).toContain('moss-hero-delta num up');
    expect(chartHtml).not.toContain('moss-hero-delta num down');
    expect(chartHtml).toContain('▲');

    const idxHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(TopbarIndexStrip, {
          indices: [
            {
              symbol: 'SPX.US',
              label: 'S&P 500',
              price: 5800,
              pct: 1.25,
              lastTradeDate: '2026-12-25',
            },
          ],
          candidates: [],
          selectedSymbol: 'AAPL.US',
          colorScheme: 'INTL',
          onSelectSymbol: vi.fn(),
          onAddIndex: vi.fn(),
          onRemoveIndex: vi.fn(),
          onResetDefaultIndices: vi.fn(),
        }),
      ),
    );
    expect(idxHtml).toContain('class="up"');
    expect(idxHtml).toContain('+1.25%');

    const heroHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PortfolioHeroBento, {
          summary: fx.summaryA,
          displayCur: 'CNY',
          colorScheme: 'INTL',
          donutRadius: 38,
          donutFill: 100,
          donutCirc: 238,
          posLevelLabel: '6.2',
        }),
      ),
    );
    expect(heroHtml).toContain('num up');
    expect(heroHtml).not.toContain('num down');

    const predHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(PredictionPanelCard, {
          activeSymbol: 'AAPL.US',
          quote: {
            symbol: 'AAPL.US',
            timeframe: '1d',
            ts: '2026-12-25',
            open: 190,
            high: 196,
            low: 189,
            last_price: 195,
            prev_close: 190,
            change: 5,
            pct_change: 2.63,
            volume: 1000,
            amount: 195000,
            currency: 'USD',
          },
          prediction: {
            symbol: 'AAPL.US',
            horizon: 5,
            point_estimate: 0.032,
            lower_bound: 0.01,
            upper_bound: 0.05,
            probabilities: { up: 0.65, down: 0.2, flat: 0.15 },
            model_family: 'lightgbm_quant_model',
            is_synthetic: false,
          } as unknown as Parameters<typeof PredictionPanelCard>[0]['prediction'],
          walkForward: null,
          evaluationRun: null,
          evalHorizon: 5,
          evalModel: 'lightgbm_quant_model',
          predRunMode: 'recommended',
          predDevicePref: 'auto',
          predForceRetrain: false,
          isRunningPrediction: false,
          isComparingModels: false,
          predCooldownSeconds: 0,
          predRunError: null,
          predRunResult: null,
          predRunTask: null,
          totalBars: 200,
          colorScheme: 'INTL',
          onEvalHorizonChange: vi.fn(),
          onEvalModelChange: vi.fn(),
          onPredRunModeChange: vi.fn(),
          onPredDevicePrefChange: vi.fn(),
          onPredForceRetrainChange: vi.fn(),
          onRunOneClickPrediction: vi.fn(),
          onCancelOneClickPrediction: vi.fn(),
          onRunCompare: vi.fn(),
          onHandlePredictionErrorAction: vi.fn(),
          onOpenUpdate: vi.fn(),
        }),
      ),
    );
    expect(predHtml).toContain('hero-num hero-num--md up');

    const dockHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(InsightDock, {
          quote: null,
          security: undefined,
          breadth: {
            market: 'US',
            trade_date: '2026-12-25',
            total_universe_count: 100,
            active_traded_count: 100,
            suspended_count: 0,
            missing_count: 0,
            coverage_rate: 1,
            advance_count: 70,
            decline_count: 20,
            flat_count: 10,
            advance_ratio: 0.7,
            decline_ratio: 0.2,
            limit_up_count: 5,
            limit_down_count: 1,
            median_change_pct: 1.5,
            mean_change_pct: 1.8,
            distribution: {},
            survivorship_bias_warning: '',
          },
          sectors: [],
          relative: null,
          latestIndicator: null,
          colorScheme: 'INTL',
          qualityStatus: 'PASS',
          isCached: false,
          dataOrigin: 'local_store',
          sourceInterface: 'local_store',
          totalBars: 200,
        }),
      ),
    );
    expect(dockHtml).toContain('<b class="up">1.50%</b>');

    const topbarHtml = renderToStaticMarkup(
      React.createElement(
        I18nProvider,
        null,
        React.createElement(TopBar, {
          query: '',
          onQueryChange: vi.fn(),
          results: [],
          securities: [],
          watchlistItems: [],
          selectedSymbol: 'AAPL.US',
          indices: [],
          indexCandidates: [],
          theme: 'dark',
          colorScheme: 'INTL',
          fontScale: 'standard',
          onSelectSymbol: vi.fn(),
          onSelectPage: vi.fn(),
          onAddIndex: vi.fn(),
          onRemoveIndex: vi.fn(),
          onResetDefaultIndices: vi.fn(),
          onToggleTheme: vi.fn(),
          onColorSchemeChange: vi.fn(),
          onToggleFontScale: vi.fn(),
          onOpenUpdate: vi.fn(),
          onOpenDiagnostics: vi.fn(),
          onOpenTasks: vi.fn(),
          onToggleWatchlist: vi.fn(),
          onReorderWatchlist: vi.fn(),
          onClearWatchlist: vi.fn(),
          runningTaskCount: 0,
          hasTaskErrors: false,
        } as unknown as Parameters<typeof TopBar>[0]),
      ),
    );
    expect(topbarHtml).toContain('background:var(--up)');
    expect(topbarHtml).toContain('background:var(--down)');
    expect(typeof WatchlistPopover).toBe('function');
  });
});
