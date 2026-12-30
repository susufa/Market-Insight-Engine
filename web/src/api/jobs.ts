import type {
  AcquisitionTaskRecord,
  MlTrainingTaskRecord,
  PredictionTaskInfo,
} from '../types';
import { apiFetch, createSseSubscription, ML_BASE, PREDICTION_BASE, throwApiError } from './client';

export interface UnifiedJobsSnapshot {
  acquisition: AcquisitionTaskRecord[];
  training: MlTrainingTaskRecord[];
  prediction: PredictionTaskInfo[];
  active_counts: {
    acquisition: number;
    training: number;
    prediction: number;
  };
  active_count: number;
  instance_id?: string;
  version?: number;
  limit?: number;
  ts: string;
}

export async function fetchUnifiedJobs(limit: number = 20): Promise<UnifiedJobsSnapshot> {
  const res = await apiFetch(`/api/v1/jobs?limit=${Math.max(1, Math.min(100, limit))}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function cancelMlBatch(batchId: string): Promise<MlTrainingTaskRecord[]> {
  const res = await apiFetch(`${ML_BASE}/batches/${encodeURIComponent(batchId)}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export function subscribeUnifiedJobsEvents(
  onSnapshot: (snap: UnifiedJobsSnapshot) => void,
  onError?: (err: unknown) => void,
  limit: number = 20,
  onStatus?: (state: 'connecting' | 'live' | 'paused' | 'reconnecting' | 'error') => void,
): () => void {
  const safeLimit = Math.max(1, Math.min(100, limit));
  let lastVersion = -1;
  let lastInstanceId = '';
  let instanceEpoch = 0;
  let disposed = false;
  const handleSnap = (snap: UnifiedJobsSnapshot) => {
    if (disposed) return;
    const nextInst = snap.instance_id ?? '';
    const nextVer = typeof snap.version === 'number' ? snap.version : -1;
    // Detect server restart -> reset monotonic version tracking and invalidate older epoch fetches
    if (nextInst && lastInstanceId && nextInst !== lastInstanceId) {
      lastVersion = -1;
      instanceEpoch += 1;
    }
    if (nextInst) lastInstanceId = nextInst;
    if (nextVer >= 0 && lastVersion >= 0 && nextVer < lastVersion) {
      // Stale snapshot from earlier cycle; fetch latest authoritative snapshot for current instance only
      const fetchEpoch = instanceEpoch;
      const expectedInst = lastInstanceId;
      void fetchUnifiedJobs(safeLimit)
        .then((fresh) => {
          if (disposed || fetchEpoch !== instanceEpoch) return;
          if (expectedInst && fresh.instance_id && fresh.instance_id !== expectedInst) return;
          const freshVer = typeof fresh.version === 'number' ? fresh.version : -1;
          if (freshVer >= 0 && lastVersion >= 0 && freshVer < lastVersion) return;
          if (freshVer >= 0) lastVersion = freshVer;
          onSnapshot(fresh);
        })
        .catch(() => { /* retry on next tick */ });
      return;
    }
    if (nextVer >= 0) lastVersion = nextVer;
    onSnapshot(snap);
  };
  const unsubscribe = createSseSubscription<UnifiedJobsSnapshot>({
    url: `/api/v1/jobs/events?limit=${safeLimit}`,
    reconnect: true,
    pauseWhenHidden: true,
    onEvent: (_ev, data) => handleSnap(data),
    onError,
    onStatus,
  });
  return () => {
    disposed = true;
    unsubscribe();
  };
}

export function subscribePredictionTaskEvents(
  taskId: string,
  onSnapshot: (info: PredictionTaskInfo) => void,
  onError?: (err: unknown) => void,
): () => void {
  return createSseSubscription<PredictionTaskInfo>({
    url: `${PREDICTION_BASE}/tasks/${encodeURIComponent(taskId)}/events`,
    onEvent: (_ev, data) => onSnapshot(data),
    onError,
  });
}
