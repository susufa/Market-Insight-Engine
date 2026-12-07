import React, { useState } from 'react';
import { createPortal } from 'react-dom';
import { Cpu, Newspaper, X } from 'lucide-react';
import { useModalBehavior } from '../hooks/useDisplay';
import { useI18n } from '../i18n/I18nContext';
import type { LLMGatewayConfigSummary, NewsConfigResponse } from '../types';
import { NewsLlmConfigForm } from './NewsLlmConfigForm';

interface NewsLlmSettingsModalProps {
  isOpen: boolean;
  initialTab?: 'news' | 'llm';
  newsConfig: NewsConfigResponse | null;
  llmConfig: LLMGatewayConfigSummary | null;
  onClose: () => void;
  onConfigUpdated: (nextNews: NewsConfigResponse, nextLlm: LLMGatewayConfigSummary) => void;
}

export const NewsLlmSettingsModal: React.FC<NewsLlmSettingsModalProps> = ({
  isOpen,
  initialTab = 'news',
  newsConfig,
  llmConfig,
  onClose,
  onConfigUpdated,
}) => {
  const { t } = useI18n();
  const [tab, setTab] = useState<'news' | 'llm'>(initialTab);
  useModalBehavior(isOpen, onClose);

  React.useEffect(() => {
    if (isOpen) setTab(initialTab);
  }, [isOpen, initialTab]);

  if (!isOpen) return null;

  const modalTree = (
    <div
      role="presentation"
      data-testid="news-llm-settings-backdrop"
      style={{
        position: 'fixed',
        inset: 0,
        zIndex: 1200,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        padding: '1rem',
        background: 'rgba(0, 0, 0, 0.76)',
        backdropFilter: 'none',
        WebkitBackdropFilter: 'none',
      }}
      onMouseDown={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div
        className="dialog"
        role="dialog"
        aria-modal="true"
        aria-label={t('news.cfgModalTitle')}
        data-testid="news-llm-settings-modal"
        style={{
          width: 'min(920px, 92vw)',
          maxHeight: 'min(86vh, 760px)',
          display: 'flex',
          flexDirection: 'column',
          overflow: 'hidden',
          margin: 0,
          backdropFilter: 'none',
          WebkitBackdropFilter: 'none',
        }}
      >
        <div className="shrink-0">
          <div className="dialog__head">
            <div>
              <h2 className="dialog__title">{t('news.cfgModalTitle')}</h2>
              <p className="text-[0.68rem] text-[var(--ink-soft)]">{t('news.cfgModalSubtitle')}</p>
            </div>
            <button
              type="button"
              className="icon-btn"
              onClick={onClose}
              aria-label={t('logs.closeNotice')}
              data-testid="news-cfg-close-btn"
            >
              <X size={14} />
            </button>
          </div>

          <div className="flex items-center gap-2 border-b border-[var(--line)] px-4 py-2">
            <div className="seg" role="tablist">
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'news'}
                data-testid="news-cfg-tab-news"
                className="seg__item inline-flex items-center gap-1.5"
                data-active={tab === 'news'}
                onClick={() => setTab('news')}
              >
                <Newspaper size={12} />
                <span>{t('news.cfgTabNews')}</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={tab === 'llm'}
                data-testid="news-cfg-tab-llm"
                className="seg__item inline-flex items-center gap-1.5"
                data-active={tab === 'llm'}
                onClick={() => setTab('llm')}
              >
                <Cpu size={12} />
                <span>{t('news.cfgTabLlm')}</span>
              </button>
            </div>
          </div>
        </div>

        <NewsLlmConfigForm
          mode="modal"
          activeTab={tab}
          newsConfig={newsConfig}
          llmConfig={llmConfig}
          onConfigUpdated={onConfigUpdated}
        />
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(modalTree, document.body) : modalTree;
};
