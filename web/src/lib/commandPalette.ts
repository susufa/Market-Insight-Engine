import type { OnlineSecurityCandidate, Security } from '../types';

export type CommandPaletteOptionKind =
  | 'direct'
  | 'command'
  | 'recent'
  | 'watchlist'
  | 'security'
  | 'online'
  | 'online-candidate';

export interface CommandPaletteActionDef {
  id: string;
  label: string;
  keys?: string;
  disabled?: boolean;
  run: () => boolean | void;
}

export interface CommandPaletteOption {
  key: string;
  kind: CommandPaletteOptionKind;
  id: string;
  label: string;
  disabled?: boolean;
  symbol?: string;
  security?: Security;
  command?: CommandPaletteActionDef;
  onlineQuery?: string;
  candidate?: OnlineSecurityCandidate;
}

export interface BuildCommandPaletteOptionsInput {
  term: string;
  directSymbol: string | null;
  commands: CommandPaletteActionDef[];
  results: Security[];
  recentEntries: Security[];
  watchlistEntries: Security[];
  onlineLoading: boolean;
  onlineResults: OnlineSecurityCandidate[] | null;
  onlineBusySymbol: string | null;
  onlineTriggerLabel: string;
}

export const COMMAND_PALETTE_LISTBOX_ID = 'topbar-search-listbox';

export function getCommandPaletteOptionDomId(key: string): string {
  return `topbar-opt-${key.replace(/[^a-zA-Z0-9_-]/g, '_')}`;
}

export function buildCommandPaletteOptions(
  input: BuildCommandPaletteOptionsInput,
): CommandPaletteOption[] {
  const {
    term,
    directSymbol,
    commands,
    results,
    recentEntries,
    watchlistEntries,
    onlineLoading,
    onlineResults,
    onlineBusySymbol,
    onlineTriggerLabel,
  } = input;

  const trimmed = term.trim();
  const cmdTerm = trimmed.toLowerCase();
  const options: CommandPaletteOption[] = [];
  const seenKeys = new Set<string>();

  const pushUnique = (opt: CommandPaletteOption) => {
    if (seenKeys.has(opt.key)) return;
    seenKeys.add(opt.key);
    options.push(opt);
  };

  if (directSymbol && !results.some((item) => item.symbol === directSymbol)) {
    pushUnique({
      key: `direct:${directSymbol}`,
      kind: 'direct',
      id: directSymbol,
      label: directSymbol,
      symbol: directSymbol,
    });
  }

  const visibleCmds = cmdTerm
    ? commands.filter(
        (c) =>
          c.label.toLowerCase().includes(cmdTerm) ||
          (c.keys ?? '').toLowerCase().includes(cmdTerm),
      )
    : commands.slice(0, 6);

  for (const cmd of visibleCmds) {
    pushUnique({
      key: `command:${cmd.id}`,
      kind: 'command',
      id: cmd.id,
      label: cmd.label,
      disabled: cmd.disabled,
      command: cmd,
    });
  }

  if (!trimmed && (recentEntries.length > 0 || watchlistEntries.length > 0)) {
    for (const item of recentEntries) {
      pushUnique({
        key: `recent:${item.symbol}`,
        kind: 'recent',
        id: item.symbol,
        label: item.symbol,
        symbol: item.symbol,
        security: item,
      });
    }
    for (const item of watchlistEntries) {
      pushUnique({
        key: `watchlist:${item.symbol}`,
        kind: 'watchlist',
        id: item.symbol,
        label: item.symbol,
        symbol: item.symbol,
        security: item,
      });
    }
  } else {
    for (const item of results) {
      pushUnique({
        key: `security:${item.symbol}`,
        kind: 'security',
        id: item.symbol,
        label: item.symbol,
        symbol: item.symbol,
        security: item,
      });
    }
  }

  const showOnlineSection =
    trimmed.length >= 2 &&
    !results.some((item) => item.symbol.toUpperCase() === trimmed.toUpperCase());

  if (showOnlineSection) {
    pushUnique({
      key: `online:${trimmed.toLowerCase()}`,
      kind: 'online',
      id: trimmed,
      label: onlineTriggerLabel,
      disabled: onlineLoading,
      onlineQuery: trimmed,
    });
    if (onlineResults) {
      for (const cand of onlineResults) {
        pushUnique({
          key: `online-candidate:${cand.symbol}`,
          kind: 'online-candidate',
          id: cand.symbol,
          label: `${cand.symbol} ${cand.name}`,
          disabled: onlineBusySymbol === cand.symbol,
          symbol: cand.symbol,
          candidate: cand,
        });
      }
    }
  }

  return options;
}

export function findFirstEnabledOptionIndex(options: CommandPaletteOption[]): number {
  const idx = options.findIndex((opt) => !opt.disabled);
  return idx >= 0 ? idx : -1;
}

export function findNextEnabledOptionIndex(
  options: CommandPaletteOption[],
  currentIndex: number,
  direction: 1 | -1,
): number {
  if (options.length === 0) return -1;
  let idx = currentIndex;
  if (idx < 0 || idx >= options.length) {
    return direction === 1
      ? findFirstEnabledOptionIndex(options)
      : findLastEnabledOptionIndex(options);
  }
  for (let step = 1; step <= options.length; step += 1) {
    const candidate = idx + direction * step;
    if (candidate < 0 || candidate >= options.length) break;
    if (!options[candidate].disabled) return candidate;
  }
  return options[idx] && !options[idx].disabled ? idx : findFirstEnabledOptionIndex(options);
}

function findLastEnabledOptionIndex(options: CommandPaletteOption[]): number {
  for (let i = options.length - 1; i >= 0; i -= 1) {
    if (!options[i].disabled) return i;
  }
  return -1;
}

export function resolveValidActiveOptionIndex(
  options: CommandPaletteOption[],
  currentIndex: number,
): number {
  if (
    currentIndex >= 0 &&
    currentIndex < options.length &&
    !options[currentIndex].disabled
  ) {
    return currentIndex;
  }
  return findFirstEnabledOptionIndex(options);
}

export function isImeComposingEvent(event: {
  nativeEvent?: { isComposing?: boolean };
  isComposing?: boolean;
  keyCode?: number;
}): boolean {
  return Boolean(
    event.nativeEvent?.isComposing || event.isComposing || event.keyCode === 229,
  );
}
