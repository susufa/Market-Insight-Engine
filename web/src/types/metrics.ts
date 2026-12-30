// Domain types split from web/src/types.ts (v0.11.5)

export interface LatencySeriesSummary {
  count: number;
  avg_ms: number;
  p50_ms: number;
  p95_ms: number;
  p99_ms: number;
  max_ms: number;
}

export interface SystemMetricsSnapshot {
  app_version: string;
  uptime_seconds: number;
  latencies: Record<string, LatencySeriesSummary>;
  counters: Record<string, number>;
  gauges: Record<string, number>;
  cache_hit_rate: {
    hits: number;
    misses: number;
    hit_rate_pct: number;
  };
  executors: {
    io_max_workers?: number;
    compute_max_workers?: number;
    inference_max_workers?: number;
    training_max_workers?: number;
    io_pending?: number;
    compute_pending?: number;
    inference_pending?: number;
    training_pending?: number;
  };
  sse: {
    market_active: number;
    ml_active: number;
    total_active: number;
  };
  providers_summary: Array<{
    provider_id: string;
    circuit_state: string;
    success_rate_pct: number;
    avg_latency_ms: number;
    success_count: number;
    failure_count: number;
    consecutive_failures: number;
  }>;
}

