import type { zhCN } from './zhCN';

export type Locale = 'zh-CN' | 'zh-TW' | 'en-US';

export const SUPPORTED_LOCALES: readonly Locale[] = ['zh-CN', 'zh-TW', 'en-US'] as const;

export type TranslationKey = keyof typeof zhCN;
export type TranslationSchema = Record<TranslationKey, string>;
