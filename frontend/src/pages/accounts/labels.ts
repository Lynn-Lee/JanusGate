import type { Translate } from '../../i18n';
import type { Account } from '../types';
export const protocols = ['ssh', 'k8s', 'rdp', 'vnc', 'mysql', 'postgresql'].map((value) => ({
  value,
  label: value.toUpperCase()
}));
export const policies = ['manual', 'daily', 'weekly', 'monthly', 'quarterly'] as const;
export function policy(value: string, t: Translate) {
  const key = policies.find((k) => k === value);
  return key ? t(`console.accounts.${key}`) : value || '—';
}
export function credential(a: Account, t: Translate) {
  if (a.use_token_request) return 'TokenRequest';
  return a.credential_type
    ? t(a.credential_type === 'password' ? 'console.audit.passwordMethod' : 'console.accounts.key')
    : '—';
}
