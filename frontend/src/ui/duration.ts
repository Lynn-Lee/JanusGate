import type { Translate } from '../i18n';

export function duration(seconds: number, t: Translate) {
  if (seconds % 3600 === 0) return t('common.duration.hours', { count: seconds / 3600 });
  if (seconds % 60 === 0) return t('common.duration.minutes', { count: seconds / 60 });
  return t('common.duration.seconds', { count: seconds });
}
