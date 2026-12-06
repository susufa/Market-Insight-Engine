import React, { useMemo } from 'react';
import { ArrowLeft, Cpu, Newspaper, ShieldCheck, Sparkles } from 'lucide-react';
import { useI18n } from '../i18n/I18nContext';

interface NewsPlaceholderPageProps {
  onBackToMarket: () => void;
}

export const NewsPlaceholderPage: React.FC<NewsPlaceholderPageProps> = ({ onBackToMarket }) => {
  const { t } = useI18n();
  const roadmapBlocks = useMemo(
    () => [
      {
        version: '0.6.x',
        tag: t('news.b1Tag'),
        title: t('news.b1Title'),
        detail: t('news.b1Detail'),
        icon: <Newspaper size={15} style={{ color: 'var(--accent)' }} />,
      },
      {
        version: '0.7.x',
        tag: t('news.b2Tag'),
        title: t('news.b2Title'),
        detail: t('news.b2Detail'),
        icon: <Sparkles size={15} style={{ color: 'var(--accent)' }} />,
      },
      {
        version: 'BOUNDARY',
        tag: t('news.b3Tag'),
        title: t('news.b3Title'),
        detail: t('news.b3Detail'),
        icon: <ShieldCheck size={15} style={{ color: 'var(--ok-ink)' }} />,
      },
    ],
    [t],
  );

  return (
    <section className="logs-page" aria-label={t('news.aria')}>
      <div className="logs-toolbar">
        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            className="moss-pill"
            onClick={onBackToMarket}
            title={t('news.backTitle')}
          >
            <ArrowLeft size={11} />
            <span>{t('news.backBtn')}</span>
          </button>

          <div className="flex items-center gap-2">
            <Newspaper size={15} style={{ color: 'var(--accent)' }} />
            <div className="flex flex-col">
              <span className="eyebrow">{t('news.eyebrow')}</span>
              <span className="text-[0.84rem] font-semibold text-[var(--ink)]">
                {t('news.title')}
              </span>
            </div>
          </div>
        </div>

        <span className="chip chip--quiet">
          <Cpu size={11} />
          {t('news.badgePlanned')}
        </span>
      </div>

      <div className="flex flex-1 min-h-0 items-center justify-center overflow-y-auto py-4">
        <div className="moss-card w-full max-w-[54rem] p-6 gap-5">
          <div className="flex flex-wrap items-start justify-between gap-4 border-b border-[var(--line)] pb-4">
            <div className="flex flex-col gap-1.5">
              <span className="eyebrow" style={{ color: 'var(--accent)' }}>
                {t('news.heroEyebrow')}
              </span>
              <h1 className="display text-[1.28rem] text-[var(--ink)]">
                {t('news.heroTitle')}
              </h1>
              <p className="max-w-[42rem] text-[0.82rem] leading-relaxed text-[var(--ink-soft)]">
                {t('news.heroDescPrefix')}
                <strong className="mx-1 text-[var(--ink)]">0.6.x / 0.7.x</strong>
                {t('news.heroDescSuffix')}
              </p>
            </div>

            <button type="button" className="btn btn--primary" onClick={onBackToMarket}>
              <ArrowLeft size={12} />
              <span>{t('news.backBtn')}</span>
            </button>
          </div>

          <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
            {roadmapBlocks.map((item) => (
              <div
                key={item.version}
                className="flex flex-col gap-2 rounded-[0.75rem] border border-[var(--line)] bg-[var(--surface-sunk)] p-4"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="inline-flex items-center gap-1.5 eyebrow">
                    {item.icon}
                    {item.version}
                  </span>
                  <span className="chip chip--quiet">{item.tag}</span>
                </div>
                <div className="text-[0.84rem] font-semibold text-[var(--ink)]">{item.title}</div>
                <p className="text-[0.74rem] leading-relaxed text-[var(--ink-muted)]">
                  {item.detail}
                </p>
              </div>
            ))}
          </div>

          <div className="note note--info items-center justify-between gap-3">
            <span>{t('news.footerNote')}</span>
            <span className="num shrink-0 text-[0.68rem] text-[var(--ink-faint)]">
              {t('news.footerTag')}
            </span>
          </div>
        </div>
      </div>
    </section>
  );
};
