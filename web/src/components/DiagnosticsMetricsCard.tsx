import React, { useCallback, useEffect, useState } from 'react';
import { Activity, Download, RefreshCw, ShieldCheck } from 'lucide-react';
import { exportDiagnosticsBundle, fetchSystemMetrics } from '../api';
import { emitToast } from '../hooks/useToast';
import { useI18n } from '../i18n/I18nContext';
import type { SystemMetricsSnapshot } from '../types';

function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || !Number.isFinite(val)) return '—';
  return val >= 100 ? `${val.toFixed(1)} ms` : `${val.toFixed(2)} ms`;
}

function fmtUptime(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rem = s % 60;
  if (h > 0) return `${h}h ${m}m`;
  if (m > 0) return `${m}m ${rem}s`;
  return `${rem}s`;
}

export const DiagnosticsMetricsCard: React.FC = () => {
  const { t } = useI18n();
  const [metrics, setMetrics] = useState<SystemMetricsSnapshot | null>(null);
  const [loading, setLoading] = useState(false);
  const [exporting, setExporting] = useState(false);

  const loadMetrics = useCallback(async () => {
    setLoading(true);
    try {
      const snap = await fetchSystemMetrics();
      setMetrics(snap);
    } catch {
      /* ignore transient offline load */
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadMetrics();
  }, [loadMetrics]);

  const handleExportBundle = async () => {
    if (exporting) return;
    setExporting(true);
    try {
      const { blob, filename } = await exportDiagnosticsBundle();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      emitToast({
        message: t('obs.exportedToast', { filename }),
        variant: 'success',
      });
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      emitToast({ message: msg, variant: 'error' });
    } finally {
      setExporting(false);
    }
  };

  const latencyEntries = Object.entries(metrics?.latencies ?? {});
  const coreApiP95 = (() => {
    const apiVals = latencyEntries
      .filter(([k]) => k.startsWith('api.') && k !== 'api.other')
      .map(([, v]) => v.p95_ms)
      .filter((v) => v > 0);
    if (apiVals.length > 0) return Math.max(...apiVals);
    const other = metrics?.latencies?.['api.other'];
    return other && other.count > 0 ? other.p95_ms : null;
  })();

  const cacheHitPct = metrics?.cache_hit_rate?.hit_rate_pct ?? 0;
  const cacheTotal = (metrics?.cache_hit_rate?.hits ?? 0) + (metrics?.cache_hit_rate?.misses ?? 0);
  const sseTotal = metrics?.sse?.total_active ?? 0;
  const circuitTrips = metrics?.counters?.['providers.circuit_open_trips'] ?? 0;
  const sandboxKills = metrics?.counters?.['plugin_sandbox.killed_total'] ?? 0;
  const execStats = metrics?.executors;

  return (
    <section
      className="moss-card p-4 gap-3"
      data-testid="diagnostics-metrics-card"
      aria-label={t('obs.title')}
    >
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--line)] pb-2.5">
        <div className="flex flex-wrap items-center gap-2">
          <Activity size={15} className="text-[var(--info-ink)]" aria-hidden="true" />
          <h3 className="text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            {t('obs.title')}
          </h3>
          {metrics && (
            <span className="chip chip--quiet num">
              {t('obs.uptimeBadge', { uptime: fmtUptime(metrics.uptime_seconds) })}
            </span>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className="btn btn--ghost h-8 px-3 text-[length:var(--text-xs)]"
            data-testid="obs-refresh-metrics-btn"
            disabled={loading}
            onClick={() => void loadMetrics()}
          >
            <RefreshCw size={12} className={loading ? 'spin' : undefined} aria-hidden="true" />
            <span>{t('obs.refreshBtn')}</span>
          </button>
          <button
            type="button"
            className="btn btn--primary h-8 px-3 text-[length:var(--text-xs)]"
            data-testid="obs-export-bundle-btn"
            disabled={exporting}
            onClick={() => void handleExportBundle()}
          >
            <Download size={12} aria-hidden="true" />
            <span>{exporting ? t('obs.exportingBtn') : t('obs.exportBtn')}</span>
          </button>
        </div>
      </div>

      <div className="flex items-center gap-1.5 text-[length:var(--text-xs)] text-[var(--ink-muted)]">
        <ShieldCheck size={13} className="shrink-0 text-[var(--info-ink)]" aria-hidden="true" />
        <span>{t('obs.privacyNotice')}</span>
      </div>

      <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
        <div className="provider-card" data-testid="obs-kpi-api-p95">
          <span className="eyebrow">{t('obs.kpiApiP95')}</span>
          <div className="selectable num mt-1 font-mono text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            {coreApiP95 !== null ? fmtMs(coreApiP95) : '—'}
          </div>
        </div>
        <div className="provider-card" data-testid="obs-kpi-cache-hit">
          <span className="eyebrow">{t('obs.kpiCacheHit')}</span>
          <div className="selectable num mt-1 font-mono text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            {cacheTotal > 0 ? `${cacheHitPct.toFixed(1)}%` : '—'}
          </div>
        </div>
        <div className="provider-card" data-testid="obs-kpi-sse">
          <span className="eyebrow">{t('obs.kpiSseActive')}</span>
          <div className="selectable num mt-1 font-mono text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            {sseTotal}{' '}
            <span className="text-[length:var(--text-xs)] font-normal text-[var(--ink-muted)]">
              ({metrics?.sse?.market_active ?? 0}+{metrics?.sse?.ml_active ?? 0})
            </span>
          </div>
        </div>
        <div className="provider-card" data-testid="obs-kpi-guardrails">
          <span className="eyebrow">{t('obs.kpiGuardrails')}</span>
          <div className="selectable num mt-1 font-mono text-[length:var(--text-md)] font-semibold text-[var(--ink)]">
            {circuitTrips} / {sandboxKills}
          </div>
        </div>
      </div>

      {execStats && (
        <div className="flex flex-wrap items-center gap-2 text-[length:var(--text-xs)] text-[var(--ink-soft)]">
          <span className="chip chip--quiet num">
            IO {execStats.io_pending ?? 0}/{execStats.io_max_workers ?? 0}
          </span>
          <span className="chip chip--quiet num">
            CPU {execStats.compute_pending ?? 0}/{execStats.compute_max_workers ?? 0}
          </span>
          <span className="chip chip--quiet num">
            Infer {execStats.inference_pending ?? 0}/{execStats.inference_max_workers ?? 0}
          </span>
          <span className="chip chip--quiet num">
            Train {execStats.training_pending ?? 0}/{execStats.training_max_workers ?? 0}
          </span>
          <span className="chip chip--quiet num">
            Hot Parquet {Math.round(metrics?.gauges?.['storage.parquet_hot_files'] ?? 0)}
          </span>
          <span className="chip chip--quiet num">
            SQLite Q {Math.round(metrics?.gauges?.['storage.sqlite_write_queue_depth'] ?? 0)}
          </span>
        </div>
      )}

      {latencyEntries.length === 0 ? (
        <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">{t('obs.emptyMetrics')}</p>
      ) : (
        <div className="max-h-56 overflow-auto rounded-lg border border-[var(--hairline)]">
          <table className="w-full border-collapse text-left text-[length:var(--text-xs)]">
            <thead className="sticky top-0 bg-[var(--surface-elevated)] text-[var(--ink-muted)]">
              <tr className="border-b border-[var(--hairline)]">
                <th className="px-3 py-1.5 font-medium">{t('obs.colMetric')}</th>
                <th className="px-3 py-1.5 text-right font-medium">{t('obs.colCount')}</th>
                <th className="px-3 py-1.5 text-right font-medium">{t('obs.colP50')}</th>
                <th className="px-3 py-1.5 text-right font-medium">{t('obs.colP95')}</th>
                <th className="px-3 py-1.5 text-right font-medium">{t('obs.colP99')}</th>
              </tr>
            </thead>
            <tbody>
              {latencyEntries.map(([key, stat]) => (
                <tr key={key} className="border-b border-[var(--hairline)]/60">
                  <td className="selectable px-3 py-1.5 font-mono text-[var(--ink)]">{key}</td>
                  <td className="selectable px-3 py-1.5 text-right font-mono text-[var(--ink-soft)] num">
                    {stat.count}
                  </td>
                  <td className="selectable px-3 py-1.5 text-right font-mono text-[var(--ink-soft)] num">
                    {fmtMs(stat.p50_ms)}
                  </td>
                  <td className="selectable px-3 py-1.5 text-right font-mono font-semibold text-[var(--ink)] num">
                    {fmtMs(stat.p95_ms)}
                  </td>
                  <td className="selectable px-3 py-1.5 text-right font-mono text-[var(--ink-muted)] num">
                    {fmtMs(stat.p99_ms)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
};
