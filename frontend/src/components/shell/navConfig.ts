import {
  ApartmentOutlined, AuditOutlined, CheckCircleOutlined, CloudServerOutlined, ClusterOutlined, CodeOutlined,
  DesktopOutlined, FileProtectOutlined, FundProjectionScreenOutlined, KeyOutlined, SafetyCertificateOutlined,
  SettingOutlined, UserOutlined
} from '@ant-design/icons';
import type { UserMe } from '../../auth/AuthContext';

export const legacyRoutes: Record<string, string> = {
  '/assets': '/workspace/assets', '/workflow': '/workspace/requests', '/sessions': '/workspace/sessions',
  '/accounts': '/console/accounts', '/tenancy': '/console/tenancy', '/ssh-ca': '/console/ssh-ca',
  '/audits': '/console/audits', '/jobs': '/console/jobs', '/settings': '/console/settings'
};

const consoleMenus = new Set(['accounts', 'workflows', 'tenancy', 'audits', 'settings', 'rbac']);

export function canAccessConsole(user: UserMe | null, permissions: string[]) {
  return !!user && (user.is_superuser || permissions.includes('admin') ||
    (user.menu_permissions ?? []).some(key => consoleMenus.has(key)));
}

export function navigation(user: UserMe, permissions: string[]) {
  const menus = user.menu_permissions ?? [];
  const admin = user.is_superuser || permissions.includes('admin');
  const has = (key: string) => menus.includes(key);
  const workspace = [
    ['access', 'assets', '/workspace/assets', CloudServerOutlined, has('assets')],
    ['access', 'requests', '/workspace/requests', FileProtectOutlined, has('workflows')],
    ['access', 'sessions', '/workspace/sessions', DesktopOutlined, has('sessions')],
    ['personal', 'profile', '/workspace/profile', UserOutlined, true]
  ] as const;
  const consoleItems = [
    ['inventory', 'manage', '/console/assets', ClusterOutlined, has('assets') && admin],
    ['inventory', 'accounts', '/console/accounts', KeyOutlined, has('accounts')],
    ['inventory', 'ca', '/console/ssh-ca', SafetyCertificateOutlined, has('settings')],
    ['governance', 'approvals', '/console/approvals', CheckCircleOutlined, has('workflows')],
    ['governance', 'monitor', '/console/sessions', FundProjectionScreenOutlined,
      has('sessions') && (admin || has('audits') || permissions.includes('audit:read'))],
    ['governance', 'jobs', '/console/jobs', CodeOutlined, has('workflows')],
    ['compliance', 'audits', '/console/audits', AuditOutlined, has('audits')],
    ['administration', 'tenancy', '/console/tenancy', ApartmentOutlined, has('tenancy')],
    ['administration', 'settings', '/console/settings', SettingOutlined, has('settings') || has('rbac')]
  ] as const;
  const allowed = canAccessConsole(user, permissions) ? consoleItems.filter(item => item[4]) : [];
  const landing = ['manage', 'approvals', 'audits', 'settings'].map(key => allowed.find(item => item[1] === key)).find(Boolean);
  return {
    workspace: workspace.filter(item => item[4]),
    console: allowed,
    consoleHome: landing?.[2] ?? allowed[0]?.[2]
  };
}

export type Navigation = ReturnType<typeof navigation>;
export type SpaceName = 'workspace' | 'console';
