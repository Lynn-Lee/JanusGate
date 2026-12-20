import { Tag } from 'antd';
import type { Translate } from '../../i18n';

export type AdminUser = {
  id: number;
  username: string;
  display_name: string;
  email: string;
  auth_type: string;
  is_active: boolean;
  security_key_count: number;
  mfa_method: string | null;
  mfa_method_after_security_key_clear: string | null;
};

const SOURCE_LABEL: Record<string, string> = {
  ldap: 'LDAP',
  oidc: 'OIDC',
  oauth2: 'OAuth2',
  saml: 'SAML',
  cas: 'CAS',
  radius: 'RADIUS'
};

export function sourceLabel(authType: string, t: Translate) {
  if (authType === 'local') {
    return t('console.users.local');
  }
  return <Tag>{SOURCE_LABEL[authType] ?? authType}</Tag>;
}

/** 只展示接口给出的当前方式，不在浏览器里重算优先级。 */
export function mfaLabel(user: AdminUser, t: Translate): string {
  if (user.mfa_method === 'security_key') {
    return t('console.users.keys', { count: user.security_key_count });
  }
  if (user.mfa_method === 'totp') {
    return 'TOTP';
  }
  if (user.mfa_method === 'sms') {
    return t('console.audit.sms');
  }
  if (user.mfa_method === 'email') {
    return t('console.audit.email');
  }
  return '—';
}

export function fallbackSentence(method: string | null, t: Translate): string {
  if (method === 'totp') {
    return t('console.users.totp');
  }
  if (method === 'sms') {
    return t('console.users.sms');
  }
  if (method === 'email') {
    return t('console.users.email');
  }
  return t('console.users.noMfa');
}
