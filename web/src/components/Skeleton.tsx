import React from 'react';

export const ChartSkeleton: React.FC = () => (
  <div
    className="flex h-full w-full flex-col justify-between p-4"
    data-testid="chart-skeleton"
    aria-busy="true"
  >
    <div className="flex items-center gap-3">
      <div className="moss-skeleton-block h-4 w-24" />
      <div className="moss-skeleton-block h-4 w-16" />
      <div className="moss-skeleton-block h-4 w-16" />
    </div>
    <div className="flex flex-1 items-end gap-2 py-6">
      {[42, 65, 51, 78, 59, 86, 68, 72, 91, 61, 80, 74].map((h, idx) => (
        <div
          key={idx}
          className="moss-skeleton-block flex-1"
          style={{ height: `${h}%` }}
        />
      ))}
    </div>
    <div className="flex items-center gap-3">
      {[28, 46, 32, 62, 41, 54, 37, 49].map((h, idx) => (
        <div
          key={idx}
          className="moss-skeleton-block flex-1"
          style={{ height: `${Math.max(12, Math.round(h / 2))}px` }}
        />
      ))}
    </div>
  </div>
);

export const PredictionSkeleton: React.FC = () => (
  <div className="flex flex-col gap-3 py-1" data-testid="prediction-skeleton" aria-busy="true">
    <div className="flex items-center gap-4">
      <div className="moss-skeleton-block h-[82px] w-[82px] shrink-0 rounded-full" />
      <div className="flex flex-1 flex-col gap-2">
        <div className="moss-skeleton-block h-7 w-32" />
        <div className="moss-skeleton-block h-4 w-full" />
        <div className="moss-skeleton-block h-4 w-4/5" />
      </div>
    </div>
    <div className="moss-skeleton-block h-2 w-full rounded-full" />
    <div className="flex flex-col gap-2 pt-2">
      <div className="moss-skeleton-block h-10 w-full" />
      <div className="moss-skeleton-block h-10 w-full" />
      <div className="moss-skeleton-block h-10 w-full" />
    </div>
  </div>
);

export const PortfolioSkeleton: React.FC = () => (
  <div className="flex flex-col gap-4" data-testid="portfolio-skeleton" aria-busy="true">
    <section className="grid grid-cols-1 gap-3 lg:grid-cols-3">
      <div className="moss-card flex flex-col justify-between gap-4 p-4">
        <div className="moss-skeleton-block h-4 w-24" />
        <div className="moss-skeleton-block h-9 w-40" />
        <div className="moss-skeleton-block h-8 w-full" />
      </div>
      <div className="moss-card flex items-center gap-4 p-4">
        <div className="moss-skeleton-block h-24 w-24 shrink-0 rounded-full" />
        <div className="flex flex-1 flex-col gap-2">
          <div className="moss-skeleton-block h-4 w-20" />
          <div className="moss-skeleton-block h-6 w-28" />
          <div className="moss-skeleton-block h-4 w-32" />
        </div>
      </div>
      <div className="moss-card flex flex-col justify-between gap-3 p-4">
        <div className="moss-skeleton-block h-4 w-28" />
        <div className="moss-skeleton-block h-7 w-36" />
        <div className="moss-skeleton-block h-8 w-full" />
      </div>
    </section>
    <div className="moss-card flex flex-col gap-2 p-4">
      <div className="moss-skeleton-block h-5 w-36" />
      <div className="moss-skeleton-block h-10 w-full" />
      <div className="moss-skeleton-block h-10 w-full" />
      <div className="moss-skeleton-block h-10 w-full" />
    </div>
  </div>
);
