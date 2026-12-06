import type { ListingRegion } from '../types';

export interface ListingRegionMeta {
  id: ListingRegion;
  liveSupported: boolean;
  exchangeTag: string;
  timezone: string;
  currency: string;
}

export const LISTING_REGIONS: readonly ListingRegionMeta[] = [
  { id: 'CN', liveSupported: true, exchangeTag: 'SSE · SZSE · BSE (.SH/.SZ/.BJ)', timezone: 'Asia/Shanghai', currency: 'CNY' },
  { id: 'HK', liveSupported: true, exchangeTag: 'HKEX (.HK)', timezone: 'Asia/Hong_Kong', currency: 'HKD' },
  { id: 'TW', liveSupported: true, exchangeTag: 'TWSE · TPEx (.TW/.TWO)', timezone: 'Asia/Taipei', currency: 'TWD' },
  { id: 'JP', liveSupported: true, exchangeTag: 'TSE (.T)', timezone: 'Asia/Tokyo', currency: 'JPY' },
  { id: 'KR', liveSupported: true, exchangeTag: 'KRX (.KS/.KQ)', timezone: 'Asia/Seoul', currency: 'KRW' },
  { id: 'US', liveSupported: true, exchangeTag: 'NYSE · NASDAQ (.US)', timezone: 'America/New_York', currency: 'USD' },
];

const SUFFIX_REGION_MAP: Record<string, ListingRegion> = {
  SH: 'CN',
  SZ: 'CN',
  BJ: 'CN',
  HK: 'HK',
  TW: 'TW',
  TWO: 'TW',
  T: 'JP',
  JP: 'JP',
  KS: 'KR',
  KQ: 'KR',
  KR: 'KR',
  US: 'US',
  NASDAQ: 'US',
  NYSE: 'US',
  N: 'US',
  O: 'US',
};

const VALID_REGIONS = new Set<ListingRegion>(['CN', 'HK', 'TW', 'JP', 'KR', 'US']);

/**
 * Classify a security strictly by its actual listing exchange suffix
 * (e.g. US-listed Chinese ADRs like BABA.US / PDD.US always classify as US).
 */
export function classifyListingRegion(
  symbol: string,
  market?: string | null,
  backendRegion?: string | null,
): ListingRegion {
  const reg = (backendRegion || '').trim().toUpperCase() as ListingRegion;
  if (VALID_REGIONS.has(reg)) return reg;
  const upper = (symbol || '').trim().toUpperCase();
  const dotIdx = upper.lastIndexOf('.');
  if (dotIdx !== -1 && dotIdx < upper.length - 1) {
    const suffix = upper.slice(dotIdx + 1);
    const mapped = SUFFIX_REGION_MAP[suffix];
    if (mapped) return mapped;
  }
  const m = (market || '').trim().toUpperCase();
  if (m === 'US') return 'US';
  if (m === 'CN_HK') return 'HK';
  if (m === 'TW' || m === 'JP' || m === 'KR') return m;
  return 'CN';
}

export function isLiveRegion(region: ListingRegion): boolean {
  return VALID_REGIONS.has(region);
}

export function getRegionMeta(region: ListingRegion): ListingRegionMeta {
  return LISTING_REGIONS.find((r) => r.id === region) ?? LISTING_REGIONS[0];
}
