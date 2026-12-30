export type CleanupFn = () => void;

export type HookEffectTiming = 'eager' | 'deferred';

export interface HookRuntimeOptions {
  /**
   * 'eager': record prevDeps when useEffect is called.
   * 'deferred': record prevDeps when flushEffects executes the effect.
   */
  effectTiming?: HookEffectTiming;
}

export interface ReactElementLike {
  type: unknown;
  props: Record<string, unknown>;
}

export function depsChanged(prev?: unknown[], next?: unknown[]): boolean {
  if (prev === undefined || next === undefined) return true;
  if (prev.length !== next.length) return true;
  return next.some((d, i) => !Object.is(d, prev[i]));
}

export async function flushMicrotasks(ticks = 3): Promise<void> {
  for (let i = 0; i < ticks; i += 1) {
    await Promise.resolve();
  }
}

export function createMemoryStorage(initial: Record<string, string> = {}): Storage {
  const store = new Map<string, string>(Object.entries(initial));
  return {
    get length() {
      return store.size;
    },
    clear: () => store.clear(),
    getItem: (key: string) => (store.has(key) ? (store.get(key) ?? null) : null),
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    removeItem: (key: string) => {
      store.delete(key);
    },
    setItem: (key: string, value: string) => {
      store.set(key, String(value));
    },
  };
}

export function findElements<T = ReactElementLike>(
  node: unknown,
  predicate: (el: T) => boolean,
  expand?: (el: T) => unknown,
  acc: T[] = [],
): T[] {
  if (!node || typeof node !== 'object') return acc;
  if (Array.isArray(node)) {
    for (const child of node) findElements(child, predicate, expand, acc);
    return acc;
  }
  const el = node as ReactElementLike;
  if (el.props && typeof el.props === 'object') {
    const typed = el as unknown as T;
    if (predicate(typed)) acc.push(typed);
    const expanded = expand?.(typed);
    if (expanded !== undefined) findElements(expanded, predicate, expand, acc);
    if (el.props.children !== undefined) findElements(el.props.children, predicate, expand, acc);
  }
  return acc;
}

export function maybeFindByTestId<T extends ReactElementLike = ReactElementLike>(
  tree: unknown,
  testId: string,
): T | undefined {
  return findElements<T>(tree, (el) => el.props['data-testid'] === testId)[0];
}

export function findByTestId<T extends ReactElementLike = ReactElementLike>(
  tree: unknown,
  testId: string,
): T {
  const found = maybeFindByTestId<T>(tree, testId);
  if (!found) {
    throw new Error(`Missing data-testid="${testId}"`);
  }
  return found;
}

export function createHookRuntime(options: HookRuntimeOptions = {}) {
  const effectTiming: HookEffectTiming = options.effectTiming ?? 'deferred';

  let states: unknown[] = [];
  let refs: Array<{ current: unknown }> = [];
  let callbacks: Array<{ deps?: unknown[]; fn: unknown }> = [];
  let memos: Array<{ deps?: unknown[]; value: unknown }> = [];
  let effectCleanups: Array<CleanupFn | undefined> = [];
  let pendingEffects: Array<{ index: number; deps?: unknown[]; create: () => void | CleanupFn }> = [];
  let prevDeps: Array<unknown[] | undefined> = [];

  let cursorState = 0;
  let cursorRef = 0;
  let cursorCallback = 0;
  let cursorMemo = 0;
  let cursorEffect = 0;

  const beginRender = (clearPending = false) => {
    cursorState = 0;
    cursorRef = 0;
    cursorCallback = 0;
    cursorMemo = 0;
    cursorEffect = 0;
    if (clearPending) pendingEffects = [];
  };

  const flushEffects = () => {
    const queue = pendingEffects.splice(0, pendingEffects.length);
    for (const eff of queue) {
      const oldCleanup = effectCleanups[eff.index];
      effectCleanups[eff.index] = undefined;
      oldCleanup?.();
      prevDeps[eff.index] = eff.deps;
      const nextCleanup = eff.create();
      effectCleanups[eff.index] = typeof nextCleanup === 'function' ? nextCleanup : undefined;
    }
  };

  const render = <T,>(fn: () => T, renderOpts?: { clearPending?: boolean }): T => {
    beginRender(renderOpts?.clearPending);
    const result = fn();
    flushEffects();
    return result;
  };

  const runEffectCleanup = (index: number) => {
    const cleanup = effectCleanups[index];
    effectCleanups[index] = undefined;
    cleanup?.();
  };

  const reset = () => {
    const cleanups = effectCleanups;
    effectCleanups = [];
    for (const cleanup of cleanups) {
      cleanup?.();
    }
    states = [];
    refs = [];
    callbacks = [];
    memos = [];
    pendingEffects = [];
    prevDeps = [];
    beginRender(false);
  };

  const useReducer = <S, A>(
    reducer: (state: S, action: A) => S,
    initialArg: S,
    init?: (arg: S) => S,
  ) => {
    const idx = cursorState++;
    if (!(idx in states)) {
      states[idx] = init ? init(initialArg) : initialArg;
    }
    const dispatch = (action: A) => {
      states[idx] = reducer(states[idx] as S, action);
    };
    return [states[idx] as S, dispatch] as const;
  };

  const hooks = {
    useState: <T,>(initial: T | (() => T)) => {
      const idx = cursorState++;
      if (!(idx in states)) {
        states[idx] = typeof initial === 'function' ? (initial as () => T)() : initial;
      }
      const setter = (next: T | ((prev: T) => T)) => {
        const cur = states[idx] as T;
        states[idx] = typeof next === 'function' ? (next as (prev: T) => T)(cur) : next;
      };
      return [states[idx] as T, setter] as const;
    },
    useRef: <T,>(initial: T) => {
      const idx = cursorRef++;
      if (!(idx in refs)) {
        refs[idx] = { current: initial };
      }
      return refs[idx] as { current: T };
    },
    useCallback: <T extends (...args: never[]) => unknown>(fn: T, deps?: unknown[]) => {
      const idx = cursorCallback++;
      const prev = callbacks[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        callbacks[idx] = { deps, fn };
      }
      return callbacks[idx].fn as T;
    },
    useMemo: <T,>(factory: () => T, deps?: unknown[]) => {
      const idx = cursorMemo++;
      const prev = memos[idx];
      if (!prev || depsChanged(prev.deps, deps)) {
        memos[idx] = { deps, value: factory() };
      }
      return memos[idx].value as T;
    },
    useEffect: (create: () => void | CleanupFn, deps?: unknown[]) => {
      const idx = cursorEffect++;
      if (effectTiming === 'eager') {
        if (depsChanged(prevDeps[idx], deps)) {
          prevDeps[idx] = deps;
          pendingEffects.push({ index: idx, deps, create });
        }
      } else if (!(idx in prevDeps) || depsChanged(prevDeps[idx], deps)) {
        pendingEffects.push({ index: idx, deps, create });
      }
    },
  };

  return { beginRender, flushEffects, render, reset, runEffectCleanup, hooks, useReducer };
}

export type HookRuntimeInstance = ReturnType<typeof createHookRuntime>;
