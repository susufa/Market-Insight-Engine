import type { AdjustType, EvaluationRunRecord, IndicatorRow, Timeframe } from '../types';

function triggerDownload(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function escapeCsvCell(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (typeof value === 'number') {
    return Number.isFinite(value) ? String(value) : '';
  }
  let text = String(value);
  // Prevent spreadsheet formula execution if cell starts with active formula prefix
  if (/^[=+\t@]/.test(text)) {
    text = "'" + text;
  }
  if (/[",\r\n]/.test(text)) {
    return `"${text.replace(/"/g, '""')}"`;
  }
  return text;
}

function safeFileSegment(raw: string): string {
  return raw.replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '') || 'export';
}

export function exportBarsIndicatorsToCsv(
  symbol: string,
  timeframe: Timeframe,
  adjType: AdjustType,
  rows: IndicatorRow[],
): boolean {
  if (!rows || rows.length === 0) return false;

  const headers = [
    '日期',
    '标的',
    '周期',
    '复权',
    '开盘价',
    '最高价',
    '最低价',
    '收盘价',
    '成交量',
    '成交额',
    'MA5',
    'MA10',
    'MA20',
    'MA60',
    'EMA12',
    'EMA26',
    'MACD_DIF',
    'MACD_DEA',
    'MACD_HIST',
    'RSI6',
    'RSI12',
    'RSI14',
    'KDJ_K',
    'KDJ_D',
    'KDJ_J',
    'BOLL_UP',
    'BOLL_MID',
    'BOLL_LOW',
    'ATR14',
  ];

  const lines: string[] = [headers.map(escapeCsvCell).join(',')];
  for (const r of rows) {
    const cells: unknown[] = [
      r.ts.slice(0, 10),
      symbol,
      timeframe,
      adjType,
      r.open,
      r.high,
      r.low,
      r.close,
      r.volume,
      r.amount,
      r.ma_5 ?? '',
      r.ma_10 ?? '',
      r.ma_20 ?? '',
      r.ma_60 ?? '',
      r.ema_12 ?? '',
      r.ema_26 ?? '',
      r.macd_dif ?? '',
      r.macd_dea ?? '',
      r.macd_hist ?? '',
      r.rsi_6 ?? '',
      r.rsi_12 ?? '',
      r.rsi_14 ?? '',
      r.kdj_k ?? '',
      r.kdj_d ?? '',
      r.kdj_j ?? '',
      r.boll_upper ?? '',
      r.boll_mid ?? '',
      r.boll_lower ?? '',
      r.atr_14 ?? '',
    ];
    lines.push(cells.map(escapeCsvCell).join(','));
  }

  // Prepend UTF-8 BOM (\uFEFF) so Windows Excel opens Chinese headers without mojibake
  const csvContent = '\uFEFF' + lines.join('\r\n');
  const blob = new Blob([csvContent], { type: 'text/csv;charset=utf-8;' });
  const dateTag = new Date().toISOString().slice(0, 10);
  const filename = `mie_${safeFileSegment(symbol)}_${timeframe}_${adjType}_${dateTag}.csv`;
  triggerDownload(blob, filename);
  return true;
}

export function exportEvaluationToJson(record: EvaluationRunRecord): boolean {
  const payload = JSON.stringify(record, null, 2);
  const blob = new Blob([payload], { type: 'application/json;charset=utf-8;' });
  const filename = `mie_eval_${safeFileSegment(record.symbol)}_${record.horizon}d_${safeFileSegment(record.evaluation_id)}.json`;
  triggerDownload(blob, filename);
  return true;
}

function fmtOpt(val: number | null | undefined, digits: number = 4, pct: boolean = false): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  return pct ? `${(val * 100).toFixed(digits)}%` : val.toFixed(digits);
}

export function exportEvaluationToMarkdown(record: EvaluationRunRecord): boolean {
  const lines: string[] = [
    `# Market Insight Engine · 多模型同口径评估报告 (${record.symbol})`,
    '',
    `- **评估编号**：\`${record.evaluation_id}\``,
    `- **标的 / 周期 / 视界**：\`${record.symbol}\` · \`${record.timeframe}\` · \`${record.horizon}D\``,
    `- **样本区间**：${record.sample_start.slice(0, 10)} → ${record.sample_end.slice(0, 10)}（总样本 ${record.sample_count}）`,
    `- **共同有效评估样本**：${record.fairness_audit.common_valid_sample_count}（同目标=${record.fairness_audit.identical_target_spec ? 'PASS' : 'FAIL'}，同样本=${record.fairness_audit.identical_valid_samples ? 'PASS' : 'FAIL'}）`,
    `- **数据指纹**：\`${record.input_data_fingerprint}\``,
    `- **生成时间**：${record.created_at}`,
    '',
    '## 排行榜汇总 (Fair Benchmark)',
    '',
    '| # | 模型 | 状态 | 有效样本 | 失败折 | MAE | RMSE | 方向准确率 | Macro-F1 | PICP 80% | PICP 95% | IS80 |',
    '|---|---|---|---|---|---|---|---|---|---|---|---|',
  ];

  for (const row of record.leaderboard) {
    lines.push(
      `| ${row.rank} | ${row.model_name} | ${row.status} | ${row.valid_test_samples} | ${row.failed_folds} | ${fmtOpt(row.mae, 4)} | ${fmtOpt(row.rmse, 4)} | ${fmtOpt(row.directional_accuracy, 2, true)} | ${fmtOpt(row.macro_f1, 2)} | ${fmtOpt(row.picp_80, 1, true)} | ${fmtOpt(row.picp_95, 1, true)} | ${fmtOpt(row.interval_score_80, 4)} |`,
    );
  }

  if (record.fairness_audit.notes && record.fairness_audit.notes.length > 0) {
    lines.push('', '## 公平性审计说明', '');
    for (const note of record.fairness_audit.notes) {
      lines.push(`- ${note}`);
    }
  }

  lines.push(
    '',
    '---',
    '> 免责声明：本报告仅用于量化研究与历史样本外验证参考，不构成任何投资建议。',
  );

  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8;' });
  const filename = `mie_eval_${safeFileSegment(record.symbol)}_${record.horizon}d_${safeFileSegment(record.evaluation_id)}.md`;
  triggerDownload(blob, filename);
  return true;
}
