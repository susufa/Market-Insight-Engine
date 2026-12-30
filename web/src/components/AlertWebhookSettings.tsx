import React, { useEffect, useState } from 'react';
import { Bell, Send, Save } from 'lucide-react';
import {
  fetchAlertWebhookSettings,
  testAlertWebhookSettings,
  updateAlertWebhookSettings,
  type AlertWebhookSettings as WebhookCfg,
} from '../api';
import { useI18n } from '../i18n/I18nContext';
import { emitToast } from '../hooks/useToast';

export const AlertWebhookSettings: React.FC = () => {
  const { t } = useI18n();
  const [cfg, setCfg] = useState<WebhookCfg | null>(null);
  const [enabled, setEnabled] = useState(false);
  const [channel, setChannel] = useState<'dingtalk' | 'feishu' | 'telegram' | 'bark'>('dingtalk');
  const [urlDraft, setUrlDraft] = useState('');
  const [secretDraft, setSecretDraft] = useState('');
  const [chatId, setChatId] = useState('');
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void fetchAlertWebhookSettings()
      .then((res) => {
        setCfg(res);
        setEnabled(res.enabled);
        setChannel(res.channel);
        setChatId(res.chat_id || '');
      })
      .catch(() => { /* ignore */ });
  }, []);

  const handleSave = async () => {
    setBusy(true);
    try {
      const payload: Record<string, unknown> = { enabled, channel, chat_id: chatId };
      if (urlDraft.trim()) payload.url = urlDraft.trim();
      if (secretDraft.trim()) payload.secret = secretDraft.trim();
      const updated = await updateAlertWebhookSettings(payload);
      setCfg(updated);
      setUrlDraft('');
      setSecretDraft('');
      emitToast({ variant: 'success', message: t('alert.webhookSaved') });
    } catch (err) {
      emitToast({ variant: 'error', message: err instanceof Error ? err.message : String(err) });
    } finally {
      setBusy(false);
    }
  };

  const handleTest = async () => {
    setBusy(true);
    try {
      const res = await testAlertWebhookSettings();
      emitToast({
        variant: res.sent ? 'success' : 'error',
        message: res.sent
          ? t('alert.webhookTestSent')
          : t('alert.webhookTestFailed', { detail: res.error || res.skipped || 'unknown' }),
      });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="moss-card p-4 gap-3 mt-3" data-testid="alert-webhook-settings">
      <div className="flex items-center gap-2 border-b border-[var(--line)] pb-2">
        <Bell size={15} />
        <span className="text-[length:var(--text-md)] font-semibold">{t('alert.webhookTitle')}</span>
      </div>
      <p className="text-[length:var(--text-xs)] text-[var(--ink-muted)]">{t('alert.webhookPrivacy')}</p>
      <label className="flex items-center gap-2 text-[length:var(--text-xs)]">
        <input type="checkbox" className="checkbox" checked={enabled} onChange={(e) => setEnabled(e.target.checked)} />
        <span>{t('alert.webhookEnable')}</span>
      </label>
      <div className="grid grid-cols-2 gap-2">
        <label className="field">
          <span className="eyebrow">{t('alert.webhookChannel')}</span>
          <select className="select" value={channel} onChange={(e) => setChannel(e.target.value as WebhookCfg['channel'])}>
            <option value="dingtalk">DingTalk</option>
            <option value="feishu">Feishu</option>
            <option value="telegram">Telegram</option>
            <option value="bark">Bark</option>
          </select>
        </label>
        {channel === 'telegram' && (
          <label className="field">
            <span className="eyebrow">Chat ID</span>
            <input type="text" className="input" value={chatId} onChange={(e) => setChatId(e.target.value)} />
          </label>
        )}
      </div>
      <label className="field">
        <span className="eyebrow">{t('alert.webhookUrl')} {cfg?.has_url ? `(${cfg.url_preview})` : ''}</span>
        <input type="password" className="input" placeholder="https://..." value={urlDraft} onChange={(e) => setUrlDraft(e.target.value)} />
      </label>
      <label className="field">
        <span className="eyebrow">{t('alert.webhookSecret')} {cfg?.has_secret ? `(${cfg.secret_preview})` : `(${t('alert.webhookOptional')})`}</span>
        <input type="password" className="input" placeholder="SEC..." value={secretDraft} onChange={(e) => setSecretDraft(e.target.value)} />
      </label>
      <div className="flex items-center justify-end gap-2">
        <button type="button" className="btn btn--ghost" disabled={busy || !cfg?.has_url} onClick={() => void handleTest()}>
          <Send size={12} /> {t('alert.webhookTest')}
        </button>
        <button type="button" className="btn btn--primary" disabled={busy} onClick={() => void handleSave()}>
          <Save size={12} /> {t('alert.webhookSave')}
        </button>
      </div>
    </div>
  );
};
