// Consolidated domain test suite: portfolio_news.test.ts
// Sources: v097PortfolioNavAndBacktest.test.ts, v098NewsSemanticAndEventStudy.test.ts

import React from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { exportResearchReport, fetchBacktestTemplates, fetchPortfolioNav, previewPortfolioRebalance, runStrategyBacktest, updatePortfolioCostMethod, fetchNewsEventStudy, fetchNewsEventStudySamples, rebuildNewsSemanticIndex, searchNewsHybrid } from '../../api';
import { BacktestLabModal } from '../../components/BacktestLabModal';
import { PortfolioNavCard } from '../../components/PortfolioNavCard';
import { PortfolioRebalanceDrawer } from '../../components/PortfolioRebalanceDrawer';
import { I18nProvider } from '../../i18n/I18nContext';
import { enUS } from '../../i18n/enUS';
import { zhCN } from '../../i18n/zhCN';
import { zhTW } from '../../i18n/zhTW';
import { EventStudyDrilldownDrawer } from '../../components/EventStudyDrilldownDrawer';
import { NewsEventStudyView } from '../../components/NewsEventStudyView';
import type { EventStudyResponse, EventStudySampleItem } from '../../types';

// --- Merged from v097PortfolioNavAndBacktest.test.ts ---
describe('v0.9.7 Portfolio NAV, Rebalance, Vectorized Backtest & Report Export', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('i18n keys for v0.9.7 NAV, FIFO, Rebalance & Backtest exist in all 3 locales', () => {
    const requiredKeys = [
      'portfolio.costMethodWeighted',
      'portfolio.costMethodFifo',
      'portfolio.navCardTitle',
      'portfolio.rebalanceTitle',
      'chart.backtestBtn',
      'backtest.modalTitle',
      'backtest.runBtn',
      'backtestTemplateDualMa',
      'backtestTemplateAiSignal',
    ] as const;

    for (const k of requiredKeys) {
      expect(zhCN[k]?.length).toBeGreaterThan(0);
      expect(zhTW[k]?.length).toBeGreaterThan(0);
      expect(enUS[k]?.length).toBeGreaterThan(0);
    }
  });

  it('PortfolioNavCard, PortfolioRebalanceDrawer & BacktestLabModal render accessible SSR markup', () => {
    const htmlNav = renderToStaticMarkup(
      React.createElement(I18nProvider, {
        children: React.createElement(PortfolioNavCard, {
          accountId: 'acc_1',
          accountName: 'Main',
          baseCurrency: 'CNY',
          costMethod: 'fifo',
          colorScheme: 'CN',
          refreshTick: 0,
        }),
      }),
    );
    expect(htmlNav).toContain('data-testid="portfolio-nav-card"');
    expect(htmlNav).toContain('data-testid="portfolio-nav-benchmark"');
    expect(htmlNav).toContain('data-testid="portfolio-nav-export-pdf"');

    const htmlReb = renderToStaticMarkup(
      React.createElement(I18nProvider, {
        children: React.createElement(PortfolioRebalanceDrawer, {
          isOpen: true,
          accountId: 'acc_1',
          baseCurrency: 'CNY',
          positions: [],
          onClose: () => undefined,
        }),
      }),
    );
    expect(htmlReb).toContain('role="dialog"');
    expect(htmlReb).toContain('aria-modal="true"');
    expect(htmlReb).toContain('data-testid="portfolio-rebalance-drawer"');

    const htmlBt = renderToStaticMarkup(
      React.createElement(I18nProvider, {
        children: React.createElement(BacktestLabModal, {
          isOpen: true,
          initialSymbol: '600519.SH',
          colorScheme: 'CN',
          onClose: () => undefined,
        }),
      }),
    );
    expect(htmlBt).toContain('role="dialog"');
    expect(htmlBt).toContain('aria-modal="true"');
    expect(htmlBt).toContain('data-testid="backtest-lab-modal"');
    expect(htmlBt).toContain('600519.SH');
  });

  it('API client functions dispatch expected v0.9.7 endpoints and parse responses', async () => {
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/reports/export')) {
        return new Response(new Blob(['%PDF-1.4\n'], { type: 'application/pdf' }), {
          status: 200,
          headers: {
            'Content-Type': 'application/pdf',
            'Content-Disposition': 'attachment; filename="mie_report.pdf"',
            'X-Report-SHA256': 'c'.repeat(64),
            'X-App-Version': '0.9.7',
          },
        });
      }
      if (url.includes('/cost-method') && init?.method === 'PATCH') {
        return new Response(JSON.stringify({ account_id: 'acc_1', cost_method: 'fifo' }), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      if (url.includes('/nav')) {
        return new Response(
          JSON.stringify({
            account_id: 'acc_1',
            account_name: 'Main',
            base_currency: 'CNY',
            cost_method: 'fifo',
            benchmark: '000300.SH',
            start_date: '2026-01-02',
            end_date: '2026-01-07',
            write_epoch: 12,
            cache_hit: true,
            twr_total_return_pct: 15.2,
            mwr_annualized_pct: 42.1,
            max_drawdown_pct: -2.1,
            max_drawdown_peak_date: '2026-01-05',
            max_drawdown_trough_date: '2026-01-06',
            current_equity_base: '115200.00',
            net_invested_base: '100000.00',
            realized_pnl_base: '1500.00',
            unrealized_pnl_base: '13700.00',
            series: [],
            currency_exposure: [],
            sector_exposure: [],
            fx_as_of: '',
            fx_source: '',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/rebalance')) {
        return new Response(
          JSON.stringify({
            account_id: 'acc_1',
            base_currency: 'CNY',
            current_equity_base: '100000.00',
            cash_delta_base: '0.00',
            projected_equity_base: '100000.00',
            projected_cash_base: '40000.00',
            target_weight_sum_pct: 60.0,
            total_estimated_fee_base: '18.00',
            dca_periods: 2,
            orders: [],
            warnings: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/backtest/templates')) {
        return new Response(JSON.stringify([{ template_id: 'dual_ma', params: [] }]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return new Response(
        JSON.stringify({
          template: 'dual_ma',
          rebalance_freq: 'daily',
          benchmark: '000300.SH',
          adj_type: 'qfq',
          write_epoch: 5,
          data_snapshot_sha256: 'd'.repeat(64),
          model_provenance: [],
          start_date: '2026-01-02',
          end_date: '2026-02-02',
          initial_capital: 100000,
          final_equity: 112000,
          a_share_constraints: true,
          metrics: {
            total_return_pct: 12.0,
            cagr_pct: 25.0,
            annualized_volatility_pct: 10.0,
            sharpe_ratio: 2.1,
            sortino_ratio: 3.0,
            max_drawdown_pct: -3.2,
            max_drawdown_peak_date: '2026-01-10',
            max_drawdown_trough_date: '2026-01-15',
            calmar_ratio: 7.8,
            win_rate_pct: 60.0,
            profit_factor: 2.0,
            turnover_pct: 80.0,
            total_fees: 40.0,
            trade_count: 6,
            blocked_trade_count: 1,
          },
          equity_curve: [],
          trades: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      );
    });
    vi.stubGlobal('fetch', mockFetch);

    const nav = await fetchPortfolioNav('acc_1', { cost_method: 'fifo', benchmark: '000300.SH' });
    expect(nav.cache_hit).toBe(true);

    const switched = await updatePortfolioCostMethod('acc_1', 'fifo');
    expect(switched.cost_method).toBe('fifo');

    const reb = await previewPortfolioRebalance('acc_1', {
      targets: [{ symbol: '600519.SH', target_weight_pct: 60 }],
      dca_periods: 2,
    });
    expect(reb.dca_periods).toBe(2);

    const tpls = await fetchBacktestTemplates();
    expect(tpls[0].template_id).toBe('dual_ma');

    const bt = await runStrategyBacktest({
      allocations: [{ symbol: '600519.SH', weight: 1 }],
      template: 'dual_ma',
    });
    expect(bt.adj_type).toBe('qfq');

    const rep = await exportResearchReport({
      report_type: 'backtest',
      format: 'pdf',
      title: 'Test',
      symbol: '600519.SH',
      metrics: {},
      series: [],
      trades: [],
    });
    expect(rep.filename).toBe('mie_report.pdf');
    expect(rep.sha256).toBe('c'.repeat(64));
  });
});

// --- Merged from v098NewsSemanticAndEventStudy.test.ts ---
const SAMPLE_STUDY: EventStudyResponse = {
  benchmark: '000300.SH',
  matrix_mode: 'sector_mcap',
  matrix_window: 't_plus_1',
  total_candidate_events: 18,
  valid_sample_count: 14,
  excluded_suspended_count: 2,
  insufficient_bars_count: 2,
  overview_windows: [
    {
      window: 't_minus_1',
      sample_count: 14,
      mean_car_pct: 0.12,
      median_car_pct: 0.08,
      mean_raw_return_pct: 0.15,
      win_rate_pct: 57.1,
      t_stat: 0.65,
      sig_level: 'ns',
    },
    {
      window: 't_0',
      sample_count: 14,
      mean_car_pct: 1.45,
      median_car_pct: 1.2,
      mean_raw_return_pct: 1.6,
      win_rate_pct: 71.4,
      t_stat: 2.34,
      sig_level: 'p<0.05',
    },
    {
      window: 't_plus_1',
      sample_count: 14,
      mean_car_pct: 2.35,
      median_car_pct: 2.0,
      mean_raw_return_pct: 2.55,
      win_rate_pct: 78.6,
      t_stat: 3.12,
      sig_level: 'p<0.01',
    },
    {
      window: 't_plus_3',
      sample_count: 14,
      mean_car_pct: 2.8,
      median_car_pct: 2.4,
      mean_raw_return_pct: 3.05,
      win_rate_pct: 78.6,
      t_stat: 2.75,
      sig_level: 'p<0.05',
    },
    {
      window: 't_plus_5',
      sample_count: 14,
      mean_car_pct: 2.4,
      median_car_pct: 2.1,
      mean_raw_return_pct: 2.7,
      win_rate_pct: 71.4,
      t_stat: 2.1,
      sig_level: 'p<0.10',
    },
  ],
  by_event_type: [
    {
      dimension: 'event_type',
      group_key: 'earnings',
      sample_count: 8,
      windows: [
        {
          window: 't_plus_1',
          sample_count: 8,
          mean_car_pct: 2.95,
          median_car_pct: 2.8,
          mean_raw_return_pct: 3.1,
          win_rate_pct: 87.5,
          t_stat: 3.45,
          sig_level: 'p<0.01',
        },
      ],
    },
  ],
  by_sentiment: [],
  by_sector: [],
  by_mcap_bucket: [],
  heatmap_rows: ['Consumer'],
  heatmap_cols: ['Large'],
  heatmap_cells: [
    {
      row_key: 'Consumer',
      col_key: 'Large',
      sample_count: 8,
      mean_car_pct: 2.35,
      win_rate_pct: 78.6,
      t_stat: 3.12,
      sig_level: 'p<0.01',
    },
  ],
};

const SAMPLE_ITEMS: EventStudySampleItem[] = [
  {
    news_id: 'news_1',
    title: '600519 Earnings Beat Consensus Guidance',
    published_at: '2026-06-10T10:00:00Z',
    t0_date: '2026-06-11',
    symbol: '600519.SH',
    security_name: 'Kweichow Moutai',
    sector: 'Consumer',
    mcap_bucket: 'Large',
    event_type: 'earnings',
    sentiment: 'bullish',
    benchmark: '000300.SH',
    car_by_window: { t_plus_1: 2.85 },
    raw_by_window: { t_plus_1: 3.05 },
    ohlcv_window: [
      {
        trade_date: '2026-06-10',
        open: 1500,
        high: 1520,
        low: 1495,
        close: 1510,
        volume: 100000,
        rel_day: -1,
        is_t0: false,
      },
      {
        trade_date: '2026-06-11',
        open: 1525,
        high: 1560,
        low: 1520,
        close: 1555,
        volume: 180000,
        rel_day: 0,
        is_t0: true,
      },
    ],
  },
];

describe('v0.9.8 News Semantic Hybrid Search & Event Study Analytics', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('i18n keys for v0.9.8 hybrid search & Event Study exist across all 3 locales', () => {
    const requiredKeys = [
      'news.viewStream',
      'news.viewEventStudy',
      'news.searchModeExact',
      'news.searchModeHybrid',
      'news.matchExact',
      'news.matchSemantic',
      'news.matchHybrid',
      'news.indexCountChip',
      'news.indexRebuildBtn',
      'eventStudy.title',
      'eventStudy.heatmapTitle',
      'eventStudy.drawerTitle',
      'eventStudy.miniKlineTitle',
      'eventStudy.jumpChartBtn',
    ] as const;

    for (const k of requiredKeys) {
      expect(zhCN[k]?.length).toBeGreaterThan(0);
      expect(zhTW[k]?.length).toBeGreaterThan(0);
      expect(enUS[k]?.length).toBeGreaterThan(0);
    }
  });

  it('NewsEventStudyView & EventStudyDrilldownDrawer render accessible SSR markup', () => {
    const htmlView = renderToStaticMarkup(
      React.createElement(I18nProvider, {
        children: React.createElement(NewsEventStudyView, {
          onSelectMarketSymbol: () => undefined,
          initialData: SAMPLE_STUDY,
        }),
      }),
    );
    expect(htmlView).toContain('data-testid="event-study-view"');
    expect(htmlView).toContain('data-testid="event-study-car-canvas"');
    expect(htmlView).toContain('role="img"');
    expect(htmlView).toContain('data-testid="event-study-heatmap-table"');
    expect(htmlView).toContain('data-testid="event-study-cell-Consumer-Large"');

    const htmlDrawer = renderToStaticMarkup(
      React.createElement(I18nProvider, {
        children: React.createElement(EventStudyDrilldownDrawer, {
          isOpen: true,
          groupLabel: 'Consumer × Large',
          windowKey: 't_plus_1',
          samples: SAMPLE_ITEMS,
          loading: false,
          error: null,
          onClose: () => undefined,
          onJumpToChart: () => undefined,
        }),
      }),
    );
    expect(htmlDrawer).toContain('role="dialog"');
    expect(htmlDrawer).toContain('aria-modal="true"');
    expect(htmlDrawer).toContain('data-testid="event-study-drilldown-drawer"');
    expect(htmlDrawer).toContain('data-testid="event-study-mini-kline"');
    expect(htmlDrawer).toContain('600519.SH');
  });

  it('API client functions dispatch expected v0.9.8 endpoints and parse payloads', async () => {
    const mockFetch = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/news/semantic-index/rebuild') && init?.method === 'POST') {
        return new Response(
          JSON.stringify({
            status: 'completed',
            backend: 'tfidf_svd',
            indexed_count: 120,
            dimensions: 64,
            vocab_size: 400,
            dirty: false,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/news/search')) {
        return new Response(
          JSON.stringify({
            total: 1,
            limit: 30,
            offset: 0,
            mode: 'hybrid',
            backend: 'tfidf_svd',
            indexed_count: 120,
            latency_ms: 4.2,
            items: [
              {
                news_id: 'news_1',
                url_hash: 'h1',
                title: 'Dovish Fed Cut',
                summary: 'Easing policy',
                source_name: 'Wire',
                source_tier: 'tier1_wire',
                category: 'finance',
                published_at: '2026-06-10T10:00:00Z',
                related_symbols: ['SPX.US'],
                raw_url: 'https://example.com/1',
                provider_id: 'rss',
                language: 'en-US',
                created_at: '2026-06-10T10:00:00Z',
                match_type: 'semantic',
                relevance_score: 0.0328,
                fts_rank: null,
                semantic_score: 0.88,
                highlight_snippet: '货币宽松/利率',
              },
            ],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      if (url.includes('/news/event-study/samples')) {
        return new Response(
          JSON.stringify({
            total: 1,
            window: 't_plus_1',
            samples: SAMPLE_ITEMS,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        );
      }
      return new Response(JSON.stringify(SAMPLE_STUDY), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', mockFetch);

    const searchRes = await searchNewsHybrid({ q: '降息预期', mode: 'hybrid' });
    expect(searchRes.backend).toBe('tfidf_svd');
    expect(searchRes.items[0].match_type).toBe('semantic');

    const rebuildRes = await rebuildNewsSemanticIndex(true);
    expect(rebuildRes.indexed_count).toBe(120);

    const studyRes = await fetchNewsEventStudy({ benchmark: '000300.SH', matrix_window: 't_plus_1' });
    expect(studyRes.valid_sample_count).toBe(14);

    const samplesRes = await fetchNewsEventStudySamples({
      sector: 'Consumer',
      mcap_bucket: 'Large',
      window: 't_plus_1',
    });
    expect(samplesRes.samples[0].symbol).toBe('600519.SH');
  });
});
