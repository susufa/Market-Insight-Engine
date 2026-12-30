import { useCallback, useReducer } from 'react';

export interface FormDraftState<T> {
  baseline: T;
  draft: T;
  dirty: boolean;
  error: string | null;
}

export type FormDraftAction<T> =
  | { type: 'RESET'; value: T }
  | { type: 'UPDATE'; updater: (prev: T) => T }
  | { type: 'PATCH'; partial: Partial<T> }
  | { type: 'COMMIT'; value?: T }
  | { type: 'SET_ERROR'; error: string | null };

export function createFormDraftReducer<T>(isEqual: (a: T, b: T) => boolean = defaultEquals) {
  return (state: FormDraftState<T>, action: FormDraftAction<T>): FormDraftState<T> => {
    switch (action.type) {
      case 'RESET':
        return { baseline: action.value, draft: action.value, dirty: false, error: null };
      case 'UPDATE': {
        const next = action.updater(state.draft);
        return { ...state, draft: next, dirty: !isEqual(next, state.baseline), error: null };
      }
      case 'PATCH': {
        const next = { ...state.draft, ...action.partial };
        return { ...state, draft: next, dirty: !isEqual(next, state.baseline), error: null };
      }
      case 'COMMIT': {
        const committed = action.value !== undefined ? action.value : state.draft;
        return { baseline: committed, draft: committed, dirty: false, error: null };
      }
      case 'SET_ERROR':
        return { ...state, error: action.error };
      default:
        return state;
    }
  };
}

function defaultEquals<T>(a: T, b: T): boolean {
  if (Object.is(a, b)) return true;
  try {
    return JSON.stringify(a) === JSON.stringify(b);
  } catch {
    return false;
  }
}

/**
 * Shared draft state reducer for multi-field configuration & entry forms.
 * Tracks baseline vs. draft equality, dirty state, reset, commit, and error feedback.
 */
export function useFormDraft<T>(
  initialValue: T,
  isEqual: (a: T, b: T) => boolean = defaultEquals,
) {
  const [state, dispatch] = useReducer(createFormDraftReducer<T>(isEqual), initialValue, (v) => ({
    baseline: v,
    draft: v,
    dirty: false,
    error: null,
  }));

  const reset = useCallback((value: T) => dispatch({ type: 'RESET', value }), []);
  const update = useCallback(
    (updater: (prev: T) => T) => dispatch({ type: 'UPDATE', updater }),
    [],
  );
  const patch = useCallback(
    (partial: Partial<T>) => dispatch({ type: 'PATCH', partial }),
    [],
  );
  const commit = useCallback((value?: T) => dispatch({ type: 'COMMIT', value }), []);
  const setError = useCallback(
    (error: string | null) => dispatch({ type: 'SET_ERROR', error }),
    [],
  );

  return {
    draft: state.draft,
    baseline: state.baseline,
    dirty: state.dirty,
    error: state.error,
    reset,
    update,
    patch,
    commit,
    setError,
  };
}
