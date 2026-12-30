import { useCallback, useEffect, useRef, useState } from 'react';
import { fetchUnifiedJobs, subscribeUnifiedJobsEvents, type UnifiedJobsSnapshot } from '../api/jobs';
import type { AcquisitionTaskEventSnapshot } from '../types';

export type JobsStreamState = 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error';
export type CloseReadinessState = 'idle' | 'busy' | 'unknown';

function computeSnapshotActiveTotal(snap: UnifiedJobsSnapshot): number | null {
  const counts = snap.active_counts;
  const hasCountObj =
    counts !== null &&
    counts !== undefined &&
    typeof counts === 'object' &&
    (typeof counts.acquisition === 'number' ||
      typeof counts.training === 'number' ||
      typeof counts.prediction === 'number');
  const hasTotal = typeof snap.active_count === 'number' && Number.isFinite(snap.active_count);
  if (!hasTotal && !hasCountObj) return null;
  const partsSum =
    (typeof counts?.acquisition === 'number' ? counts.acquisition : 0) +
    (typeof counts?.training === 'number' ? counts.training : 0) +
    (typeof counts?.prediction === 'number' ? counts.prediction : 0);
  return Math.max(hasTotal ? snap.active_count : 0, partsSum);
}

export function useUnifiedJobs(options: {
  activeTaskSnap: AcquisitionTaskEventSnapshot | null;
  realRunningCount: number;
  onServerRestart?: () => void;
}) {
  const { activeTaskSnap, realRunningCount, onServerRestart } = options;
  const [unifiedJobsSnap, setUnifiedJobsSnap] = useState<UnifiedJobsSnapshot | null>(null);
  const [unifiedExtraActive, setUnifiedExtraActive] = useState(0);
  const [jobsStreamState, setJobsStreamState] = useState<JobsStreamState>('connecting');
  const [lastJobsConfirmedAt, setLastJobsConfirmedAt] = useState<string | null>(null);
  const lastInstanceIdRef = useRef<string | null>(null);
  const instanceEpochRef = useRef(0);
  const lastConfirmedMonoRef = useRef<number>(0);
  const mountedRef = useRef(true);
  const onRestartRef = useRef(onServerRestart);
  onRestartRef.current = onServerRestart;

  const applyAuthoritativeSnapshot = useCallback((snap: UnifiedJobsSnapshot) => {
    const nextInst = snap.instance_id ?? '';
    const restarted =
      Boolean(nextInst) &&
      Boolean(lastInstanceIdRef.current) &&
      nextInst !== lastInstanceIdRef.current;

    if (restarted) {
      instanceEpochRef.current += 1;
      lastInstanceIdRef.current = nextInst;
      lastConfirmedMonoRef.current = 0;
      setUnifiedJobsSnap(null);
      setUnifiedExtraActive(0);
      setLastJobsConfirmedAt(null);
      onRestartRef.current?.();
      const refreshEpoch = instanceEpochRef.current;
      void fetchUnifiedJobs(20)
        .then((fresh) => {
          if (!mountedRef.current || refreshEpoch !== instanceEpochRef.current) return;
          if (fresh.instance_id && fresh.instance_id !== nextInst) return;
          setUnifiedJobsSnap(fresh);
          setUnifiedExtraActive(
            (fresh.active_counts?.training ?? 0) + (fresh.active_counts?.prediction ?? 0),
          );
          setLastJobsConfirmedAt(fresh.ts || new Date().toISOString());
          lastConfirmedMonoRef.current = Date.now();
        })
        .catch(() => { /* keep awaiting next SSE snapshot */ });
      return;
    }

    if (nextInst) lastInstanceIdRef.current = nextInst;
    setUnifiedJobsSnap(snap);
    setUnifiedExtraActive(
      (snap.active_counts?.training ?? 0) + (snap.active_counts?.prediction ?? 0),
    );
    setLastJobsConfirmedAt(snap.ts || new Date().toISOString());
    lastConfirmedMonoRef.current = Date.now();
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    const unsubscribe = subscribeUnifiedJobsEvents(
      applyAuthoritativeSnapshot,
      undefined,
      20,
      setJobsStreamState,
    );
    return () => {
      mountedRef.current = false;
      unsubscribe();
    };
  }, [applyAuthoritativeSnapshot]);

  const activeTaskIsRunning =
    activeTaskSnap !== null &&
    (activeTaskSnap.status === 'PENDING' || activeTaskSnap.status === 'RUNNING');

  const snapshotTotal = unifiedJobsSnap !== null ? computeSnapshotActiveTotal(unifiedJobsSnap) : null;
  const activeCountAuthoritative = snapshotTotal !== null;

  const activeTaskCount =
    snapshotTotal !== null
      ? snapshotTotal
      : (realRunningCount > 0 ? realRunningCount : activeTaskIsRunning ? 1 : 0) +
        unifiedExtraActive;

  const confirmActiveBeforeClose = useCallback(async (): Promise<CloseReadinessState> => {
    if (activeTaskCount > 0) return 'busy';
    const isStale =
      snapshotTotal === null ||
      jobsStreamState !== 'live' ||
      Date.now() - lastConfirmedMonoRef.current > 10_000;
    if (!isStale) return 'idle';

    const requestEpoch = instanceEpochRef.current;
    try {
      const fresh = await fetchUnifiedJobs(20);
      if (!mountedRef.current) return 'unknown';
      if (requestEpoch !== instanceEpochRef.current) return 'unknown';
      const freshTotal = computeSnapshotActiveTotal(fresh);
      if (freshTotal === null) return 'unknown';
      if (
        fresh.instance_id &&
        lastInstanceIdRef.current &&
        fresh.instance_id !== lastInstanceIdRef.current
      ) {
        lastInstanceIdRef.current = fresh.instance_id;
        onRestartRef.current?.();
      } else if (fresh.instance_id) {
        lastInstanceIdRef.current = fresh.instance_id;
      }
      setUnifiedJobsSnap(fresh);
      setUnifiedExtraActive(
        (fresh.active_counts?.training ?? 0) + (fresh.active_counts?.prediction ?? 0),
      );
      setLastJobsConfirmedAt(fresh.ts || new Date().toISOString());
      lastConfirmedMonoRef.current = Date.now();
      return freshTotal > 0 ? 'busy' : 'idle';
    } catch {
      return 'unknown';
    }
  }, [activeTaskCount, jobsStreamState, snapshotTotal]);

  return {
    unifiedJobsSnap,
    unifiedExtraActive,
    jobsStreamState,
    lastJobsConfirmedAt,
    activeTaskCount,
    activeCountAuthoritative,
    confirmActiveBeforeClose,
  };
}
