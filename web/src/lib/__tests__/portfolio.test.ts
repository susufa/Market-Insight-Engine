// Consolidated domain test suite: portfolio.test.ts
// Sources: portfolioUi076.test.ts

import { describe, expect, it } from 'vitest';
import { formatPositionChentage, inferDefaultCurrencyForSymbol, listOverweightPositionSymbols, resolvePortfolioPnlClass } from '../portfolioUtils';
import type { TranslationKey } from '../../i18n/types';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { enUS } from '../../i18n/enUS';

// --- Merged from portfolioUi076.test.ts ---
describe('portfolioUi076 helpers & tri-lingual symmetry', () => {
  it('converts position utilization ratio into friendly cheng scale summing to 10.0', () => {
    const resCn = formatPositionChentage('62.5', 'zh-CN');
    expect(resCn.investedCheng).toBe('6.3');
    expect(resCn.cashCheng).toBe('3.7');
    expect(resCn.label).toContain('6.3 成仓');
    expect(resCn.label).toContain('3.7 成现金');

    const resTw = formatPositionChentage(50, 'zh-TW');
    expect(resTw.label).toContain('5.0 成倉');

    const resEn = formatPositionChentage('62.5', 'en-US');
    expect(resEn.label).toContain('62.5% Invested');
  });

  it('detects overweight single holdings strictly above threshold', () => {
    const breached = listOverweightPositionSymbols(
      [
        { symbol: '600519.SH', weight_pct: '38.50' },
        { symbol: 'AAPL.US', weight_pct: '30.00' },
        { symbol: '0700.HK', weight_pct: '12.00' },
      ],
      { max_single_weight_pct: '30.00' },
    );
    expect(breached).toEqual(['600519.SH']);
  });

  it('maps positive/negative P&L CSS tone strictly by user CN vs INTL color scheme', () => {
    expect(resolvePortfolioPnlClass('1250.50', 'CN')).toBe('up');
    expect(resolvePortfolioPnlClass('-320.00', 'CN')).toBe('down');
    // CSS variables (`--up`, `--down`) handle CN vs INTL vs CVD palette mapping once.
    expect(resolvePortfolioPnlClass('1250.50', 'INTL')).toBe('up');
    expect(resolvePortfolioPnlClass('-320.00', 'INTL')).toBe('down');
    expect(resolvePortfolioPnlClass('0.00', 'CN')).toBe('flat');
  });

  it('infers listing currency accurately from multi-market symbol suffixes', () => {
    expect(inferDefaultCurrencyForSymbol('600519.SH')).toBe('CNY');
    expect(inferDefaultCurrencyForSymbol('AAPL.US')).toBe('USD');
    expect(inferDefaultCurrencyForSymbol('0700.HK')).toBe('HKD');
    expect(inferDefaultCurrencyForSymbol('2330.TW')).toBe('TWD');
  });

  it('keeps all portfolio.* and rail.portfolio* tri-lingual i18n keys 100% symmetric and non-empty', () => {
    const keys = (Object.keys(zhCN) as TranslationKey[]).filter(
      (k) => k.startsWith('portfolio.') || k.startsWith('rail.portfolio'),
    );
    expect(keys.length).toBeGreaterThanOrEqual(45);
    for (const k of keys) {
      const cn = zhCN[k];
      const tw = zhTW[k];
      const en = enUS[k];
      expect(cn && cn.trim().length > 0, `zhCN missing ${k}`).toBe(true);
      expect(tw && tw.trim().length > 0, `zhTW missing ${k}`).toBe(true);
      expect(en && en.trim().length > 0, `enUS missing ${k}`).toBe(true);
    }
  });
});
