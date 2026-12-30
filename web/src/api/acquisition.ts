import {
  AcquisitionPoolsResponse,
  AcquisitionPreflightRequest,
  AcquisitionPreflightResponse,
  AcquisitionTaskEventSnapshot,
  AcquisitionTaskRecord,
  CreateAcquisitionTaskRequest,
} from '../types';
import {
  ApiClientError,
  apiFetch,
  throwApiError,
  getRuntimeApiToken,
  ACQUISITION_BASE,
  SYSTEM_BASE,
} from './client';

const SSE_TERMINAL_STATES = new Set([
  'SUCCESS',
  'FAILED',
  'CANCELLED',
  'PARTIAL_SUCCESS',
  'INTERRUPTED',
  'PAUSED',
]);

export async function createAcquisitionTask(
  req: CreateAcquisitionTaskRequest
): Promise<{ task_id: string; status: string; symbols_count: number; created_at: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchAcquisitionTask(task_id: string): Promise<AcquisitionTaskRecord> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${encodeURIComponent(task_id)}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function listAcquisitionTasks(
  limit: number = 20,
  status?: string
): Promise<{ tasks: AcquisitionTaskRecord[] }> {
  const params = new URLSearchParams();
  params.append('limit', limit.toString());
  if (status) params.append('status', status);

  const res = await apiFetch(`${ACQUISITION_BASE}/tasks?${params.toString()}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function cancelAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; status: string; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${encodeURIComponent(task_id)}/cancel`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchAcquisitionPools(): Promise<AcquisitionPoolsResponse> {
  const res = await apiFetch(
    `${ACQUISITION_BASE}/pools`,
    undefined,
    { suppressAuthEvent: true },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function preflightAcquisition(
  req: AcquisitionPreflightRequest
): Promise<AcquisitionPreflightResponse> {
  const res = await apiFetch(
    `${ACQUISITION_BASE}/preflight`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
    },
    { suppressAuthEvent: true },
  );
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function pauseAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; status: string; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${encodeURIComponent(task_id)}/pause`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function resumeAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; resumed: boolean; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${encodeURIComponent(task_id)}/resume`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function retryFailedAcquisitionTask(
  task_id: string
): Promise<{ task_id: string; retried_count: number; retried_symbols: string[]; message: string }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/${encodeURIComponent(task_id)}/retry-failed`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function cleanupZombieTasks(): Promise<{ cleaned_zombie_tasks_count: number }> {
  const res = await apiFetch(`${ACQUISITION_BASE}/tasks/cleanup-zombies`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export const fetchAcquisitionTaskDetail = fetchAcquisitionTask;

/**
 * Subscribe to real-time acquisition task progress via fetch() + ReadableStream SSE.
 * Never uses native EventSource so Authorization: Bearer header is always sent safely.
 * Falls back gracefully to polling fetchAcquisitionTask() if streaming fails mid-flight.
 */
export function subscribeAcquisitionTaskEvents(
  taskId: string,
  onUpdate: (snapshot: AcquisitionTaskEventSnapshot) => void,
  onError?: (err: unknown) => void,
): () => void {
  const controller = new AbortController();
  let stopped = false;
  let pollTimer = 0;
  let consecutivePollErrors = 0;
  const MAX_POLL_ERRORS = 6;

  const scheduleFallbackPoll = (initialDelayMs = 1500) => {
    if (stopped || controller.signal.aborted) return;
    const poll = async () => {
      if (stopped || controller.signal.aborted) return;
      try {
        const detail = await fetchAcquisitionTask(taskId);
        if (stopped || controller.signal.aborted) return;
        consecutivePollErrors = 0;
        const done = (detail.completed_symbols ?? 0) + (detail.failed_symbols ?? 0);
        const pct =
          detail.progress_percent ??
          (detail.total_symbols > 0 ? (done / detail.total_symbols) * 100 : 100);
        const snapshot: AcquisitionTaskEventSnapshot = {
          task_id: detail.task_id,
          status: detail.status,
          total_symbols: detail.total_symbols,
          completed_symbols: detail.completed_symbols,
          skipped_symbols: detail.skipped_symbols ?? detail.skipped_count ?? 0,
          completed_count: detail.completed_count ?? detail.completed_symbols,
          skipped_count: detail.skipped_count ?? detail.skipped_symbols ?? 0,
          failed_symbols: detail.failed_symbols,
          failed_count: detail.failed_count ?? detail.failed_symbols,
          progress_percent: pct,
          elapsed_seconds: detail.elapsed_seconds ?? null,
          eta_seconds: detail.eta_seconds ?? null,
          symbols_per_minute: detail.symbols_per_minute ?? null,
          current_symbol: detail.current_symbol ?? null,
          failed_items: detail.failed_items ?? [],
          task_type: detail.task_type,
          compute_device: detail.compute_device,
        };
        onUpdate(snapshot);
        if (SSE_TERMINAL_STATES.has(detail.status)) {
          stopped = true;
          return;
        }
        pollTimer = window.setTimeout(poll, 2200);
      } catch (pollErr) {
        if (stopped || controller.signal.aborted) return;
        if (
          pollErr instanceof ApiClientError &&
          (pollErr.status === 401 || pollErr.status === 403 || pollErr.status === 404)
        ) {
          stopped = true;
          onError?.(pollErr);
          return;
        }
        consecutivePollErrors += 1;
        onError?.(pollErr);
        if (consecutivePollErrors >= MAX_POLL_ERRORS) {
          stopped = true;
          return;
        }
        const retrySec =
          pollErr instanceof ApiClientError && pollErr.status === 429
            ? (pollErr.retryAfterSeconds ?? 5)
            : 0;
        const backoffMs =
          retrySec > 0
            ? Math.max(5000, retrySec * 1000)
            : Math.min(10000, 1500 * Math.pow(2, consecutivePollErrors - 1));
        pollTimer = window.setTimeout(poll, backoffMs);
      }
    };
    window.clearTimeout(pollTimer);
    pollTimer = window.setTimeout(poll, initialDelayMs);
  };

  void (async () => {
    try {
      const headers = new Headers({ Accept: 'text/event-stream' });
      if (getRuntimeApiToken()) {
        headers.set('Authorization', `Bearer ${getRuntimeApiToken()}`);
      }
      const res = await fetch(
        `${ACQUISITION_BASE}/tasks/${encodeURIComponent(taskId)}/events`,
        {
          method: 'GET',
          headers,
          credentials: 'same-origin',
          signal: controller.signal,
        },
      );
      if (!res.ok) {
        await throwApiError(res);
      }
      if (!res.body) {
        scheduleFallbackPoll();
        return;
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder('utf-8');
      let buffer = '';
      let reachedTerminal = false;

      while (!stopped && !controller.signal.aborted) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        buffer = buffer.replace(/\r\n/g, '\n');

        let sepIndex = buffer.indexOf('\n\n');
        while (sepIndex !== -1) {
          const block = buffer.slice(0, sepIndex);
          buffer = buffer.slice(sepIndex + 2);
          sepIndex = buffer.indexOf('\n\n');

          const dataLines = block
            .split('\n')
            .filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).trimStart());

          if (dataLines.length === 0) continue;
          const rawJson = dataLines.join('\n');
          try {
            const parsed = JSON.parse(rawJson) as Partial<AcquisitionTaskEventSnapshot> & {
              error?: string;
            };
            if (parsed.error === 'NOT_FOUND') {
              onError?.(
                new ApiClientError({
                  status: 404,
                  code: 'NOT_FOUND',
                  detail: `Task ${taskId} not found`,
                }),
              );
              reachedTerminal = true;
              break;
            }
            if (parsed.task_id && parsed.status) {
              const snap = parsed as AcquisitionTaskEventSnapshot;
              onUpdate(snap);
              if (SSE_TERMINAL_STATES.has(snap.status)) {
                reachedTerminal = true;
                break;
              }
            }
          } catch {
            /* ignore malformed SSE frame */
          }
        }
        if (reachedTerminal) break;
      }

      if (!reachedTerminal && !stopped && !controller.signal.aborted) {
        scheduleFallbackPoll();
      }
    } catch (err) {
      if (stopped || controller.signal.aborted) return;
      if (err instanceof ApiClientError && (err.status === 401 || err.status === 403 || err.status === 404)) {
        stopped = true;
        onError?.(err);
        return;
      }
      onError?.(err);
      const retryDelayMs =
        err instanceof ApiClientError && err.status === 429
          ? Math.max(5000, (err.retryAfterSeconds ?? 5) * 1000)
          : 1500;
      scheduleFallbackPoll(retryDelayMs);
    }
  })();

  return () => {
    stopped = true;
    window.clearTimeout(pollTimer);
    controller.abort();
  };
}

export const streamAcquisitionTaskEvents = subscribeAcquisitionTaskEvents;

export async function fetchMaintenanceSchedules(): Promise<import('../types').MaintenanceScheduleItem[]> {
  try {
    const res = await apiFetch(`${SYSTEM_BASE}/schedules`);
    if (!res.ok) return [];
    const body = (await res.json()) as import('../types').MaintenanceScheduleListResponse;
    return Array.isArray(body.items) ? body.items : [];
  } catch {
    return [];
  }
}

export async function updateMaintenanceSchedule(
  jobId: string,
  payload: { enabled?: boolean; interval_seconds?: number; cron_expr?: string | null },
): Promise<import('../types').MaintenanceScheduleItem> {
  const res = await apiFetch(`${SYSTEM_BASE}/schedules/${encodeURIComponent(jobId)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function runMaintenanceSchedule(
  jobId: string,
): Promise<import('../types').RunScheduleResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/schedules/${encodeURIComponent(jobId)}/run`, {
    method: 'POST',
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchQualitySummary(): Promise<import('../types').QualitySummaryResponse | null> {
  try {
    const res = await apiFetch(`${SYSTEM_BASE}/quality/summary`);
    if (!res.ok) return null;
    return await res.json();
  } catch {
    return null;
  }
}

export async function fetchQualityReports(params?: {
  symbol?: string;
  status?: string;
  limit?: number;
  offset?: number;
}): Promise<import('../types').QualityReportListResponse> {
  const qs = new URLSearchParams();
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.status) qs.set('status', params.status);
  if (params?.limit) qs.set('limit', String(params.limit));
  if (params?.offset) qs.set('offset', String(params.offset));
  const tail = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${SYSTEM_BASE}/quality/reports${tail}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function fetchQuarantineRecords(params?: {
  symbol?: string;
  status?: string;
  limit?: number;
  offset?: number;
}): Promise<import('../types').QuarantineListResponse> {
  const qs = new URLSearchParams();
  if (params?.symbol) qs.set('symbol', params.symbol);
  if (params?.status) qs.set('status', params.status);
  if (params?.limit) qs.set('limit', String(params.limit));
  if (params?.offset) qs.set('offset', String(params.offset));
  const tail = qs.toString() ? `?${qs.toString()}` : '';
  const res = await apiFetch(`${SYSTEM_BASE}/quarantine${tail}`);
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function refetchQuarantinedRecord(
  quarantineId: string,
  note?: string,
): Promise<import('../types').QuarantineActionResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/quarantine/${encodeURIComponent(quarantineId)}/refetch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(note ? { note } : {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function releaseQuarantinedRecord(
  quarantineId: string,
  note?: string,
): Promise<import('../types').QuarantineActionResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/quarantine/${encodeURIComponent(quarantineId)}/release`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(note ? { note } : {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}

export async function dismissQuarantinedRecord(
  quarantineId: string,
  note?: string,
): Promise<import('../types').QuarantineActionResponse> {
  const res = await apiFetch(`${SYSTEM_BASE}/quarantine/${encodeURIComponent(quarantineId)}/dismiss`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(note ? { note } : {}),
  });
  if (!res.ok) await throwApiError(res);
  return await res.json();
}
