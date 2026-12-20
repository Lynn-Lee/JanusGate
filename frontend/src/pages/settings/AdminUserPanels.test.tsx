import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../../App';
import { fullPageAsyncTimeout, warmPageModules } from '../../test/warmPages';

const me = {
  id: 1,
  username: 'admin',
  display_name: '管理员',
  email: 'admin@example.com',
  is_superuser: true,
  totp_enabled: false,
  permissions: ['admin'],
  menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings']
};

const users = [
  {
    id: 1,
    username: 'admin',
    display_name: '管理员',
    email: 'admin@example.com',
    auth_type: 'local',
    is_active: true,
    security_key_count: 2,
    mfa_method: 'security_key',
    mfa_method_after_security_key_clear: 'totp'
  },
  {
    id: 2,
    username: 'ldap-alice',
    display_name: '目录爱丽丝',
    email: 'alice@ldap.test',
    auth_type: 'ldap',
    is_active: true,
    security_key_count: 2,
    mfa_method: 'security_key',
    mfa_method_after_security_key_clear: 'totp'
  },
  {
    id: 3,
    username: 'bob',
    display_name: '',
    email: '',
    auth_type: 'local',
    is_active: false,
    security_key_count: 1,
    mfa_method: 'security_key',
    mfa_method_after_security_key_clear: null
  },
  {
    id: 4,
    username: 'cara',
    display_name: '卡拉',
    email: 'cara@example.test',
    auth_type: 'oidc',
    is_active: true,
    security_key_count: 0,
    mfa_method: 'email',
    mfa_method_after_security_key_clear: 'email'
  }
];

function installFetch(options?: { failClear?: boolean; currentUser?: typeof me }) {
  const current = options?.currentUser ?? me;
  const calls: { url: string; method: string; body?: string }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) return Response.json(current);
    if (url.includes('/api/v1/admin/users/') && url.includes('/security-keys/clear')) {
      if (options?.failClear) return Response.json({ detail: '失败' }, { status: 500 });
      return Response.json({ cleared: 2, other_mfa_remaining: true });
    }
    if (url.includes('/api/v1/admin/users/')) {
      const parsed = new URL(url, 'http://localhost');
      const q = parsed.searchParams.get('q') ?? '';
      const offset = Number(parsed.searchParams.get('offset') ?? '0');
      const matched = q ? users.filter((item) => item.username.includes(q) || item.email.includes(q)) : users;
      return Response.json({
        items: matched.slice(offset, offset + 50),
        total: q ? matched.length : 60,
        limit: 50,
        offset
      });
    }
    if (url.endsWith('/health')) return Response.json({ status: 'ok', version: '0.1.0' });
    if (url.includes('/api/v1/zones/gateway-candidates/')) return Response.json([]);
    if (url.includes('/api/v1/assets/')) return Response.json([]);
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

fullPageAsyncTimeout();

beforeAll(async () => {
  await warmPageModules();
}, 30_000);

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

async function confirmClearKeys() {
  const dialog = within(await screen.findByRole('dialog'));
  const submit = dialog.getByRole('button', { name: '清除' });
  await userEvent.type(dialog.getByLabelText('操作理由'), '设备遗失');
  expect(submit).toBeDisabled();
  await userEvent.type(dialog.getByLabelText('请输入 ldap-alice 以确认'), 'ldap-alice');
  expect(submit).toBeEnabled();
  await userEvent.click(submit);
}

describe('admin user list', () => {
  it('lists users and only offers clearing someone else keys', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    const titles = () =>
      [...document.querySelectorAll('.ant-card-head-title')].map((node) => node.textContent);
    await waitFor(() => expect(titles().indexOf('用户')).toBeGreaterThanOrEqual(0));
    expect(titles().indexOf('用户')).toBeLessThan(titles().indexOf('用户组'));

    const panel = within(document.getElementById('settings-admins')!);
    const self = await panel.findByRole('row', { name: /admin/ });
    expect(within(self).getByText('（你）')).toBeInTheDocument();
    expect(within(self).getByText('本地')).toBeInTheDocument();
    expect(within(self).getByText('启用中')).toBeInTheDocument();
    expect(within(self).getByText('安全密钥 ×2')).toBeInTheDocument();
    expect(within(self).queryByRole('button', { name: '清除安全密钥' })).not.toBeInTheDocument();

    const ldap = panel.getByRole('row', { name: /ldap-alice/ });
    expect(within(ldap).getByText('LDAP')).toBeInTheDocument();
    expect(within(ldap).getByText('目录爱丽丝')).toBeInTheDocument();
    expect(within(ldap).queryByText('密码由 LDAP 目录管理')).not.toBeInTheDocument();
    expect(within(ldap).getByRole('button', { name: '清除安全密钥' })).toBeInTheDocument();

    const bob = panel.getByRole('row', { name: /bob/ });
    expect(within(bob).getAllByText('—')).toHaveLength(2);
    expect(within(bob).getByText('已停用')).toBeInTheDocument();

    const cara = panel.getByRole('row', { name: /cara/ });
    expect(within(cara).getByText('OIDC')).toBeInTheDocument();
    expect(within(cara).getByText('邮件')).toBeInTheDocument();
    expect(within(cara).queryByRole('button', { name: '清除安全密钥' })).not.toBeInTheDocument();
    expect(screen.queryByText('重置本地密码')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /重置.*密码/ })).not.toBeInTheDocument();

    await userEvent.click(within(ldap).getByRole('button', { name: '清除安全密钥' }));
    expect(await screen.findByText('将清除 ldap-alice 的 2 把安全密钥。')).toBeInTheDocument();
    expect(screen.getByText('清除后，该用户登录将改用 TOTP 验证。')).toBeInTheDocument();
    expect(screen.getByText('请先确认对方身份。')).toBeInTheDocument();
    await confirmClearKeys();
    await waitFor(() => expect(screen.getByText('已清除')).toBeInTheDocument());
    expect(calls.some((call) => call.method === 'POST' && call.url.includes('/api/v1/admin/users/2/security-keys/clear') && call.body === '{"confirm":true}')).toBe(true);
    await waitFor(() =>
      expect(calls.filter((call) => call.url.includes('/api/v1/admin/users/?')).length).toBeGreaterThan(1)
    );

    await userEvent.click(within(bob).getByRole('button', { name: '清除安全密钥' }));
    expect(await screen.findByText('将清除 bob 的 1 把安全密钥。')).toBeInTheDocument();
    expect(screen.getByText('清除后该用户将没有二次验证。')).toBeInTheDocument();
  }, 20_000);

  it('shows an empty search result and a clear failure', async () => {
    const { fetchMock } = installFetch({ failClear: true });
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/settings');
    render(<App />);

    const search = await screen.findByPlaceholderText('搜索用户名、显示名或邮箱');
    await userEvent.type(search, '没有这个人{enter}');
    expect(await screen.findByText('没有匹配的用户')).toBeInTheDocument();

    await userEvent.clear(search);
    const panel = within(document.getElementById('settings-admins')!);
    const ldap = await panel.findByRole('row', { name: /ldap-alice/ });
    await userEvent.click(within(ldap).getByRole('button', { name: '清除安全密钥' }));
    await confirmClearKeys();
    expect(await screen.findByText('清除失败')).toBeInTheDocument();
  }, 20_000);

  it('hides the user list without admin', async () => {
    const { fetchMock } = installFetch({
      currentUser: {
        ...me,
        id: 2,
        username: 'bob',
        display_name: '普通用户',
        is_superuser: false,
        permissions: ['acl:read']
      }
    });
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText('运行时状态')).toBeInTheDocument());
    const titles = [...document.querySelectorAll('.ant-card-head-title')].map((node) => node.textContent);
    expect(titles).not.toContain('用户');
    expect(fetchMock.mock.calls.map((call) => String(call[0])).some((url) => url.includes('/api/v1/admin/users/'))).toBe(false);
  }, 20_000);
});
