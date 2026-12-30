import { describe, expect, it } from 'vitest';
import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { useFormDraft } from '../useFormDraft';
import type {
  BacktestRunResponse,
  EventStudyResponse,
  Market,
  PortfolioSummary,
  PredictionResult,
  Security,
  SystemMetricsSnapshot,
} from '../../types';

describe('v0.11.5 useFormDraft and domain-split types barrel', () => {
  it('renders initial draft cleanly with dirty=false and exports expected API', () => {
    let captured: ReturnType<typeof useFormDraft<{ name: string; count: number }>> | null = null;
    const Probe: React.FC = () => {
      captured = useFormDraft({ name: 'alpha', count: 1 });
      return React.createElement(
        'span',
        null,
        `${captured.draft.name}:${captured.draft.count}:${String(captured.dirty)}`,
      );
    };
    const html = renderToStaticMarkup(React.createElement(Probe));
    expect(html).toContain('alpha:1:false');
    expect(captured).not.toBeNull();
    expect(typeof captured!.patch).toBe('function');
    expect(typeof captured!.update).toBe('function');
    expect(typeof captured!.reset).toBe('function');
    expect(typeof captured!.commit).toBe('function');
    expect(typeof captured!.setError).toBe('function');
  });

  it('re-exports domain types across market, backtest, eventStudy, portfolio, prediction, metrics', () => {
    const m: Market = 'CN_A';
    const sec: Pick<Security, 'symbol' | 'market'> = { symbol: '600519.SH', market: m };
    const checks = [
      sec.symbol,
      undefined as unknown as BacktestRunResponse | undefined,
      undefined as unknown as EventStudyResponse | undefined,
      undefined as unknown as PortfolioSummary | undefined,
      undefined as unknown as PredictionResult | undefined,
      undefined as unknown as SystemMetricsSnapshot | undefined,
    ];
    expect(checks[0]).toBe('600519.SH');
  });
});
