import { describe, expect, it } from 'vitest';
import { fmtIntradayTimestamp } from '../format';
import { isIntradayTimeframe } from '../../components/ChartWorkspace';

describe('0.6.4 intraday timeframe & exchange-local timestamp helpers', () => {
  it('detects intraday timeframes accurately while leaving daily/macro false', () => {
    for (const tf of ['1m', '5m', '15m', '30m', '60m'] as const) {
      expect(isIntradayTimeframe(tf)).toBe(true);
    }
    for (const tf of ['1d', '1w', '1M', '1Q', '1Y'] as const) {
      expect(isIntradayTimeframe(tf)).toBe(false);
    }
  });

  it('converts UTC timestamps into exchange-local YYYY-MM-DD HH:MM across Asia/Shanghai & America/New_York', () => {
    // 01:35 UTC == 09:35 Asia/Shanghai
    expect(fmtIntradayTimestamp('2026-04-14T01:35:00+00:00', 'Asia/Shanghai', false)).toBe(
      '2026-04-14 09:35',
    );
    expect(fmtIntradayTimestamp('2026-04-14T01:35:00+00:00', 'Asia/Shanghai', true)).toBe(
      '04-14 09:35',
    );
    // 13:30 UTC in April (EDT UTC-4) == 09:30 America/New_York
    expect(fmtIntradayTimestamp('2026-04-14T13:30:00Z', 'America/New_York', false)).toBe(
      '2026-04-14 09:30',
    );
    // 14:30 UTC in Jan (EST UTC-5) == 09:30 America/New_York
    expect(fmtIntradayTimestamp('2026-01-15T14:30:00Z', 'America/New_York', false)).toBe(
      '2026-01-15 09:30',
    );
  });
});
