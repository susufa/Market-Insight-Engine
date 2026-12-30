import React, { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from 'react';
import { createRequestGuard } from '../lib/requestGuard';
import { SUPPORTED_LOCALES, type Locale, type TranslationKey, type TranslationSchema } from './types';
import { zhCN } from './zhCN';

export const LANG_STORAGE_KEY = 'mie.lang';

/**
 * Runtime dictionary cache.
 * Only `zh-CN` is statically bundled so initial load skips ~61.7 kB gzip of
 * unselected locales (`F02`). `zh-TW` and `en-US` load lazily on demand.
 */
export const DICTIONARIES: Partial<Record<Locale, TranslationSchema>> & { 'zh-CN': TranslationSchema } = {
  'zh-CN': zhCN,
};

const _inflightLoads = new Map<Locale, Promise<TranslationSchema>>();

/** Lazily load a locale dictionary chunk; caches on success and throws on failure. */
export async function loadLocaleDictionary(locale: Locale): Promise<TranslationSchema> {
  const cached = DICTIONARIES[locale];
  if (cached) return cached;
  const inflight = _inflightLoads.get(locale);
  if (inflight) return inflight;

  const loader =
    locale === 'zh-TW'
      ? import('./zhTW').then((m) => m.zhTW)
      : locale === 'en-US'
        ? import('./enUS').then((m) => m.enUS)
        : Promise.resolve(zhCN);

  const promise = loader
    .then((dict) => {
      DICTIONARIES[locale] = dict;
      return dict;
    })
    .finally(() => {
      _inflightLoads.delete(locale);
    });
  _inflightLoads.set(locale, promise);
  return promise;
}

export function isSupportedLocale(value: unknown): value is Locale {
  return typeof value === 'string' && (SUPPORTED_LOCALES as readonly string[]).includes(value);
}

export function getStoredLocale(): Locale {
  try {
    if (typeof window !== 'undefined' && typeof window.localStorage !== 'undefined') {
      const saved = window.localStorage.getItem(LANG_STORAGE_KEY);
      if (isSupportedLocale(saved)) {
        return saved;
      }
    }
  } catch {
    /* ignore storage unavailability */
  }
  return 'zh-CN';
}

export function formatMessage(
  template: string,
  params?: Record<string, string | number>,
): string {
  if (!params) return template;
  return template.replace(/\{([a-zA-Z0-9_]+)\}/g, (match, key: string) => {
    const val = params[key];
    return val !== undefined && val !== null ? String(val) : match;
  });
}

export function translate(
  locale: Locale,
  key: TranslationKey,
  params?: Record<string, string | number>,
): string {
  const dict = DICTIONARIES[locale] ?? DICTIONARIES['zh-CN'];
  const template = dict[key] ?? DICTIONARIES['zh-CN'][key] ?? String(key);
  return formatMessage(template, params);
}

export interface LocaleLoadError {
  failedLocale: Locale;
  message: string;
}

interface I18nContextValue {
  locale: Locale;
  setLocale: (next: Locale) => void;
  t: (key: TranslationKey, params?: Record<string, string | number>) => string;
  localeError?: LocaleLoadError | null;
  retryLocale?: () => void;
}

const I18nContext = createContext<I18nContextValue>({
  locale: 'zh-CN',
  setLocale: () => {},
  t: (key, params) => translate('zh-CN', key, params),
  localeError: null,
  retryLocale: () => {},
});

export const I18nProvider: React.FC<{ children: React.ReactNode }> = ({ children }) => {
  const [locale, setLocaleState] = useState<Locale>(getStoredLocale);
  const [, setDictVersion] = useState(0);
  const [localeError, setLocaleError] = useState<LocaleLoadError | null>(null);
  const mountedRef = useRef(true);
  const localeGuardRef = useRef(createRequestGuard());
  const activeLocaleRef = useRef<Locale>(locale);
  activeLocaleRef.current = locale;

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      localeGuardRef.current.abort();
    };
  }, []);

  const applyLocale = useCallback((next: Locale) => {
    activeLocaleRef.current = next;
    setLocaleState(next);
    setLocaleError(null);
    if (typeof document !== 'undefined') {
      document.documentElement.lang = next;
      document.title = translate(next, 'app.documentTitle');
    }
    try {
      window.localStorage.setItem(LANG_STORAGE_KEY, next);
    } catch {
      /* ignore private mode */
    }
  }, []);

  const setLocale = useCallback(
    (next: Locale) => {
      if (!isSupportedLocale(next)) return;
      // Always advance sequence guard, even when dictionary is already cached (UI08).
      const ticket = localeGuardRef.current.next(next);
      if (DICTIONARIES[next]) {
        applyLocale(next);
        return;
      }
      // Expired chunks still populate DICTIONARIES cache, but never hijack active UI.
      void loadLocaleDictionary(next)
        .then(() => {
          if (!mountedRef.current || !localeGuardRef.current.isCurrent(ticket.token, next)) {
            return;
          }
          setDictVersion((v) => v + 1);
          applyLocale(next);
        })
        .catch((err) => {
          const msg = err instanceof Error ? err.message : String(err);
          console.warn(
            `Failed to load locale bundle "${next}", keeping "${activeLocaleRef.current}":`,
            err,
          );
          if (mountedRef.current && localeGuardRef.current.isCurrent(ticket.token, next)) {
            setLocaleError({ failedLocale: next, message: msg });
          }
        });
    },
    [applyLocale],
  );

  const retryLocale = useCallback(() => {
    if (localeError) {
      setLocale(localeError.failedLocale);
    }
  }, [localeError, setLocale]);

  useEffect(() => {
    if (DICTIONARIES[locale]) {
      if (typeof document !== 'undefined') {
        document.documentElement.lang = locale;
        document.title = translate(locale, 'app.documentTitle');
      }
      return;
    }
    const ticket = localeGuardRef.current.next(locale);
    void loadLocaleDictionary(locale)
      .then(() => {
        if (!mountedRef.current || !localeGuardRef.current.isCurrent(ticket.token, locale)) {
          return;
        }
        setDictVersion((v) => v + 1);
        setLocaleError(null);
        if (typeof document !== 'undefined') {
          document.documentElement.lang = locale;
          document.title = translate(locale, 'app.documentTitle');
        }
      })
      .catch((err) => {
        console.warn(`Failed to load initial locale "${locale}", falling back to zh-CN:`, err);
        if (mountedRef.current && localeGuardRef.current.isCurrent(ticket.token, locale)) {
          const msg = err instanceof Error ? err.message : String(err);
          setLocaleError({ failedLocale: locale, message: msg });
          applyLocale('zh-CN');
        }
      });
  }, [locale, applyLocale]);

  const t = useCallback(
    (key: TranslationKey, params?: Record<string, string | number>) =>
      translate(locale, key, params),
    [locale],
  );

  const value = useMemo<I18nContextValue>(
    () => ({ locale, setLocale, t, localeError, retryLocale }),
    [locale, setLocale, t, localeError, retryLocale],
  );

  return <I18nContext.Provider value={value}>{children}</I18nContext.Provider>;
};

export function useI18n(): I18nContextValue {
  return useContext(I18nContext);
}
