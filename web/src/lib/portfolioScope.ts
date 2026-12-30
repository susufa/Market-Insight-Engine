import type { PortfolioAccount, PortfolioCurrencyCode, PortfolioPosition } from '../types';

export type PortfolioScopeMode = 'empty' | 'single' | 'aggregate' | 'invalid';

export interface PortfolioScopeState {
  mode: PortfolioScopeMode;
  /** Raw selection value from UI state (`''` means all accounts). */
  selectedAccountId: string;
  /** Concrete account ID when `mode === 'single'`; otherwise `null`. */
  resolvedAccountId: string | null;
  /** Concrete account record when `mode === 'single'`; otherwise `null`. */
  activeAccount: PortfolioAccount | null;
  /** True when user must explicitly pick an account before account-scoped mutations. */
  requiresAccountSelection: boolean;
  /** True only when a single valid account is unambiguously targeted. */
  canMutateAccount: boolean;
}

export function buildPortfolioRequestKey(
  accountId: string | null | undefined,
  currency: PortfolioCurrencyCode | string,
): string {
  const scope = (accountId ?? '').trim() || '__ALL__';
  const cur = (currency || 'CNY').trim().toUpperCase();
  return `${scope}::${cur}`;
}

/**
 * Determine the authoritative account scope without silently falling back to `accounts[0]`
 * when viewing multiple accounts in aggregate mode or when a previously selected account
 * no longer exists.
 */
export function resolvePortfolioScope(
  accounts: readonly PortfolioAccount[],
  selectedAccountId: string,
): PortfolioScopeState {
  const cleanSelected = selectedAccountId.trim();

  if (accounts.length === 0) {
    return {
      mode: 'empty',
      selectedAccountId: cleanSelected,
      resolvedAccountId: null,
      activeAccount: null,
      requiresAccountSelection: false,
      canMutateAccount: false,
    };
  }

  if (cleanSelected) {
    const found = accounts.find((a) => a.account_id === cleanSelected) ?? null;
    if (!found) {
      return {
        mode: 'invalid',
        selectedAccountId: cleanSelected,
        resolvedAccountId: null,
        activeAccount: null,
        requiresAccountSelection: true,
        canMutateAccount: false,
      };
    }
    return {
      mode: 'single',
      selectedAccountId: cleanSelected,
      resolvedAccountId: found.account_id,
      activeAccount: found,
      requiresAccountSelection: false,
      canMutateAccount: true,
    };
  }

  if (accounts.length === 1) {
    const sole = accounts[0];
    return {
      mode: 'single',
      selectedAccountId: '',
      resolvedAccountId: sole.account_id,
      activeAccount: sole,
      requiresAccountSelection: false,
      canMutateAccount: true,
    };
  }

  return {
    mode: 'aggregate',
    selectedAccountId: '',
    resolvedAccountId: null,
    activeAccount: null,
    requiresAccountSelection: true,
    canMutateAccount: false,
  };
}

/**
 * Resolve the concrete owning account ID for a position row.
 * Never infers `accounts[0]` in multi-account aggregate mode.
 */
export function resolvePositionAccountId(
  pos: Pick<PortfolioPosition, 'account_id'>,
  scope: PortfolioScopeState,
): string {
  const explicit = (pos.account_id ?? '').trim();
  if (explicit) return explicit;
  return scope.activeAccount?.account_id ?? '';
}

export function resolveAccountDisplayLabel(
  account: Pick<PortfolioAccount, 'name' | 'base_currency'> | null | undefined,
): string {
  if (!account) return '';
  return `${account.name} (${account.base_currency})`;
}

export function isSnapshotAligned(
  snapshotKey: string | null | undefined,
  currentKey: string,
): boolean {
  return Boolean(snapshotKey) && snapshotKey === currentKey;
}
