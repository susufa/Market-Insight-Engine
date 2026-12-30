import { describe, expect, it, vi } from 'vitest';
import {
  createHookRuntime,
  createMemoryStorage,
  findByTestId,
  findElements,
  maybeFindByTestId,
} from '../../test-utils/hookRuntime';

describe('hookRuntime test utility (C03)', () => {
  it('isolates state, refs, effects, and cleanups between separate instances', () => {
    const a = createHookRuntime();
    const b = createHookRuntime();
    const cleanupA = vi.fn();
    const cleanupB = vi.fn();

    a.render(() => {
      const [count, setCount] = a.hooks.useState(1);
      const ref = a.hooks.useRef('A');
      a.hooks.useEffect(() => cleanupA, [count]);
      setCount(10);
      ref.current = 'A2';
    });

    b.render(() => {
      const [count] = b.hooks.useState(99);
      const ref = b.hooks.useRef('B');
      b.hooks.useEffect(() => cleanupB, [count]);
      expect(count).toBe(99);
      expect(ref.current).toBe('B');
    });

    a.reset();
    expect(cleanupA).toHaveBeenCalledTimes(1);
    expect(cleanupB).not.toHaveBeenCalled();

    // Second reset must not invoke cleanup a second time
    a.reset();
    expect(cleanupA).toHaveBeenCalledTimes(1);
    b.reset();
    expect(cleanupB).toHaveBeenCalledTimes(1);
  });

  it('skips effect when deps are unchanged and cleans up previous effect before re-running', () => {
    const rt = createHookRuntime({ effectTiming: 'deferred' });
    const events: string[] = [];

    const run = (dep: number) =>
      rt.render(() => {
        rt.hooks.useEffect(() => {
          events.push(`setup:${dep}`);
          return () => events.push(`cleanup:${dep}`);
        }, [dep]);
      });

    run(1);
    run(1);
    expect(events).toEqual(['setup:1']);

    run(2);
    expect(events).toEqual(['setup:1', 'cleanup:1', 'setup:2']);

    rt.reset();
    expect(events).toEqual(['setup:1', 'cleanup:1', 'setup:2', 'cleanup:2']);
  });

  it('preserves eager vs deferred prevDeps timing', () => {
    const eager = createHookRuntime({ effectTiming: 'eager' });
    const deferred = createHookRuntime({ effectTiming: 'deferred' });
    const eagerFn = vi.fn();
    const deferredFn = vi.fn();

    // Render without flushing effects
    eager.beginRender();
    eager.hooks.useEffect(eagerFn, [1]);
    deferred.beginRender();
    deferred.hooks.useEffect(deferredFn, [1]);

    // Eager already recorded [1], so a second unflushed render with [1] does not re-queue
    eager.beginRender(true);
    eager.hooks.useEffect(eagerFn, [1]);
    eager.flushEffects();
    expect(eagerFn).toHaveBeenCalledTimes(0);

    // Deferred did not record [1] until flush, so it still runs once flushed
    deferred.beginRender();
    deferred.hooks.useEffect(deferredFn, [1]);
    deferred.flushEffects();
    expect(deferredFn).toHaveBeenCalledTimes(2);
  });

  it('provides element lookup and in-memory storage helpers', () => {
    const tree = {
      type: 'div',
      props: {
        children: [
          { type: 'span', props: { 'data-testid': 'a', children: 'ok' } },
          { type: 'button', props: { 'data-testid': 'b', children: 'go' } },
        ],
      },
    };
    expect(findElements(tree, (el) => el.type === 'span')).toHaveLength(1);
    expect(findByTestId(tree, 'b').props.children).toBe('go');
    expect(maybeFindByTestId(tree, 'missing')).toBeUndefined();
    expect(() => findByTestId(tree, 'missing')).toThrow('Missing data-testid="missing"');

    const storage = createMemoryStorage({ k: 'v' });
    expect(storage.getItem('k')).toBe('v');
    storage.setItem('k2', 'v2');
    expect(storage.length).toBe(2);
    storage.removeItem('k');
    expect(storage.getItem('k')).toBeNull();
    storage.clear();
    expect(storage.length).toBe(0);
  });
});
