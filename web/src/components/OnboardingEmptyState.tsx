import React from 'react';
import {
  ChartCandlestick,
  Download,
  KeyRound,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react';

interface OnboardingEmptyStateProps {
  mode: 'cold_start' | 'single_symbol';
  symbol: string;
  hasApiToken: boolean;
  qualityStatus: string;
  onOpenProviders: () => void;
  onOpenAuth: () => void;
  onQuickDemoPull: () => void;
  onCustomPull: () => void;
}

export const DEMO_STARTER_SYMBOLS = [
  '600519.SH',
  '000858.SZ',
  '300750.SZ',
  '601318.SH',
  '600036.SH',
];

export const OnboardingEmptyState: React.FC<OnboardingEmptyStateProps> = ({
  mode,
  symbol,
  hasApiToken,
  qualityStatus,
  onOpenProviders,
  onOpenAuth,
  onQuickDemoPull,
  onCustomPull,
}) => {
  if (mode === 'single_symbol') {
    return (
      <div className="empty-state">
        <div className="empty-state__badge">
          <ChartCandlestick size={16} strokeWidth={1.6} />
        </div>
        <div className="empty-state__title">暂无 {symbol} 的本地真实行情</div>
        <div className="empty-state__hint">
          该标的尚未入库，或本地存储未通过质量校验（{qualityStatus}）。系统严格禁止展示合成演示 K 线。
        </div>
        <div className="mt-2 flex flex-wrap items-center justify-center gap-2">
          <button type="button" className="btn btn--primary" onClick={onCustomPull}>
            <Download size={12} />
            立即拉取 {symbol} 数据
          </button>
          {!hasApiToken && (
            <button type="button" className="btn btn--ghost" onClick={onOpenAuth}>
              <KeyRound size={12} />
              配置 API Token
            </button>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="empty-state">
      <div className="onboarding-card">
        <div className="flex items-center gap-2">
          <div className="empty-state__badge m-0">
            <Sparkles size={15} strokeWidth={1.7} />
          </div>
          <div className="text-left">
            <span className="eyebrow">WELCOME · 本地优先行情终端冷启动引导</span>
            <h2 className="display text-[1rem] text-warm-900">本地仓库尚未初始化行情数据</h2>
          </div>
        </div>

        <p className="text-left text-[0.72rem] leading-relaxed text-warm-500">
          Market Insight Engine 坚持「零合成数据伪造」原则：所有图谱与量化回测均严格基于本地真实数据运行。按以下两步即可完成初始化：
        </p>

        <div className="onboarding-steps">
          <div className="onboarding-step">
            <div className="onboarding-step__head">
              <span className="eyebrow">STEP 1 · 认证与数据源检查</span>
              <span className={'chip ' + (hasApiToken ? 'chip--ok' : 'chip--warn')}>
                {hasApiToken ? '已认证' : '待认证'}
              </span>
            </div>
            <p className="text-[0.68rem] text-warm-500">
              默认已内置免 Key 的 AKShare 公开行情通道；若需使用代理、自定义 CA 证书或扩展源，可先测试连通性。
            </p>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {!hasApiToken && (
                <button type="button" className="btn btn--primary" onClick={onOpenAuth}>
                  <KeyRound size={11} />
                  输入本地 API Token
                </button>
              )}
              <button type="button" className="btn btn--ghost" onClick={onOpenProviders}>
                <SlidersHorizontal size={11} />
                数据源配置与测试
              </button>
            </div>
          </div>

          <div className="onboarding-step">
            <div className="onboarding-step__head">
              <span className="eyebrow">STEP 2 · 拉取首批真实日线</span>
              <span className="chip chip--quiet">Parquet + SQLite</span>
            </div>
            <p className="text-[0.68rem] text-warm-500">
              推荐一键拉取 5 只代表性 A 股（贵州茅台、五粮液、宁德时代、中国平安、招商银行）快速体验图表与评估。
            </p>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              <button type="button" className="btn btn--primary" onClick={onQuickDemoPull}>
                <Download size={11} />
                一键拉取 5 只代表股示例
              </button>
              <button type="button" className="btn btn--ghost" onClick={onCustomPull}>
                自定义股票代码拉取
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
