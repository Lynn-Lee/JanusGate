import { createContext, createElement, useContext, useLayoutEffect, useMemo, useState, type ReactNode } from 'react';
import zh from './locales/zh-CN';
import en from './locales/en-US';
import type { Locale, Translate } from './types';
import { syncLocale } from './format';

export type * from './types';

const messages: Record<Locale, typeof zh> = { 'zh-CN': zh, 'en-US': en };

export function translator(locale: Locale): Translate {
  return (key, values) => messages[locale][key].replace(/{{(\w+)}}/g, (_, name) => String(values?.[name] ?? ''));
}

function initialLocale(): Locale {
  const saved = localStorage.getItem('jg.locale');
  if (saved === 'zh-CN' || saved === 'en-US') return saved;
  return !navigator.language || navigator.language.startsWith('zh') ? 'zh-CN' : 'en-US';
}

const I18n = createContext<{ locale: Locale; setLocale: (value: Locale) => void; t: Translate }>({
  locale: 'zh-CN', setLocale: () => {}, t: translator('zh-CN')
});

export function I18nProvider({ children }: { children: ReactNode }) {
  const [locale, setLocale] = useState(initialLocale);
  useLayoutEffect(() => {
    syncLocale(locale);
    localStorage.setItem('jg.locale', locale);
  }, [locale]);
  const value = useMemo(() => ({ locale, setLocale, t: translator(locale) }), [locale]);
  return createElement(I18n.Provider, { value }, children);
}

export const useI18n = () => useContext(I18n);
