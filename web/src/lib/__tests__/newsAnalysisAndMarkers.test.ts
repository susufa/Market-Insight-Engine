import { describe, expect, it } from 'vitest';
import { DICTIONARIES } from '../../i18n/I18nContext';
import { SUPPORTED_LOCALES } from '../../i18n/types';
import {
  formatSignedReactionPct,
  formatVolumeRatioLabel,
  mapMajorEventsToVisibleBars,
  resolveBarTradeDate,
  resolveNewsSentimentDeltaClass,
  resolvePriceChangeColorVar,
} from '../newsUtils';
import type { MajorNewsEventDay } from '../../types';

describe('News AI analysis formatting, chart markers & i18n parity (0.7.4)', () => {
  it('maps major P0/P1 events cleanly onto visible chart bars across exchange dates', () => {
    const bars = [
      { ts: '2026-03-09T07:00:00Z' },
      { ts: '2026-03-10T07:00:00Z' },
      { ts: '2026-03-11T07:00:00Z' },
    ];
    const events: MajorNewsEventDay[] = [
      {
        trade_date: '2026-03-10',
        highest_importance: 'P0',
        dominant_sentiment: 'bullish',
        event_count: 1,
        events: [
          {
            news_id: 'news_1',
            title: 'Dividend hike announcement',
            source_name: 'SSE',
            published_at: '2026-03-10T02:30:00Z',
            trade_date: '2026-03-10',
            importance_level: 'P0',
            credibility_score: 95,
            sentiment: 'bullish',
            reaction_regime: 'capital_resonance',
          },
        ],
      },
      {
        trade_date: '2026-03-20',
        highest_importance: 'P1',
        dominant_sentiment: 'neutral',
        event_count: 1,
        events: [],
      },
    ];

    const mapped = mapMajorEventsToVisibleBars(bars, events, false, 'Asia/Shanghai');
    expect(mapped.size).toBe(1);
    expect(mapped.get(1)?.trade_date).toBe('2026-03-10');
    expect(mapped.get(1)?.highest_importance).toBe('P0');

    // Intraday timestamp resolution converts UTC to target exchange calendar day
    expect(resolveBarTradeDate('2026-03-10T01:30:00Z', true, 'America/New_York')).toBe('2026-03-09');
    expect(resolveBarTradeDate('2026-03-10T01:30:00Z', true, 'Asia/Shanghai')).toBe('2026-03-10');
  });

  it('aligns sentiment delta classes & reaction metrics with CN/INTL schemes', () => {
    expect(resolveNewsSentimentDeltaClass('bullish')).toBe('delta--up');
    expect(resolveNewsSentimentDeltaClass('bearish')).toBe('delta--down');
    expect(resolveNewsSentimentDeltaClass('neutral')).toBe('delta--flat');

    expect(resolvePriceChangeColorVar(3.25)).toBe('var(--up)');
    expect(resolvePriceChangeColorVar(-1.8)).toBe('var(--down)');
    expect(resolvePriceChangeColorVar(0)).toBe('var(--ink-soft)');

    expect(formatSignedReactionPct(5.0)).toBe('+5.00%');
    expect(formatSignedReactionPct(-2.345)).toBe('-2.35%');
    expect(formatSignedReactionPct(null)).toBe('—');
    expect(formatVolumeRatioLabel(2.08)).toBe('2.08x');
    expect(formatVolumeRatioLabel(undefined)).toBe('—');
  });

  it('verifies all 0.7.4 news analysis, brief, and chart.events* keys across zh-CN/zh-TW/en-US', () => {
    const keys074 = [
      'news.briefBtn',
      'news.analyzeBtn',
      'news.reanalyzeBtn',
      'news.cachedZeroTokenBadge',
      'news.regimePricedIn',
      'news.regimeResonance',
      'news.regimeDivergence',
      'news.regimePending',
      'chart.eventsToggle',
      'chart.eventsJumpBtn',
    ] as const;

    for (const loc of SUPPORTED_LOCALES) {
      const dict = DICTIONARIES[loc];
      for (const k of keys074) {
        expect(dict[k].trim().length, `${loc}.${k} empty`).toBeGreaterThan(0);
      }
    }
  });
});
