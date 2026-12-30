import type { ListingRegion } from '../types';
import { classifyListingRegion, getRegionMeta } from './listingRegion';

export interface MarketFreshnessResult {
  region: ListingRegion;
  exchangeTz: string;
  marketStatus: 'trading' | 'closed';
  localTimeText: string;
  latestBarDate: string | null;
  expectedLatestDate: string;
  isStale: boolean;
}

interface SessionWindow {
  openMin: number;
  closeMin: number;
  sessions: Array<[number, number]>;
}

const REGION_SESSIONS: Record<ListingRegion, SessionWindow> = {
  CN: {
    openMin: 9 * 60 + 30,
    closeMin: 15 * 60,
    sessions: [
      [9 * 60 + 30, 11 * 60 + 30],
      [13 * 60, 15 * 60],
    ],
  },
  HK: {
    openMin: 9 * 60 + 30,
    closeMin: 16 * 60,
    sessions: [
      [9 * 60 + 30, 12 * 60],
      [13 * 60, 16 * 60],
    ],
  },
  TW: {
    openMin: 9 * 60,
    closeMin: 13 * 60 + 30,
    sessions: [[9 * 60, 13 * 60 + 30]],
  },
  JP: {
    openMin: 9 * 60,
    closeMin: 15 * 60,
    sessions: [
      [9 * 60, 11 * 60 + 30],
      [12 * 60 + 30, 15 * 60],
    ],
  },
  KR: {
    openMin: 9 * 60,
    closeMin: 15 * 60 + 30,
    sessions: [[9 * 60, 15 * 60 + 30]],
  },
  US: {
    openMin: 9 * 60 + 30,
    closeMin: 16 * 60,
    sessions: [[9 * 60 + 30, 16 * 60]],
  },
};

function getZonedClockParts(date: Date, timeZone: string): {
  year: number;
  month: number;
  day: number;
  hour: number;
  minute: number;
  weekdayIdx: number;
  tzShort: string;
} {
  const parts = new Intl.DateTimeFormat('en-US', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    weekday: 'short',
    hour12: false,
  }).formatToParts(date);

  const byType: Record<string, string> = {};
  for (const p of parts) {
    byType[p.type] = p.value;
  }

  const wdMap: Record<string, number> = {
    Sun: 0,
    Mon: 1,
    Tue: 2,
    Wed: 3,
    Thu: 4,
    Fri: 5,
    Sat: 6,
  };

  let hourNum = Number.parseInt(byType.hour || '0', 10);
  if (hourNum === 24) hourNum = 0;

  const tzShortMap: Record<string, string> = {
    'Asia/Shanghai': 'CST',
    'Asia/Hong_Kong': 'HKT',
    'Asia/Taipei': 'TST',
    'Asia/Tokyo': 'JST',
    'Asia/Seoul': 'KST',
    'America/New_York': 'ET',
  };

  return {
    year: Number.parseInt(byType.year || '2026', 10),
    month: Number.parseInt(byType.month || '1', 10),
    day: Number.parseInt(byType.day || '1', 10),
    hour: hourNum,
    minute: Number.parseInt(byType.minute || '0', 10),
    weekdayIdx: wdMap[byType.weekday || 'Mon'] ?? 1,
    tzShort: tzShortMap[timeZone] || timeZone.split('/').pop() || 'UTC',
  };
}

function stepBackWeekday(year: number, month: number, day: number, weekdayIdx: number): string {
  const utcMid = new Date(Date.UTC(year, month - 1, day));
  let wd = weekdayIdx;
  if (wd === 6) {
    utcMid.setUTCDate(utcMid.getUTCDate() - 1);
  } else if (wd === 0) {
    utcMid.setUTCDate(utcMid.getUTCDate() - 2);
  } else {
    // Move to previous weekday (Mon -> Fri = -3 days, else -1 day)
    utcMid.setUTCDate(utcMid.getUTCDate() - (wd === 1 ? 3 : 1));
    wd = utcMid.getUTCDay();
    if (wd === 6) utcMid.setUTCDate(utcMid.getUTCDate() - 1);
    if (wd === 0) utcMid.setUTCDate(utcMid.getUTCDate() - 2);
  }
  const y = utcMid.getUTCFullYear();
  const m = String(utcMid.getUTCMonth() + 1).padStart(2, '0');
  const d = String(utcMid.getUTCDate()).padStart(2, '0');
  return `${y}-${m}-${d}`;
}

function formatYmd(year: number, month: number, day: number): string {
  return `${year}-${String(month).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

export function extractLatestBarYmd(
  latestBarTs: string | null | undefined,
  exchangeTz: string,
): string | null {
  if (!latestBarTs) return null;
  const trimmed = String(latestBarTs).trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(trimmed)) {
    return trimmed;
  }
  const parsed = new Date(trimmed);
  if (Number.isNaN(parsed.getTime())) {
    const m = /^(\d{4}-\d{2}-\d{2})/.exec(trimmed);
    return m ? m[1] : null;
  }
  const parts = getZonedClockParts(parsed, exchangeTz);
  return formatYmd(parts.year, parts.month, parts.day);
}

/**
 * Evaluate exchange-local market status (`trading` / `closed`) and weekend-aware
 * daily bar freshness (`C12`) without requiring extra backend round-trips.
 */
export function evaluateMarketFreshness(opts: {
  symbol: string;
  market?: string | null;
  region?: string | null;
  exchangeTz?: string;
  latestBarTs?: string | null;
  hasBars?: boolean;
  now?: Date;
}): MarketFreshnessResult {
  const region = classifyListingRegion(opts.symbol, opts.market, opts.region);
  const meta = getRegionMeta(region);
  const effTz = opts.exchangeTz || meta.timezone;
  const now = opts.now ?? new Date();
  const clock = getZonedClockParts(now, effTz);
  const session = REGION_SESSIONS[region] ?? REGION_SESSIONS.CN;
  const minsOfDay = clock.hour * 60 + clock.minute;

  const isWeekday = clock.weekdayIdx >= 1 && clock.weekdayIdx <= 5;
  const inTradingSession =
    isWeekday && session.sessions.some(([lo, hi]) => minsOfDay >= lo && minsOfDay < hi);
  const marketStatus: 'trading' | 'closed' = inTradingSession ? 'trading' : 'closed';

  let expectedLatestDate: string;
  if (isWeekday && minsOfDay >= session.closeMin + 30) {
    expectedLatestDate = formatYmd(clock.year, clock.month, clock.day);
  } else if (isWeekday) {
    expectedLatestDate = stepBackWeekday(clock.year, clock.month, clock.day, clock.weekdayIdx);
  } else {
    expectedLatestDate = stepBackWeekday(clock.year, clock.month, clock.day, clock.weekdayIdx);
  }

  const latestBarDate = extractLatestBarYmd(opts.latestBarTs, effTz);
  const hasBars = opts.hasBars ?? Boolean(latestBarDate);
  const isStale = Boolean(hasBars && latestBarDate && latestBarDate < expectedLatestDate);

  const hh = String(clock.hour).padStart(2, '0');
  const mm = String(clock.minute).padStart(2, '0');

  return {
    region,
    exchangeTz: effTz,
    marketStatus,
    localTimeText: `${hh}:${mm} ${clock.tzShort}`,
    latestBarDate,
    expectedLatestDate,
    isStale,
  };
}
