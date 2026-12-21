import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout, warmPageModules } from '../test/warmPages';

const superuser = {
  id: 1,
  username: 'admin',
  display_name: '管理员',
  email: 'admin@example.com',
  is_superuser: true,
  totp_enabled: false,
  menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings']
};

const limited = {
  id: 2,
  username: 'bob',
  display_name: '普通用户',
  email: 'bob@example.com',
  is_superuser: false,
  totp_enabled: false,
  permissions: [],
  menu_permissions: ['dashboard', 'assets', 'sessions', 'settings']
};

function installFetch(user: typeof superuser | typeof limited) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
      }
      if (url.endsWith('/api/v1/auth/me')) return Response.json(user);
      if (url.endsWith('/api/v1/auth/oidc/settings')) {
        return Response.json({ enabled: false, display_name: '', issuer_url: '', client_id: '', client_secret_configured: false, scopes: '', callback_url: '' });
      }
      if (url.endsWith('/api/v1/auth/oauth2/settings')) {
        return Response.json({ enabled: false, display_name: '', authorization_endpoint: '', token_endpoint: '', userinfo_endpoint: '', client_id: '', client_secret_configured: false, scopes: '', callback_url: '' });
      }
      if (url.endsWith('/api/v1/auth/radius/settings')) {
        return Response.json({ enabled: false, host: '', port: 1812, timeout_seconds: 5, nas_identifier: '', secret_configured: false });
      }
      if (url.endsWith('/api/v1/governance/leak-passwords')) {
        return Response.json({ items: [], total: 0, builtin_count: 0 });
      }
      if (url.endsWith('/api/v1/admin/users/')) {
        return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
      }
      if (url.endsWith('/api/v1/zones/gateway-candidates/')) return Response.json([]);
      if (url.endsWith('/api/v1/assets/') ) return Response.json([]);
      if (url.endsWith('/health')) return Response.json({ status: 'ok', version: '0.1.0' });
      return Response.json({ items: [], total: 0 });
    })
  );
}

fullPageAsyncTimeout();

beforeAll(async () => {
  await warmPageModules();
}, 30_000);

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  history.pushState(null, '', '/settings');
  Element.prototype.scrollIntoView = vi.fn();
});

describe('Settings navigation', () => {
  it('mounts only the selected section and follows the URL', async () => {
    installFetch(superuser);
    render(<App />);
    const nav = await screen.findByRole('navigation', { name: '设置分区导航' });
    const entries = within(nav).getAllByRole('menuitem');
    expect(entries).toHaveLength(9);
    expect(await screen.findByText('系统运行状态')).toBeVisible();
    expect(screen.queryByText(/JWT Bearer|SQLAlchemy/)).toBeNull();
    expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('/oidc/'))).toBe(false);
    await userEvent.click(entries[1]);
    await waitFor(() => expect(location.search).toBe('?section=sso'));
    expect(await screen.findByRole('tab', { name: 'OIDC' })).toBeVisible();
    expect(screen.queryByText('系统运行状态')).toBeNull();
    await userEvent.click(screen.getByRole('tab', { name: 'CAS' }));
    expect(await screen.findByLabelText('Server URL')).toBeVisible();
    await userEvent.click(screen.getByRole('tab', { name: 'SAML 2.0' }));
    expect(await screen.findByLabelText('SSO URL')).toBeVisible();
    await userEvent.click(entries[7]);
    expect(await screen.findByRole('tab', { name: '通知投递报表' })).toBeVisible();
    expect(screen.getAllByRole('button', { name: /./ })).toHaveLength(screen.getAllByRole('button').length);
  }, 20000);

  it('keeps unauthorized sections unmounted even for a deep link', async () => {
    installFetch(limited);
    history.pushState(null, '', '/console/settings?section=sso');
    render(<App />);
    const nav = await screen.findByRole('navigation', { name: '设置分区导航' });
    expect(within(nav).getAllByRole('menuitem')).toHaveLength(1);
    expect(screen.queryByRole('tab', { name: 'OIDC' })).toBeNull();
    expect(await screen.findByText('系统运行状态')).toBeVisible();
  });
});
