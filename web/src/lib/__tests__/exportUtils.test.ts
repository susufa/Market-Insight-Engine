import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { EvaluationRunRecord, IndicatorRow } from '../../types';
import {
  exportBarsIndicatorsToCsv,
  exportEvaluationToJson,
  exportEvaluationToMarkdown,
} from '../exportUtils';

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
      code_version: '0.3.0',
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
