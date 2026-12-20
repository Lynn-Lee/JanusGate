import type { ApiError } from '../api/client';
import { translator, type Locale, type TranslationKey } from './index';

const errorKeys = new Map<string | number, TranslationKey>([
  ['INVALID_CREDENTIALS', 'errors.auth.credentials'],
  ['ACCOUNT_DISABLED', 'errors.auth.disabled'],
  ['UNAUTHORIZED', 'errors.auth.expired'], [401, 'errors.auth.expired'],
  ['FORBIDDEN', 'errors.api.forbidden'], [403, 'errors.api.forbidden'],
  ['NOT_FOUND', 'errors.api.missing'], [404, 'errors.api.missing'],
  ['VALIDATION_ERROR', 'errors.api.invalid'], [422, 'errors.api.invalid'],
  ['RATE_LIMITED', 'errors.api.rateLimited'], [429, 'errors.api.rateLimited'],
  ['SERVICE_UNAVAILABLE', 'errors.api.service']
]);

export function errorText(error: Partial<ApiError>, locale: Locale) {
  const t = translator(locale);
  const { message, status = 0, code = '' } = error;
  if (locale === 'zh-CN') return message || t('common.state.error');
  if (status >= 500 && status < 600) return t('errors.api.service');
  const key = errorKeys.get(code) ?? errorKeys.get(status);
  if (key) return t(key);
  return message && !/\p{Script=Han}/u.test(message) ? message : t('common.state.error');
}
