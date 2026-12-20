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

const domainErrors = new Map<string, TranslationKey>([
  ['PLATFORM_IN_USE', 'errors.api.platformUsed'], ['PLATFORM_EXISTS', 'errors.api.platformExists'],
  ['PLATFORM_DISABLED', 'errors.api.platformDisabled'], ['SUPER_ADMIN_REQUIRED', 'errors.api.superAdmin'],
  ['INVALID_PROTOCOLS', 'errors.api.protocols'], ['ASSET_IN_USE', 'errors.api.assetUsed'],
  ['EMAIL_EXISTS', 'errors.api.email'], ['USERNAME_EXISTS', 'errors.api.username'],
  ['USER_SELF_PROTECTED', 'errors.api.self'], ['LAST_SUPER_ADMIN', 'errors.api.last'],
  ['PASSWORD_POLICY_REJECTED', 'errors.api.password'], ['RESET_EMAIL_MFA_FIRST', 'errors.api.mfa'],
  ['ROLE_ALREADY_EXISTS', 'errors.rbac.roleExists'], ['BINDING_ALREADY_EXISTS', 'errors.rbac.bindingExists'],
  ['ROLE_HAS_BINDINGS', 'console.roles.hasBindings'], ['BUILTIN_ROLE_IMMUTABLE', 'console.roles.builtinImmutable'],
  ['ASSET_TYPE_NOT_FOUND', 'errors.api.type']
]);

export function errorText(error: Partial<ApiError>, locale: Locale) {
  const t = translator(locale);
  const { message, status = 0, code = '' } = error;
  const domain = domainErrors.get(String(error.detail)) ?? domainErrors.get(code) ?? domainErrors.get(message ?? '');
  if (domain) return t(domain);
  if (locale === 'zh-CN') return message || t('common.state.error');
  if (status >= 500 && status < 600) return t('errors.api.service');
  const key = errorKeys.get(code) ?? errorKeys.get(status);
  if (key) return t(key);
  return message && !/\p{Script=Han}/u.test(message) ? message : t('common.state.error');
}
