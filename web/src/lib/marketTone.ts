/**
 * Single-mapping market direction helpers (`UI04`).
 *
 * Business logic ONLY maps numbers to semantic direction (`up` | `down` | `flat` | `unavailable`).
 * Appearance (CN red-up/green-down, INTL green-up/red-down, CVD blue-up/orange-down, dark/light)
 * is resolved SOLELY by CSS variables (`--up`, `--down`) under `:root[data-color-scheme=...]`.
 * Components must NEVER invert classes or color variables a second time for `INTL`.
 */
export type MarketDirection = 'up' | 'down' | 'flat' | 'unavailable';
export type MarketToneClass = 'up' | 'down' | 'flat';

const ZERO_EPSILON = 1e-9;

export function resolveMarketDirection(
  raw: string | number | null | undefined,
): MarketDirection {
  if (raw === null || raw === undefined) return 'unavailable';
  if (typeof raw === 'string' && raw.trim() === '') return 'unavailable';
  const num = typeof raw === 'number' ? raw : Number(raw);
  if (!Number.isFinite(num)) return 'unavailable';
  if (Math.abs(num) < ZERO_EPSILON) return 'flat';
  return num > 0 ? 'up' : 'down';
}

export function resolveMarketToneClass(
  raw: string | number | null | undefined,
): MarketToneClass {
  const dir = resolveMarketDirection(raw);
  if (dir === 'up' || dir === 'down') return dir;
  return 'flat';
}

export function resolveMarketDeltaClass(
  raw: string | number | null | undefined,
): 'delta--up' | 'delta--down' | 'delta--flat' {
  const tone = resolveMarketToneClass(raw);
  if (tone === 'up') return 'delta--up';
  if (tone === 'down') return 'delta--down';
  return 'delta--flat';
}

export function resolveMarketArrow(
  raw: string | number | null | undefined,
): '▲' | '▼' | '—' {
  const dir = resolveMarketDirection(raw);
  if (dir === 'up') return '▲';
  if (dir === 'down') return '▼';
  return '—';
}

export function resolveMarketColorVar(
  raw: string | number | null | undefined,
): 'var(--up)' | 'var(--down)' | 'var(--line-strong)' {
  const dir = resolveMarketDirection(raw);
  if (dir === 'up') return 'var(--up)';
  if (dir === 'down') return 'var(--down)';
  return 'var(--line-strong)';
}
