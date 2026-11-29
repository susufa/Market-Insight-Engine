import React, { useCallback, useEffect, useState } from 'react';
import {
  X,
  RefreshCw,
  Database,
  Server,
  CalendarDays,
  Star,
  SlidersHorizontal,
  Download,
  TriangleAlert,
} from 'lucide-react';
import { fetchHealth, fetchSystemOverview } from '../api';
import { useModalBehavior } from '../hooks/useDisplay';
import { parseApiError, type FriendlyError } from '../lib/errorMessages';
import type { HealthState, SystemOverview } from '../types';

interface SystemStatusModalProps {
  isOpen: boolean;
  onClose: () => void;
  health: HealthState;
  hasApiToken: boolean;
  onHealthUpdate: (next: HealthState) => void;
  onOpenProviders: () => void;
  onOpenUpdate: () => void;
  onOpenAuth: () => void;
}

export const SystemStatusModal: React.FC<SystemStatusModalProps> = ({
  isOpen,
  onClose,
  health,
  hasApiToken,
  onHealthUpdate,
  onOpenProviders,
  onOpenUpdate,
  onOpenAuth,
}) => {
  const [overview, setOverview] = useState<SystemOverview | null>(null);
  const [versionLabel, setVersionLabel] = useState('0.3.3');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<FriendlyError | null>(null);

  useModalBehavior(isOpen, onClose);

  const probeAll = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const h = await fetchHealth();
      onHealthUpdate(h ? 'live' : 'offline');
      if (h?.version) {
        setVersionLabel(h.version);
      }
      const ov = await fetchSystemOverview();
      setOverview(ov);
    } catch (err) {
      setError(parseApiError(err));
    } finally {
      setLoading(false);
    }
  }, [onHealthUpdate]);

  useEffect(() => {
    if (!isOpen) return;
    void probeAll();
  }, [isOpen, probeAll]);

  if (!isOpen) return null;

  const providerEntries = Object.entries(overview?.providers ?? {});

  return (
    <div
      className="scrim"
      role="presentation"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="system-status-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="dialog__head">
          <div className="flex flex-col gap-1">
            <span className="eyebrow">ENGINE DIAGNOSTICS · 系统与存储概览</span>
            <h2 id="system-status-title" className="display text-[1.05rem] text-warm-900">
              本地引擎状态看板
            </h2>
          </div>
          <div className="flex items-center gap-1.5">
            <button
              type="button"
              className="btn btn--ghost"
              onClick={() => void probeAll()}
              disabled={loading}
            >
              <RefreshCw size={11} className={loading ? 'spin' : undefined} />
              立即探活
            </button>
            <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭">
              <X size={14} />
            </button>
          </div>
        </div>

        <div className="dialog__body">
          {error && (
            <div className="note note--warn justify-between gap-2">
              <div className="flex items-start gap-1.5">
                <TriangleAlert size={12} className="mt-0.5 shrink-0" />
                <span>{error.message}</span>
              </div>
              {error.actionKind === 'open_auth' && (
                <button
                  type="button"
                  className="btn btn--primary shrink-0"
                  onClick={() => {
                    onClose();
                    onOpenAuth();
                  }}
                >
                  配置 Token
                </button>
              )}
            </div>
          )}

          <div className="grid grid-cols-2 gap-2">
            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <Server size={10} /> 引擎状态
              </span>
              <span className="stat__v flex items-center gap-1.5">
                <span
                  className={
                    'led ' +
                    (health === 'live'
                      ? 'led--live'
                      : health === 'checking'
                        ? 'led--warn'
                        : 'led--off')
                  }
                />
                {health === 'live' ? 'ONLINE' : health === 'checking' ? 'CHECKING' : 'OFFLINE'}
              </span>
              <span className="stat__hint">版本 {versionLabel}</span>
            </div>

            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <Database size={10} /> 本地证券 / 行情覆盖
              </span>
              <span className="stat__v">
                {overview
                  ? `${overview.cached_securities_count} 支 / ${overview.covered_symbols_count} 覆盖`
                  : '—'}
              </span>
              <span className="stat__hint">SQLite + Parquet 复合仓库</span>
            </div>

            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <CalendarDays size={10} /> 最新行情日期
              </span>
              <span className="stat__v">
                {overview?.latest_bar_date ? overview.latest_bar_date.slice(0, 10) : '暂无数据'}
              </span>
              <span className="stat__hint">已通过质量闸门入库</span>
            </div>

            <div className="stat">
              <span className="eyebrow flex items-center gap-1">
                <Star size={10} /> 自选股与认证
              </span>
              <span className="stat__v">{overview ? `${overview.watchlist_count} 支自选` : '—'}</span>
              <span className="stat__hint">{hasApiToken ? '会话已认证' : '未设置认证 Token'}</span>
            </div>
          </div>

          <div className="provider-card">
            <div className="mb-1.5 flex items-center justify-between">
              <span className="eyebrow">数据源通道配置状态</span>
              <button
                type="button"
                className="btn btn--quiet h-6 px-2 text-[0.65rem]"
                onClick={() => {
                  onClose();
                  onOpenProviders();
                }}
              >
                <SlidersHorizontal size={11} />
                管理数据源
              </button>
            </div>
            {providerEntries.length === 0 ? (
              <div className="text-[0.7rem] text-warm-400">暂无通道摘要信息</div>
            ) : (
              <div className="flex flex-wrap gap-1.5">
                {providerEntries.map(([pid, info]) => (
                  <span
                    key={pid}
                    className={'chip ' + (info.enabled ? 'chip--ok' : 'chip--quiet')}
                  >
                    {pid.toUpperCase()} · {info.enabled ? '已启用' : '已停用'}
                    {pid !== 'akshare' ? (info.configured ? ' / 已配置' : ' / 未配置') : ''}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="dialog__foot">
          <button
            type="button"
            className="btn btn--ghost"
            onClick={() => {
              onClose();
              onOpenUpdate();
            }}
          >
            <Download size={12} />
            拉取 / 更新行情
          </button>
          <button type="button" className="btn btn--primary" onClick={onClose}>
            完成
          </button>
        </div>
      </div>
    </div>
  );
};
