// Consolidated domain test suite: core_utils.test.ts
// Sources: api.test.ts, contrast.test.ts, errorMessages.test.ts, exportUtils.test.ts, i18n.test.ts

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchWatchlist } from '../../api';
import { ApiClientError, buildApiClientError, parseApiError } from '../errorMessages';
import type { EvaluationRunRecord, IndicatorRow } from '../../types';
import { exportBarsIndicatorsToCsv, exportEvaluationToJson, exportEvaluationToMarkdown } from '../exportUtils';
import { DICTIONARIES, LANG_STORAGE_KEY, formatMessage, getStoredLocale, isSupportedLocale, loadLocaleDictionary, translate } from '../../i18n/I18nContext';
import { SUPPORTED_LOCALES } from '../../i18n/types';

// --- Merged from api.test.ts ---
describe('api client open access & error handling', () => {
  beforeEach(() => {
    vi.stubGlobal('window', {
      dispatchEvent: vi.fn(() => true),
      clearTimeout: vi.fn(),
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('calls local API endpoints cleanly without Bearer auth headers', async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) => {
      const headers = new Headers(init?.headers);
      expect(headers.get('Authorization')).toBeNull();
      return new Response(
        JSON.stringify({ total: 0, items: [] }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', fetchMock);

    const wl = await fetchWatchlist();
    expect(wl.total).toBe(0);
    expect(fetchMock).toHaveBeenCalledTimes(1);
  });

  it('throws structured ApiClientError on 4xx/5xx responses', async () => {
    const serverErrMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          code: 'NO_LOCAL_DATA',
          detail: 'Missing local parquet',
          meta: { symbol: '600519.SH' },
          request_id: 'req-404-abc',
        }),
        { status: 404, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', serverErrMock);

    try {
      await fetchWatchlist();
      expect.unreachable('Expected ApiClientError');
    } catch (err) {
      expect(err).toBeInstanceOf(ApiClientError);
      const apiErr = err as ApiClientError;
      expect(apiErr.status).toBe(404);
      expect(apiErr.code).toBe('NO_LOCAL_DATA');
      expect(apiErr.meta).toEqual({ symbol: '600519.SH' });
      expect(apiErr.requestId).toBe('req-404-abc');
    }
  });
});

// --- Merged from contrast.test.ts ---
const fsPromise = import(/* @vite-ignore */ 'node:' + 'fs') as Promise<{
  readFileSync: (p: string, enc: string) => string;
}>;
const pathPromise = import(/* @vite-ignore */ 'node:' + 'path') as Promise<{
  resolve: (...args: string[]) => string;
}>;
const urlPromise = import(/* @vite-ignore */ 'node:' + 'url') as Promise<{
  fileURLToPath: (u: string) => string;
}>;

type Rgb = [number, number, number];

function parseHexColor(hex: string): Rgb {
  const clean = hex.trim().replace(/^#/, '');
  if (clean.length === 3) {
    return [
      parseInt(clean[0] + clean[0], 16),
      parseInt(clean[1] + clean[1], 16),
      parseInt(clean[2] + clean[2], 16),
    ];
  }
  if (clean.length === 6) {
    return [
      parseInt(clean.slice(0, 2), 16),
      parseInt(clean.slice(2, 4), 16),
      parseInt(clean.slice(4, 6), 16),
    ];
  }
  throw new Error(`Unsupported hex color: ${hex}`);
}

function mixRgb(fg: Rgb, bg: Rgb, ratio: number): Rgb {
  return [
    Math.round(fg[0] * ratio + bg[0] * (1 - ratio)),
    Math.round(fg[1] * ratio + bg[1] * (1 - ratio)),
    Math.round(fg[2] * ratio + bg[2] * (1 - ratio)),
  ];
}

function relativeLuminance([r, g, b]: Rgb): number {
  const toLin = (v: number) => {
    const s = v / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * toLin(r) + 0.7152 * toLin(g) + 0.0722 * toLin(b);
}

function contrastRatio(fg: Rgb, bg: Rgb): number {
  const l1 = relativeLuminance(fg);
  const l2 = relativeLuminance(bg);
  const hi = Math.max(l1, l2);
  const lo = Math.min(l1, l2);
  return (hi + 0.05) / (lo + 0.05);
}

function extractThemeVars(cssText: string, theme: 'dark' | 'light'): Record<string, string> {
  const marker =
    theme === 'dark' ? ':root,\n  :root[data-theme="dark"] {' : ':root[data-theme="light"] {';
  const normalized = cssText.replace(/\r\n/g, '\n');
  const startIdx = normalized.indexOf(marker);
  if (startIdx < 0) {
    throw new Error(`Missing theme block for ${theme}`);
  }
  let depth = 0;
  let blockStart = -1;
  let blockEnd = -1;
  for (let i = startIdx; i < normalized.length; i++) {
    const ch = normalized[i];
    if (ch === '{') {
      if (depth === 0) blockStart = i + 1;
      depth += 1;
    } else if (ch === '}') {
      depth -= 1;
      if (depth === 0) {
        blockEnd = i;
        break;
      }
    }
  }
  const block = normalized.slice(blockStart, blockEnd);
  const vars: Record<string, string> = {};
  const re = /(--[a-z0-9-]+)\s*:\s*([^;]+);/gi;
  let match: RegExpExecArray | null = re.exec(block);
  while (match) {
    vars[match[1]] = match[2].trim();
    match = re.exec(block);
  }
  return vars;
}

describe('v0.9.5 WCAG 2.1 contrast audit across Light & Dark theme tokens', () => {
  it('meets WCAG AA >= 4.5:1 for all Light theme foreground/background pairs', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([fsPromise, pathPromise, urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const indexCssRaw = fsMod.readFileSync(pathMod.resolve(dir, '../../index.css'), 'utf-8');
    const lightVars = extractThemeVars(indexCssRaw, 'light');

    const surface = parseHexColor(lightVars['--surface']);
    const paper = parseHexColor(lightVars['--paper']);
    const sunk = parseHexColor(lightVars['--surface-sunk']);
    const elevated = parseHexColor(lightVars['--surface-elevated']);
    const chartBg = parseHexColor(lightVars['--chart-bg']);

    const textTokens = ['--ink', '--ink-soft', '--ink-muted', '--ink-faint', '--accent-text'];
    const surfaces: Array<[string, Rgb]> = [
      ['--paper', paper],
      ['--surface', surface],
      ['--surface-sunk', sunk],
      ['--surface-elevated', elevated],
    ];

    for (const fgName of textTokens) {
      const fg = parseHexColor(lightVars[fgName]);
      for (const [bgName, bg] of surfaces) {
        const ratio = contrastRatio(fg, bg);
        expect(ratio, `Light ${fgName} (${lightVars[fgName]}) on ${bgName}`).toBeGreaterThanOrEqual(4.5);
      }
    }

    const accentBg = parseHexColor(lightVars['--accent']);
    const accentHoverBg = parseHexColor(lightVars['--accent-hover']);
    const accentInk = parseHexColor(lightVars['--accent-ink']);
    expect(contrastRatio(accentInk, accentBg), 'Light primary btn default').toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(accentInk, accentHoverBg), 'Light primary btn hover').toBeGreaterThanOrEqual(4.5);

    const up = parseHexColor(lightVars['--up']);
    const down = parseHexColor(lightVars['--down']);
    expect(contrastRatio(up, surface), 'Light --up on --surface').toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(down, surface), 'Light --down on --surface').toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(up, mixRgb(up, surface, 0.09)), 'Light .delta--up').toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(down, mixRgb(down, surface, 0.09)), 'Light .delta--down').toBeGreaterThanOrEqual(4.5);

    const infoInk = parseHexColor(lightVars['--info-ink']);
    const warnInk = parseHexColor(lightVars['--warn-ink']);
    const warnTint = parseHexColor(lightVars['--warn-tint']);
    const dangerInk = parseHexColor(lightVars['--danger-ink']);
    const infoTint = parseHexColor(lightVars['--info-tint']);
    expect(contrastRatio(infoInk, mixRgb(infoTint, surface, 0.1)), 'Light --info-ink note').toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(warnInk, mixRgb(warnTint, surface, 0.12)), 'Light --warn-ink note').toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(dangerInk, mixRgb(dangerInk, surface, 0.11)), 'Light --danger-ink chip').toBeGreaterThanOrEqual(4.5);

    expect(contrastRatio(parseHexColor(lightVars['--chart-pred-label']), chartBg)).toBeGreaterThanOrEqual(4.5);
    expect(
      contrastRatio(
        parseHexColor(lightVars['--chart-tooltip-ink']),
        parseHexColor(lightVars['--chart-tooltip-bg']),
      ),
    ).toBeGreaterThanOrEqual(4.5);
  });

  it('meets WCAG AA >= 4.5:1 for all Dark theme foreground/background pairs', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([fsPromise, pathPromise, urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const indexCssRaw = fsMod.readFileSync(pathMod.resolve(dir, '../../index.css'), 'utf-8');
    const darkVars = extractThemeVars(indexCssRaw, 'dark');

    const surface = parseHexColor(darkVars['--surface']);
    const paper = parseHexColor(darkVars['--paper']);
    const sunk = parseHexColor(darkVars['--surface-sunk']);
    const elevated = parseHexColor(darkVars['--surface-elevated']);
    const chartBg = parseHexColor(darkVars['--chart-bg']);

    const textTokens = ['--ink', '--ink-soft', '--ink-muted', '--ink-faint', '--accent-text'];
    for (const fgName of textTokens) {
      const fg = parseHexColor(darkVars[fgName]);
      for (const [bgName, bg] of [
        ['--paper', paper],
        ['--surface', surface],
        ['--surface-sunk', sunk],
        ['--surface-elevated', elevated],
      ] as Array<[string, Rgb]>) {
        expect(contrastRatio(fg, bg), `Dark ${fgName} on ${bgName}`).toBeGreaterThanOrEqual(4.5);
      }
    }

    const accentInk = parseHexColor(darkVars['--accent-ink']);
    expect(contrastRatio(accentInk, parseHexColor(darkVars['--accent']))).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(accentInk, parseHexColor(darkVars['--accent-hover']))).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(parseHexColor(darkVars['--up']), surface)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(parseHexColor(darkVars['--down']), surface)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(parseHexColor(darkVars['--info-ink']), surface)).toBeGreaterThanOrEqual(4.5);
    expect(contrastRatio(parseHexColor(darkVars['--chart-pred-label']), chartBg)).toBeGreaterThanOrEqual(4.5);
    expect(
      contrastRatio(
        parseHexColor(darkVars['--chart-tooltip-ink']),
        parseHexColor(darkVars['--chart-tooltip-bg']),
      ),
    ).toBeGreaterThanOrEqual(4.5);
  });

  it('meets WCAG AA >= 4.5:1 across all 3 color schemes (CN/INTL/CVD) x 2 themes (Dark/Light)', async () => {
    const [fsMod, pathMod, urlMod] = await Promise.all([fsPromise, pathPromise, urlPromise]);
    const dir = pathMod.resolve(urlMod.fileURLToPath(import.meta.url), '..');
    const indexCssRaw = fsMod.readFileSync(pathMod.resolve(dir, '../../index.css'), 'utf-8');
    const normalized = indexCssRaw.replace(/\r\n/g, '\n');

    const darkVars = extractThemeVars(indexCssRaw, 'dark');
    const lightVars = extractThemeVars(indexCssRaw, 'light');

    const extractCvdVars = (marker: string): Record<string, string> => {
      const startIdx = normalized.indexOf(marker);
      if (startIdx < 0) throw new Error(`Missing CVD block: ${marker}`);
      const open = normalized.indexOf('{', startIdx);
      const close = normalized.indexOf('}', open);
      const block = normalized.slice(open + 1, close);
      const out: Record<string, string> = {};
      const re = /(--[a-z0-9-]+)\s*:\s*([^;]+);/gi;
      let match: RegExpExecArray | null = re.exec(block);
      while (match) {
        out[match[1]] = match[2].trim();
        match = re.exec(block);
      }
      return out;
    };

    const cvdDark = extractCvdVars(':root[data-theme="dark"][data-color-scheme="cvd"] {');
    const cvdLight = extractCvdVars(':root[data-theme="light"][data-color-scheme="cvd"] {');

    const matrix: Array<{ label: string; up: string; down: string; surface: string; paper: string }> = [
      { label: 'CN/Dark', up: darkVars['--up'], down: darkVars['--down'], surface: darkVars['--surface'], paper: darkVars['--paper'] },
      { label: 'INTL/Dark', up: darkVars['--down'], down: darkVars['--up'], surface: darkVars['--surface'], paper: darkVars['--paper'] },
      { label: 'CVD/Dark', up: cvdDark['--up'], down: cvdDark['--down'], surface: darkVars['--surface'], paper: darkVars['--paper'] },
      { label: 'CN/Light', up: lightVars['--up'], down: lightVars['--down'], surface: lightVars['--surface'], paper: lightVars['--paper'] },
      { label: 'INTL/Light', up: lightVars['--down'], down: lightVars['--up'], surface: lightVars['--surface'], paper: lightVars['--paper'] },
      { label: 'CVD/Light', up: cvdLight['--up'], down: cvdLight['--down'], surface: lightVars['--surface'], paper: lightVars['--paper'] },
    ];

    for (const row of matrix) {
      const up = parseHexColor(row.up);
      const down = parseHexColor(row.down);
      const surf = parseHexColor(row.surface);
      const pap = parseHexColor(row.paper);
      expect(contrastRatio(up, surf), `${row.label} up on surface`).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(down, surf), `${row.label} down on surface`).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(up, pap), `${row.label} up on paper`).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(down, pap), `${row.label} down on paper`).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(up, mixRgb(up, surf, 0.09)), `${row.label} delta--up`).toBeGreaterThanOrEqual(4.5);
      expect(contrastRatio(down, mixRgb(down, surf, 0.09)), `${row.label} delta--down`).toBeGreaterThanOrEqual(4.5);
    }
  });
});

// --- Merged from errorMessages.test.ts ---
describe('errorMessages.parseApiError', () => {
  it('maps AUTH_REQUIRED and AUTH_LOCKED with safe localized actions', () => {
    const authErr = parseApiError({
      code: 'AUTH_REQUIRED',
      detail: 'Traceback (most recent call last): raw secret path C:\\secret\\token',
      request_id: 'req-auth-1',
    });
    expect(authErr.code).toBe('AUTH_REQUIRED');
    expect(authErr.actionKind).toBe('retry');
    expect(authErr.title).toContain('拒绝');
    expect(authErr.message).not.toContain('Traceback');
    expect(authErr.requestId).toBe('req-auth-1');

    const lockedErr = parseApiError({
      code: 'AUTH_LOCKED',
      detail: 'Locked out',
      meta: { retry_after: 42 },
    });
    expect(lockedErr.code).toBe('AUTH_LOCKED');
    expect(lockedErr.actionKind).toBe('wait_retry');
    expect(lockedErr.retryAfterSeconds).toBe(42);
    expect(lockedErr.message).toContain('42 秒');
  });

  it('interpolates meta.retry_after and meta.symbol cleanly', () => {
    const rateLimited = parseApiError({
      code: 'DATA_SOURCE_RATE_LIMITED',
      detail: 'HTTP 429 from upstream',
      meta: { source_id: 'akshare', retry_after: 15 },
    });
    expect(rateLimited.actionKind).toBe('wait_retry');
    expect(rateLimited.retryAfterSeconds).toBe(15);
    expect(rateLimited.message).toContain('akshare');
    expect(rateLimited.message).toContain('15 秒');

    const noData = parseApiError({
      code: 'NO_LOCAL_DATA',
      detail: 'Not found locally',
      meta: { symbol: '600519.SH' },
    });
    expect(noData.actionKind).toBe('open_update');
    expect(noData.message).toContain('600519.SH');
  });

  it('maps DATA_SOURCE_SSL_ERROR and PREDICTION_POOL_EXHAUSTED', () => {
    const sslErr = parseApiError({
      code: 'DATA_SOURCE_SSL_ERROR',
      detail: 'SSL: CERTIFICATE_VERIFY_FAILED',
    });
    expect(sslErr.actionKind).toBe('open_provider_settings');
    expect(sslErr.title).toContain('SSL');

    const poolErr = parseApiError({
      code: 'PREDICTION_POOL_EXHAUSTED',
      detail: 'Worker pool saturated',
      meta: { retry_after: 8 },
    });
    expect(poolErr.actionKind).toBe('retry');
    expect(poolErr.retryAfterSeconds).toBe(8);
  });

  it('maps NETWORK_ERROR and unknown errors without leaking raw stack traces', () => {
    const netErr = parseApiError(new TypeError('Failed to fetch'));
    expect(netErr.code).toBe('NETWORK_ERROR');
    expect(netErr.actionKind).toBe('retry');
    expect(netErr.message).not.toContain('Failed to fetch');

    const built = buildApiClientError(
      500,
      'Traceback (most recent call last): File "/app/secret.py", line 99',
    );
    expect(built).toBeInstanceOf(ApiClientError);
    expect(built.detail).toContain('[path]');
    expect(built.message).not.toContain('Traceback');
    expect(built.message).not.toContain('/app/secret.py');

    const unknown = parseApiError({ code: 'UNKNOWN_X', detail: 'File "/etc/passwd" line 12' });
    expect(unknown.code).toBe('UNKNOWN_X');
    expect(unknown.title.length).toBeGreaterThan(0);
    expect(unknown.message).not.toContain('/etc/passwd');
  });
});

// --- Merged from exportUtils.test.ts ---
describe('exportUtils', () => {
  let capturedBlobs: Blob[] = [];
  let capturedFilenames: string[] = [];

  beforeEach(() => {
    capturedBlobs = [];
    capturedFilenames = [];

    const mockAnchor = {
      href: '',
      download: '',
      style: { display: '' },
      click: vi.fn(),
    };

    vi.stubGlobal('document', {
      createElement: vi.fn(() => mockAnchor),
      body: {
        appendChild: vi.fn(),
        removeChild: vi.fn(),
      },
    });
    vi.stubGlobal('window', {
      setTimeout: vi.fn((fn: () => void) => {
        fn();
        return 1;
      }),
    });
    vi.stubGlobal('URL', {
      createObjectURL: vi.fn((blob: Blob) => {
        capturedBlobs.push(blob);
        return 'blob:mock-url';
      }),
      revokeObjectURL: vi.fn(),
    });

    // Capture filename on click
    mockAnchor.click = vi.fn(() => {
      capturedFilenames.push(mockAnchor.download);
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('exports CSV with UTF-8 BOM, comma/quote escaping, and spreadsheet formula neutralization', async () => {
    const sampleRows: IndicatorRow[] = [
      {
        ts: '2026-11-28T00:00:00Z',
        open: 100.5,
        high: 102.0,
        low: 99.8,
        close: 101.25,
        volume: 250000,
        ma_5: 100.1,
      } as IndicatorRow,
    ];

    // Inject Excel formula prefix & comma/quote characters through symbol segment
    const ok = exportBarsIndicatorsToCsv('=SUM(A1),"+cmd"', '1d', 'qfq', sampleRows);
    expect(ok).toBe(true);
    expect(capturedBlobs).toHaveLength(1);
    expect(capturedFilenames[0]).toMatch(/^mie_SUM_A1_cmd_1d_qfq_.*\.csv$/);

    const rawBytes = new Uint8Array(await capturedBlobs[0].arrayBuffer());
    // UTF-8 BOM: EF BB BF
    expect(Array.from(rawBytes.slice(0, 3))).toEqual([0xef, 0xbb, 0xbf]);
    const text = await capturedBlobs[0].text();
    // Neutralized formula cell prefixed with single quote and wrapped in CSV double quotes
    expect(text).toContain(`"'=SUM(A1),""+cmd"""`);
  });

  it('exports valid JSON and Markdown reports for multi-model EvaluationRunRecord', async () => {
    const record: EvaluationRunRecord = {
      evaluation_id: 'eval_step11_001',
      symbol: '600519.SH',
      horizon: 5,
      timeframe: '1d',
      threshold_mode: 'horizon_scaled',
      code_version: '0.4.1',
      feature_schema_hash: 'sha256_schema_demo',
      input_data_fingerprint: 'sha256_data_demo',
      sample_count: 320,
      sample_start: '2025-01-02T00:00:00Z',
      sample_end: '2026-11-28T00:00:00Z',
      baseline_model: 'naive_drift_baseline',
      models: [],
      leaderboard: [
        {
          rank: 1,
          model_name: 'ridge_linear_baseline',
          status: 'completed',
          valid_test_samples: 180,
          failed_folds: 0,
          mae: 0.0123,
          rmse: 0.0189,
          directional_accuracy: 0.5789,
          macro_f1: 0.54,
          picp_80: 0.812,
          picp_95: 0.945,
          interval_score_80: 0.0432,
        },
      ],
      fairness_audit: {
        identical_target_spec: true,
        identical_horizon: true,
        identical_fold_count: true,
        identical_valid_samples: true,
        common_valid_sample_count: 180,
        notes: ['All folds evaluated on identical target alignment.'],
      },
      is_synthetic: false,
      created_at: '2026-11-29T12:00:00Z',
    };

    expect(exportEvaluationToJson(record)).toBe(true);
    expect(exportEvaluationToMarkdown(record)).toBe(true);
    expect(capturedBlobs).toHaveLength(2);

    const jsonText = await capturedBlobs[0].text();
    const parsed = JSON.parse(jsonText) as EvaluationRunRecord;
    expect(parsed.evaluation_id).toBe('eval_step11_001');
    expect(parsed.leaderboard[0].model_name).toBe('ridge_linear_baseline');

    const mdText = await capturedBlobs[1].text();
    expect(mdText).toContain('# Market Insight Engine · 多模型同口径评估报告 (600519.SH)');
    expect(mdText).toContain('600519.SH');
    expect(mdText).toContain('| # | 模型 | 状态 | 有效样本 |');
    expect(mdText).toContain('| 1 | ridge_linear_baseline | completed | 180 |');
  });
});

// --- Merged from i18n.test.ts ---
function extractPlaceholders(text: string): string[] {
  const matches = Array.from(text.matchAll(/\{([a-zA-Z0-9_]+)\}/g)).map((m) => m[1]);
  return Array.from(new Set(matches)).sort();
}

describe('i18n dictionaries and runtime helpers', () => {
  it('defines exact key parity and non-empty strings across zh-CN, zh-TW, and en-US', async () => {
    expect(SUPPORTED_LOCALES).toEqual(['zh-CN', 'zh-TW', 'en-US']);
    await Promise.all(SUPPORTED_LOCALES.map((loc) => loadLocaleDictionary(loc)));
    const baseKeys = Object.keys(DICTIONARIES['zh-CN']).sort();
    expect(baseKeys.length).toBeGreaterThan(250);

    for (const locale of SUPPORTED_LOCALES) {
      const dict = DICTIONARIES[locale]!;
      const keys = Object.keys(dict).sort();
      expect(keys).toEqual(baseKeys);

      for (const key of baseKeys) {
        const val = dict[key as keyof typeof dict];
        expect(typeof val).toBe('string');
        expect(val.trim().length, `${locale}.${key} must not be empty`).toBeGreaterThan(0);

        const baseVars = extractPlaceholders(DICTIONARIES['zh-CN'][key as keyof typeof dict]);
        const localeVars = extractPlaceholders(val);
        expect(localeVars, `${locale}.${key} placeholders must match zh-CN`).toEqual(baseVars);
      }
    }
  });

  it('defaults to zh-CN safely in non-browser or empty storage environments', () => {
    expect(LANG_STORAGE_KEY).toBe('mie.lang');
    expect(getStoredLocale()).toBe('zh-CN');
    expect(isSupportedLocale('zh-CN')).toBe(true);
    expect(isSupportedLocale('zh-TW')).toBe(true);
    expect(isSupportedLocale('en-US')).toBe(true);
    expect(isSupportedLocale('fr-FR')).toBe(false);
  });

  it('interpolates named parameters across all three locales cleanly', () => {
    expect(formatMessage('Hello {name}, {count} items', { name: 'MIE', count: 6 })).toBe(
      'Hello MIE, 6 items',
    );
    expect(translate('zh-CN', 'pred.cooldownBtn', { seconds: 1 })).toBe('冷却 1s');
    expect(translate('zh-TW', 'pred.cooldownBtn', { seconds: 1 })).toBe('冷卻 1s');
    expect(translate('en-US', 'pred.cooldownBtn', { seconds: 1 })).toBe('Wait 1s');
  });

  it('localizes API error catalog messages accurately by localeOverride', () => {
    const sampleErr = { code: 'RATE_LIMIT_EXCEEDED', detail: 'Too fast' };
    const cn = parseApiError(sampleErr, 'zh-CN');
    const tw = parseApiError(sampleErr, 'zh-TW');
    const en = parseApiError(sampleErr, 'en-US');

    expect(cn.title).toContain('请求过于频繁');
    expect(tw.title).toContain('請求過於頻繁');
    expect(en.title).toBe('Rate Limit Exceeded');
  });
});
