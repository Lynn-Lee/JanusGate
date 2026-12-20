import dayjs from 'dayjs';
import 'dayjs/locale/zh-cn';
import type { Locale } from './types';

export function syncLocale(locale: Locale) {
  document.documentElement.lang = locale;
  dayjs.locale(locale === 'zh-CN' ? 'zh-cn' : 'en');
}

export function relativeTime(ms: number, locale: Locale) {
  const [length, unit] = Math.abs(ms) >= 86400000 ? [86400000, 'day'] as const
    : Math.abs(ms) >= 3600000 ? [3600000, 'hour'] as const
    : Math.abs(ms) >= 60000 ? [60000, 'minute'] as const : [1000, 'second'] as const;
  return new Intl.RelativeTimeFormat(locale, { style: locale === 'en-US' ? 'narrow' : 'long' })
    .format(Math.round(ms / length), unit);
}
