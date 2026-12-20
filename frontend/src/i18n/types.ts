import type zh from './locales/zh-CN';

export type Locale = 'zh-CN' | 'en-US';
export type TranslationKey = keyof typeof zh;
export type Translate = (key: TranslationKey, values?: Record<string, string | number>) => string;
