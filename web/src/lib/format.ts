/** Small, allocation-free formatting helpers shared by every panel. */
import type { Locale } from '../i18n/types';
import { getCurrencySymbol } from './portfolioUtils';

export const isNum = (v: unknown): v is number =>
  typeof v === 'number' && Number.isFinite(v);

export function clamp(v: number, min: number, max: number): number {
  return Math.min(Math.max(v, min), max);
}

export function fmtPrice(value: number | null | undefined, digits = 2): string {
  if (!isNum(value)) return '—';
  return value.toLocaleString('zh-CN', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
  });
}

export function fmtSigned(value: number | null | undefined, digits = 2): string {
  if (!isNum(value)) return '—';
  const sign = value > 0 ? '+' : '';
  return sign + fmtPrice(value, digits);
}

export function fmtPct(value: number | null | undefined, digits = 2): string {
  if (!isNum(value)) return '—';
  const sign = value > 0 ? '+' : '';
  return sign + value.toFixed(digits) + '%';
}

export function fmtCompact(
  value: number | null | undefined,
  unit = '',
  locale: Locale = 'zh-CN',
): string {
  if (!isNum(value)) return '—';
  const abs = Math.abs(value);
  if (locale === 'en-US') {
    if (abs >= 1e9) return (value / 1e9).toFixed(2) + 'B' + unit;
    if (abs >= 1e6) return (value / 1e6).toFixed(2) + 'M' + unit;
    if (abs >= 1e3) return (value / 1e3).toFixed(2) + 'K' + unit;
    return value.toLocaleString('en-US') + unit;
  }
  const yi = locale === 'zh-TW' ? '億' : '亿';
  const wan = locale === 'zh-TW' ? '萬' : '万';
  if (abs >= 1e8) return (value / 1e8).toFixed(2) + yi + unit;
  if (abs >= 1e4) return (value / 1e4).toFixed(2) + wan + unit;
  return value.toLocaleString(locale) + unit;
}

export const fmtVolume = (v: number | null | undefined, locale: Locale = 'zh-CN') =>
  locale === 'en-US' ? fmtCompact(v, '', 'en-US') : fmtCompact(v, '股', locale);

export const fmtAmount = (
  v: number | null | undefined,
  locale: Locale = 'zh-CN',
  currency = 'CNY',
): string => {
  if (!isNum(v)) return '—';
  const cur = (currency || 'CNY').trim().toUpperCase();
  const sym = getCurrencySymbol(cur);
  if (locale === 'en-US') {
    return `${sym}${fmtCompact(v, '', 'en-US')}`;
  }
  if (cur === 'CNY') {
    return fmtCompact(v, '元', locale);
  }
  return `${sym}${fmtCompact(v, '', locale)}`;
};

export function fmtDate(ts: string | null | undefined): string {
  if (!ts) return '—';
  return ts.slice(0, 10);
}

/**
 * Format an ISO UTC timestamp into exchange-local `YYYY-MM-DD HH:MM`
 * (or `MM-DD HH:MM` when `compact=true` for canvas X-axis labels).
 */
export function fmtIntradayTimestamp(
  ts: string | null | undefined,
  exchangeTz: string = 'Asia/Shanghai',
  compact: boolean = false,
): string {
  if (!ts) return '—';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) {
    const clean = ts.replace('T', ' ').slice(0, 16);
    return compact ? clean.slice(5) : clean;
  }
  try {
    const parts = new Intl.DateTimeFormat('en-CA', {
      timeZone: exchangeTz || 'Asia/Shanghai',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hourCycle: 'h23',
    }).formatToParts(d);
    const map: Record<string, string> = {};
    for (const p of parts) {
      map[p.type] = p.value;
    }
    const yr = map.year ?? '1970';
    const mo = map.month ?? '01';
    const dy = map.day ?? '01';
    const hr = map.hour === '24' ? '00' : (map.hour ?? '00');
    const mn = map.minute ?? '00';
    return compact ? `${mo}-${dy} ${hr}:${mn}` : `${yr}-${mo}-${dy} ${hr}:${mn}`;
  } catch {
    const clean = ts.replace('T', ' ').slice(0, 16);
    return compact ? clean.slice(5) : clean;
  }
}

export function fmtClock(ts: string | null | undefined): string {
  if (!ts) return '—';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  return d.toLocaleTimeString('zh-CN', { hour12: false });
}

export function fmtDateTime(ts: string | null | undefined): string {
  if (!ts) return '—';
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  return (
    d.toLocaleDateString('zh-CN', { year: 'numeric', month: '2-digit', day: '2-digit' }) +
    ' ' +
    d.toLocaleTimeString('zh-CN', { hour12: false })
  );
}

/** 0.47 → "47.0%" — a share of a whole, never signed. */
export function fmtShare(value: number | null | undefined, digits = 1): string {
  if (!isNum(value)) return '—';
  return (value * 100).toFixed(digits) + '%';
}

/** 0.0054 → "0.54%"; keeps sign for diverging values. */
export function pctFromRatio(value: number | null | undefined, digits = 2): string {
  if (!isNum(value)) return '—';
  return fmtSigned(value * 100, digits) + '%';
}

export function percent(part: number, total: number, digits = 1): string {
  if (!isNum(part) || !isNum(total) || total <= 0) return '—';
  return ((part / total) * 100).toFixed(digits) + '%';
}

export type Tone = 'up' | 'down' | 'flat';

export function tone(value: number | null | undefined): Tone {
  if (!isNum(value) || value === 0) return 'flat';
  return value > 0 ? 'up' : 'down';
}

/**
 * Return human-friendly security name without ever duplicating the ticker/symbol itself.
 * Falls back to distinct `en_name` when `name` is empty or equals `symbol`/bare code.
 */
export function formatSecurityDisplayName(
  symbol: string,
  name?: string | null,
  enName?: string | null,
): string {
  const sym = symbol.trim().toUpperCase();
  const bare = sym.split('.', 1)[0];
  const cleanName = (name ?? '').trim();
  const upperName = cleanName.toUpperCase();
  if (cleanName && upperName !== sym && upperName !== bare) {
    return cleanName;
  }
  const cleanEn = (enName ?? '').trim();
  const upperEn = cleanEn.toUpperCase();
  if (cleanEn && upperEn !== sym && upperEn !== bare) {
    return cleanEn;
  }
  return '';
}
