import { describe, expect, it } from 'vitest';
import {
  DICTIONARIES,
  LANG_STORAGE_KEY,
  formatMessage,
  getStoredLocale,
  isSupportedLocale,
  translate,
} from '../../i18n/I18nContext';
import { SUPPORTED_LOCALES } from '../../i18n/types';
import { parseApiError } from '../errorMessages';

function extractPlaceholders(text: string): string[] {
  const matches = Array.from(text.matchAll(/\{([a-zA-Z0-9_]+)\}/g)).map((m) => m[1]);
  return Array.from(new Set(matches)).sort();
}

describe('i18n dictionaries and runtime helpers', () => {
  it('defines exact key parity and non-empty strings across zh-CN, zh-TW, and en-US', () => {
    expect(SUPPORTED_LOCALES).toEqual(['zh-CN', 'zh-TW', 'en-US']);
    const baseKeys = Object.keys(DICTIONARIES['zh-CN']).sort();
    expect(baseKeys.length).toBeGreaterThan(250);

    for (const locale of SUPPORTED_LOCALES) {
      const dict = DICTIONARIES[locale];
      const keys = Object.keys(dict).sort();
      expect(keys).toEqual(baseKeys);

      for (const key of baseKeys) {
        const val = dict[key as keyof typeof dict];
        expect(typeof val).toBe('string');
        expect(val.trim().length, `${locale}.${key} must not be empty`).toBeGreaterThan(0);

        const baseVars = extractPlaceholders(DICTIONARIES['zh-CN'][key as keyof typeof dict]);
        const localeVars = extractPlaceholders(val);
        expect(localeVars, `${locale}.${key} placeholders must match zh-CN`).toEqual(baseVars);
      }
    }
  });

  it('defaults to zh-CN safely in non-browser or empty storage environments', () => {
    expect(LANG_STORAGE_KEY).toBe('mie.lang');
    expect(getStoredLocale()).toBe('zh-CN');
    expect(isSupportedLocale('zh-CN')).toBe(true);
    expect(isSupportedLocale('zh-TW')).toBe(true);
    expect(isSupportedLocale('en-US')).toBe(true);
    expect(isSupportedLocale('fr-FR')).toBe(false);
  });

  it('interpolates named parameters across all three locales cleanly', () => {
    expect(formatMessage('Hello {name}, {count} items', { name: 'MIE', count: 6 })).toBe(
      'Hello MIE, 6 items',
    );
    expect(translate('zh-CN', 'pred.cooldownBtn', { seconds: 1 })).toBe('冷却 1s');
    expect(translate('zh-TW', 'pred.cooldownBtn', { seconds: 1 })).toBe('冷卻 1s');
    expect(translate('en-US', 'pred.cooldownBtn', { seconds: 1 })).toBe('Wait 1s');
  });

  it('localizes API error catalog messages accurately by localeOverride', () => {
    const sampleErr = { code: 'RATE_LIMIT_EXCEEDED', detail: 'Too fast' };
    const cn = parseApiError(sampleErr, 'zh-CN');
    const tw = parseApiError(sampleErr, 'zh-TW');
    const en = parseApiError(sampleErr, 'en-US');

    expect(cn.title).toContain('请求过于频繁');
    expect(tw.title).toContain('請求過於頻繁');
    expect(en.title).toBe('Rate Limit Exceeded');
  });
});
