import type { Locale } from '../i18n/types';

const MARKET_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  CN_A: { zhCN: 'A股', zhTW: 'A股', enUS: 'CN A-Share' },
  CN: { zhCN: 'A股', zhTW: 'A股', enUS: 'China A' },
  CN_HK: { zhCN: '港股', zhTW: '港股', enUS: 'Hong Kong' },
  HK: { zhCN: '港股', zhTW: '港股', enUS: 'Hong Kong' },
  US: { zhCN: '美股', zhTW: '美股', enUS: 'US Equities' },
  TW: { zhCN: '台股', zhTW: '台股', enUS: 'Taiwan' },
  JP: { zhCN: '日股', zhTW: '日股', enUS: 'Japan' },
  KR: { zhCN: '韩股', zhTW: '韓股', enUS: 'Korea' },
  INDEX: { zhCN: '指数', zhTW: '指數', enUS: 'Index' },
  GLOBAL: { zhCN: '全球', zhTW: '全球', enUS: 'Global' },
};

const QUALITY_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  PASS: { zhCN: '正常', zhTW: '正常', enUS: 'Normal' },
  OK: { zhCN: '正常', zhTW: '正常', enUS: 'OK' },
  WARN: { zhCN: '留意', zhTW: '留意', enUS: 'Warning' },
  FAIL: { zhCN: '异常', zhTW: '異常', enUS: 'Failed' },
  DEGRADED: { zhCN: '降级', zhTW: '降級', enUS: 'Degraded' },
  UNKNOWN: { zhCN: '待核验', zhTW: '待核驗', enUS: 'Pending' },
};

const DATA_ORIGIN_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  real_provider: { zhCN: '直连实盘源', zhTW: '直連實盤源', enUS: 'Live Provider' },
  local_store: { zhCN: '本地主库', zhTW: '本機主庫', enUS: 'Local Store' },
  manual_import: { zhCN: '手工导入', zhTW: '手工匯入', enUS: 'Manual Import' },
  synthetic_test: { zhCN: '离线演示样本', zhTW: '離線示範樣本', enUS: 'Synthetic Sample' },
  unknown: { zhCN: '待标注来源', zhTW: '待標註來源', enUS: 'Unlabeled Source' },
};

const GATE_VALUE_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  ENFORCED: { zhCN: '已启用', zhTW: '已啟用', enUS: 'Enforced' },
  ACTIVE: { zhCN: '运行中', zhTW: '運行中', enUS: 'Active' },
  WAL: { zhCN: 'WAL 模式', zhTW: 'WAL 模式', enUS: 'WAL Mode' },
  PASS: { zhCN: '通过', zhTW: '通過', enUS: 'Passed' },
};

const NEWS_EVENT_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  earnings: { zhCN: '财报业绩', zhTW: '財報業績', enUS: 'Earnings' },
  macro: { zhCN: '宏观经济', zhTW: '總體經濟', enUS: 'Macro' },
  policy: { zhCN: '监管政策', zhTW: '監管政策', enUS: 'Policy' },
  regulation: { zhCN: '监管合规', zhTW: '監管合規', enUS: 'Regulation' },
  mergers: { zhCN: '并购重组', zhTW: '併購重組', enUS: 'M&A' },
  m_and_a: { zhCN: '并购重组', zhTW: '併購重組', enUS: 'M&A' },
  geopolitics: { zhCN: '地缘局势', zhTW: '地緣局勢', enUS: 'Geopolitics' },
  ai_tech: { zhCN: 'AI 与科技', zhTW: 'AI 與科技', enUS: 'AI & Tech' },
  guidance: { zhCN: '业绩指引', zhTW: '業績指引', enUS: 'Guidance' },
  market_move: { zhCN: '盘面异动', zhTW: '盤面異動', enUS: 'Market Move' },
  dividend: { zhCN: '分红派息', zhTW: '配息分紅', enUS: 'Dividend' },
  buyback: { zhCN: '股份回购', zhTW: '庫藏回購', enUS: 'Buyback' },
  sector_trend: { zhCN: '行业景气', zhTW: '產業景氣', enUS: 'Sector Trend' },
  company_news: { zhCN: '公司公告', zhTW: '公司公告', enUS: 'Company News' },
  other: { zhCN: '综合资讯', zhTW: '綜合資訊', enUS: 'General' },
};

const FEATURE_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  ret_1d: { zhCN: '1日收益率', zhTW: '1日報酬率', enUS: '1D Return' },
  ret_3d: { zhCN: '3日收益率', zhTW: '3日報酬率', enUS: '3D Return' },
  ret_5d: { zhCN: '5日收益率', zhTW: '5日報酬率', enUS: '5D Return' },
  ret_10d: { zhCN: '10日收益率', zhTW: '10日報酬率', enUS: '10D Return' },
  ret_20d: { zhCN: '20日收益率', zhTW: '20日報酬率', enUS: '20D Return' },
  ret_60d: { zhCN: '60日收益率', zhTW: '60日報酬率', enUS: '60D Return' },
  mom_5_20: { zhCN: '5/20日动量差', zhTW: '5/20日動能差', enUS: '5/20D Momentum' },
  mom_acc_5_20: { zhCN: '动量加速度', zhTW: '動能加速度', enUS: 'Momentum Accel' },
  vol_5: { zhCN: '5日波动率', zhTW: '5日波動率', enUS: '5D Volatility' },
  vol_20: { zhCN: '20日波动率', zhTW: '20日波動率', enUS: '20D Volatility' },
  vol_ratio_5_20: { zhCN: '短长波动比', zhTW: '短長波動比', enUS: '5/20D Vol Ratio' },
  atr_14_ratio: { zhCN: 'ATR 振幅比', zhTW: 'ATR 振幅比', enUS: 'ATR(14) Ratio' },
  rsi_14: { zhCN: 'RSI(14) 强弱', zhTW: 'RSI(14) 強弱', enUS: 'RSI (14)' },
  macd_hist_norm: { zhCN: 'MACD 柱动能', zhTW: 'MACD 柱動能', enUS: 'MACD Hist Norm' },
  bb_pos_20: { zhCN: '布林带分位', zhTW: '布林通道分位', enUS: 'Bollinger Pos(20)' },
  bb_width_20: { zhCN: '布林带宽', zhTW: '布林帶寬', enUS: 'Bollinger Width' },
  rel_bench_5d: { zhCN: '5日相对大盘', zhTW: '5日相對大盤', enUS: '5D vs Benchmark' },
  rel_bench_20d: { zhCN: '20日相对大盘', zhTW: '20日相對大盤', enUS: '20D vs Benchmark' },
  turnover_ratio_20: { zhCN: '20日量比', zhTW: '20日量比', enUS: '20D Volume Ratio' },
  vol_surge_5_20: { zhCN: '5/20日放量比', zhTW: '5/20日放量比', enUS: '5/20D Vol Surge' },
  gap_open_1d: { zhCN: '隔夜跳空幅度', zhTW: '隔夜跳空幅度', enUS: 'Overnight Gap' },
  intraday_range_1d: { zhCN: '日内振幅', zhTW: '日內振幅', enUS: 'Intraday Range' },
  ma_ratio_5_20: { zhCN: '5/20日均线偏离', zhTW: '5/20日均線偏離', enUS: 'MA5/MA20 Spread' },
  ma_ratio_20_60: { zhCN: '20/60日均线偏离', zhTW: '20/60日均線偏離', enUS: 'MA20/MA60 Spread' },
  close_to_high_20: { zhCN: '距20日高点', zhTW: '距20日高點', enUS: 'Dist to 20D High' },
  close_to_low_20: { zhCN: '距20日低点', zhTW: '距20日低點', enUS: 'Dist to 20D Low' },
};

function pickByLocale(
  entry: { zhCN: string; zhTW: string; enUS: string },
  locale: Locale,
): string {
  if (locale === 'zh-TW') return entry.zhTW;
  if (locale === 'en-US') return entry.enUS;
  return entry.zhCN;
}

export function formatMarketLabel(rawMarket: string | null | undefined, locale: Locale): string {
  const key = (rawMarket ?? 'CN_A').trim().toUpperCase();
  const hit = MARKET_LABELS[key];
  return hit ? pickByLocale(hit, locale) : key;
}

export function formatQualityStatusLabel(
  rawStatus: string | null | undefined,
  locale: Locale,
): string {
  const key = (rawStatus ?? 'UNKNOWN').trim().toUpperCase();
  const hit = QUALITY_LABELS[key];
  return hit ? pickByLocale(hit, locale) : key;
}

export function formatDataOriginLabel(
  rawOrigin: string | null | undefined,
  locale: Locale,
): string {
  const key = (rawOrigin ?? 'unknown').trim().toLowerCase();
  const hit = DATA_ORIGIN_LABELS[key];
  return hit ? pickByLocale(hit, locale) : key;
}

export function formatGateValueLabel(
  rawVal: string | null | undefined,
  locale: Locale,
): string {
  const key = (rawVal ?? '').trim().toUpperCase();
  const hit = GATE_VALUE_LABELS[key];
  return hit ? pickByLocale(hit, locale) : String(rawVal ?? '');
}

export function formatNewsEventTypeLabel(
  rawEventType: string | null | undefined,
  locale: Locale,
): string {
  const key = (rawEventType ?? 'other').trim().toLowerCase().replace(/[\s-]+/g, '_');
  const hit = NEWS_EVENT_LABELS[key];
  if (hit) return pickByLocale(hit, locale);
  return key.replace(/_/g, ' ').replace(/\b\w/g, (ch) => ch.toUpperCase());
}

export function formatFeatureLabel(
  rawFeature: string | null | undefined,
  locale: Locale,
): string {
  const clean = (rawFeature ?? '').trim();
  if (!clean) return '—';
  const hit = FEATURE_LABELS[clean.toLowerCase()];
  if (hit) return pickByLocale(hit, locale);
  return clean.replace(/_/g, ' ').replace(/\b\w/g, (ch) => ch.toUpperCase());
}

const MCAP_BUCKET_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  large_cap: { zhCN: '大盘', zhTW: '大型股', enUS: 'Large Cap' },
  mid_cap: { zhCN: '中盘', zhTW: '中型股', enUS: 'Mid Cap' },
  small_cap: { zhCN: '小盘', zhTW: '小型股', enUS: 'Small Cap' },
  unknown: { zhCN: '未知市值', zhTW: '未知市值', enUS: 'Unknown Cap' },
};

const SIG_LEVEL_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  'p<0.01': { zhCN: '极显著 (p<0.01)', zhTW: '極顯著 (p<0.01)', enUS: 'Significant (p<0.01)' },
  'p<0.05': { zhCN: '显著 (p<0.05)', zhTW: '顯著 (p<0.05)', enUS: 'Significant (p<0.05)' },
  'p<0.10': { zhCN: '边际显著 (p<0.10)', zhTW: '邊際顯著 (p<0.10)', enUS: 'Marginal (p<0.10)' },
  ns: { zhCN: '不显著', zhTW: '不顯著', enUS: 'Not significant' },
};

const SENTIMENT_LABELS: Record<string, { zhCN: string; zhTW: string; enUS: string }> = {
  bullish: { zhCN: '偏多', zhTW: '偏多', enUS: 'Bullish' },
  bearish: { zhCN: '偏空', zhTW: '偏空', enUS: 'Bearish' },
  neutral: { zhCN: '中性', zhTW: '中性', enUS: 'Neutral' },
};

export function formatMcapBucketLabel(raw: string | null | undefined, locale: Locale): string {
  const key = (raw ?? 'unknown').trim().toLowerCase();
  const hit = MCAP_BUCKET_LABELS[key];
  return hit ? pickByLocale(hit, locale) : key;
}

export function formatEventSigLabel(raw: string | null | undefined, locale: Locale): string {
  const key = (raw ?? 'ns').trim().toLowerCase();
  const hit = SIG_LEVEL_LABELS[key];
  return hit ? pickByLocale(hit, locale) : key;
}

export function formatSentimentLabel(raw: string | null | undefined, locale: Locale): string {
  const key = (raw ?? '').trim().toLowerCase();
  const hit = SENTIMENT_LABELS[key];
  return hit ? pickByLocale(hit, locale) : key || '—';
}
