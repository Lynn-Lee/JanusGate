import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from './App';
import { legacyRoutes } from './components/shell/navConfig';
import { fullPageAsyncTimeout, warmPageModules } from './test/warmPages';

const ALL_MENUS = ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings'];

function adminMe(overrides: Record<string, unknown> = {}) {
  return {
    id: 1,
    username: 'admin',
    display_name: '管理员',
    email: 'admin@example.com',
    is_superuser: true,
    totp_enabled: false,
    menu_permissions: ALL_MENUS,
    ...overrides
  };
}

function mockFetch() {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/oidc/login-options')) {
      return Response.json({ enabled: false, display_name: '' });
    }
    if (url.endsWith('/api/v1/auth/login') && method === 'POST') {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1', token_type: 'Bearer' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json(adminMe());
    }
    if (url.split('?')[0].endsWith('/api/v1/assets/')) {
      return Response.json([{ id: 1, name: '堡垒机资产', address: '10.0.0.10', platform_id: 1, port: 22, username: 'root', is_active: true, description: '核心主机', created_at: '2026-07-01T00:00:00Z' }]);
    }
    if (url.endsWith('/api/v1/assets/platforms')) {
      return Response.json([{ id: 1, name: 'Linux', category: 'host', protocols: '["ssh"]', is_active: true }]);
    }
    if (url.endsWith('/api/v1/asset-nodes/')) {
      return Response.json({ items: [{ id: 'node-root', tenant_id: 'default', parent_id: null, name: '根', is_root: true, ancestor_ids: [] }] });
    }
    if (url.endsWith('/api/v1/workflows/requests')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.split('?')[0].endsWith('/api/v1/workflows/grants/active')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.endsWith('/api/v1/audits/events')) {
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }
    if (url.endsWith('/health')) {
      return Response.json({ status: 'ok', version: '0.1.0' });
    }
    return Response.json({ detail: `Unhandled ${method} ${url}` }, { status: 404 });
  });
}

fullPageAsyncTimeout();

beforeAll(async () => {
  await warmPageModules();
}, 30_000);

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  history.pushState(null, '', '/');
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', mockFetch());
});

describe('JanusGate console app', () => {
  it('redirects protected routes to login and signs in to Assets', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/api/v1/auth/token/refresh')) {
          return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
        }
        return mockFetch()(input, init);
      })
    );
    history.pushState(null, '', '/assets');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '登录 JanusGate' })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'admin');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));

    expect(await screen.findByRole('heading', { name: '我的资产' })).toBeInTheDocument();
    expect(await screen.findByText('堡垒机资产')).toBeInTheDocument();
    expect(localStorage.getItem('janusgate-access-token')).toBeNull();
    expect(localStorage.getItem('janusgate-refresh-token')).toBeNull();
  });

  it('completes login through the real MFA challenge endpoint when 2FA is required', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
      }
      if (url.endsWith('/api/v1/auth/oidc/login-options')) {
        return Response.json({ enabled: false, display_name: '' });
      }
      if (url.endsWith('/api/v1/auth/login') && method === 'POST') {
        return Response.json({
          access_token: '',
          refresh_token: '',
          token_type: 'Bearer',
          requires_2fa: true,
          two_fa_token: 'mfa-challenge-token'
        });
      }
      if (url.endsWith('/api/v1/auth/login/2fa') && method === 'POST') {
        expect(JSON.parse(String(init?.body))).toEqual({
          two_fa_token: 'mfa-challenge-token',
          totp_code: '123456'
        });
        return Response.json({ access_token: 'token-2fa', refresh_token: 'refresh-2fa', token_type: 'Bearer' });
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json(adminMe({ totp_enabled: true }));
      }
      if (url.split('?')[0].endsWith('/api/v1/assets/')) {
        return Response.json([{ id: 1, name: 'MFA 资产', address: '10.0.0.11', platform_id: 1, port: 22, username: 'root', is_active: true, description: '二步登录后可见', created_at: '2026-07-01T00:00:00Z' }]);
      }
      if (url.endsWith('/api/v1/assets/platforms')) {
        return Response.json([{ id: 1, name: 'Linux', category: 'host', protocols: '["ssh"]', is_active: true }]);
      }
      if (url.endsWith('/api/v1/asset-nodes/')) {
        return Response.json({ items: [{ id: 'node-root', tenant_id: 'default', parent_id: null, name: '根', is_root: true, ancestor_ids: [] }] });
      }
      return Response.json({ detail: `Unhandled ${method} ${url}` }, { status: 404 });
    });
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/login?next=%2Fassets');

    render(<App />);

    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'admin');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));

    expect(await screen.findByRole('heading', { name: '两步验证' })).toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('动态验证码'), '123456');
    await userEvent.click(screen.getByRole('button', { name: '验证并登录' }));

    expect(await screen.findByRole('heading', { name: '我的资产' })).toBeInTheDocument();
    expect(await screen.findByText('MFA 资产')).toBeInTheDocument();
    // C-7：令牌只存内存，不落 web storage。
    expect(localStorage.getItem('janusgate-access-token')).toBeNull();
    expect(localStorage.getItem('janusgate-refresh-token')).toBeNull();
    expect(sessionStorage.getItem('janusgate-access-token')).toBeNull();
    expect(sessionStorage.getItem('janusgate-refresh-token')).toBeNull();
  });

  it('asks for the email code when login returns email MFA', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/v1/auth/token/refresh')) {
          return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
        }
        if (url.endsWith('/api/v1/auth/oidc/login-options') || url.endsWith('/api/v1/auth/oauth2/login-options')) {
          return Response.json({ enabled: false, display_name: '' });
        }
        if (url.endsWith('/api/v1/auth/login')) {
          return Response.json({
            access_token: '',
            refresh_token: '',
            requires_2fa: true,
            two_fa_token: 'email-challenge',
            mfa_method: 'email'
          });
        }
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );
    history.pushState(null, '', '/login');
    render(<App />);
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'admin');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));
    expect(await screen.findByText('我们已向您的绑定邮箱发送了 6 位验证码。')).toBeInTheDocument();
    expect(screen.getByLabelText('邮件验证码')).toBeInTheDocument();
    expect(screen.queryByText('654321')).not.toBeInTheDocument();
  });

  it('asks for the SMS code when login returns SMS MFA', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/v1/auth/token/refresh')) {
          return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
        }
        if (url.endsWith('/api/v1/auth/oidc/login-options') || url.endsWith('/api/v1/auth/oauth2/login-options')) {
          return Response.json({ enabled: false, display_name: '' });
        }
        if (url.endsWith('/api/v1/auth/login')) {
          return Response.json({
            access_token: '',
            refresh_token: '',
            requires_2fa: true,
            two_fa_token: 'sms-challenge',
            mfa_method: 'sms'
          });
        }
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );
    history.pushState(null, '', '/login');
    render(<App />);
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'admin');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));
    expect(await screen.findByText('我们已向您的绑定手机发送了 6 位验证码。')).toBeInTheDocument();
    expect(screen.getByLabelText('短信验证码')).toBeInTheDocument();
  });

  it('restores the session from cookie and renders the full admin navigation', async () => {
    history.pushState(null, '', '/assets');
    render(<App />);

    await waitFor(() => expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument());
    expect(await screen.findByRole('menuitem', { name: /资产/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: '控制台' }));
    await waitFor(() => expect(localStorage.getItem('jg.lastSpace')).toBe('console'));
    expect(screen.getByRole('menuitem', { name: /账号与凭据/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /会话/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /工单审批中心/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /多租户/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /SSH 证书管理/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /审计日志/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /作业中心/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /系统设置/ })).toBeInTheDocument();
    expect(screen.queryByText('Phase 3 MVP')).not.toBeInTheDocument();
  });
});

describe('menu permission convergence (C-7 / Q-05)', () => {
  function sessionFetch(me: Record<string, unknown>) {
    return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json(me);
      }
      return mockFetch()(input, init);
    });
  }

  it.each(Object.entries(legacyRoutes))('preserves %s bookmarks and query strings', async (source, target) => {
    vi.stubGlobal('fetch', sessionFetch(adminMe({})));
    history.pushState(null, '', source + '?ref=old#link');
    render(<App />);
    await waitFor(() => expect(location.pathname).toBe(target));
    expect(location.search + location.hash).toBe('?ref=old#link');
  });

  it('keeps unknown paths and offers a way home', async () => {
    vi.stubGlobal('fetch', sessionFetch(adminMe({})));
    history.pushState(null, '', '/not-a-real-route');
    render(<App />);
    expect(await screen.findByText('404')).toBeVisible();
    expect(screen.getByLabelText('面包屑')).not.toHaveTextContent('/');
    expect(screen.getByText('/not-a-real-route')).toBeVisible();
    await userEvent.click(screen.getByRole('button', { name: '返回首页' }));
    await waitFor(() => expect(location.pathname).toBe('/workspace/home'));
  });

  it('regular user sees 403 for direct settings links', async () => {
    vi.stubGlobal(
      'fetch',
      sessionFetch(
        adminMe({
          id: 2,
          username: 'bob',
          display_name: '普通用户',
          is_superuser: false,
          menu_permissions: ['dashboard', 'assets', 'sessions']
        })
      )
    );
    history.pushState(null, '', '/console/settings');
    render(<App />);

    await waitFor(() => expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument());
    expect(await screen.findByRole('menuitem', { name: /资产/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /会话/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /系统设置/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /审计日志/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /多租户/ })).not.toBeInTheDocument();
    expect(await screen.findByText('403')).toBeVisible();
    expect(screen.getByLabelText('面包屑')).not.toHaveTextContent('/');
    await userEvent.click(screen.getByRole('button', { name: '返回我的工作台' }));
    expect(await screen.findByRole('heading', { name: /好，普通用户/ })).toBeInTheDocument();
    expect(window.location.pathname).toBe('/workspace/home');
  });

  it('auditor sees audits/sessions and lands on the first allowed route', async () => {
    vi.stubGlobal(
      'fetch',
      sessionFetch(
        adminMe({
          id: 3,
          username: 'audit',
          display_name: '审计员',
          is_superuser: false,
          menu_permissions: ['dashboard', 'audits', 'sessions']
        })
      )
    );
    history.pushState(null, '', '/assets');
    render(<App />);

    await waitFor(() => expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument());
    await waitFor(() => expect(window.location.pathname).toBe('/workspace/home'));
    await userEvent.click(screen.getByRole('radio', { name: '控制台' }));
    expect(await screen.findByRole('menuitem', { name: /审计日志/ })).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /会话/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /资产/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /系统设置/ })).not.toBeInTheDocument();
    await waitFor(() => expect(window.location.pathname).toBe('/console/overview'));
  });

  it('org_admin with rbac menu reaches settings but not ssh-ca', async () => {
    vi.stubGlobal(
      'fetch',
      sessionFetch(
        adminMe({
          id: 4,
          username: 'org',
          display_name: '组织管理员',
          is_superuser: false,
          menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac']
        })
      )
    );
    history.pushState(null, '', '/ssh-ca');
    render(<App />);

    await waitFor(() => expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument());
    expect(await screen.findByRole('menuitem', { name: /系统设置/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /SSH 证书管理/ })).not.toBeInTheDocument();
    await waitFor(() => expect(window.location.pathname).toBe('/console/overview'));
  });

  it('shows an explicit no-permission state when no menus are granted', async () => {
    vi.stubGlobal(
      'fetch',
      sessionFetch(
        adminMe({
          id: 5,
          username: 'nobody',
          display_name: '无权限用户',
          is_superuser: false,
          menu_permissions: []
        })
      )
    );
    history.pushState(null, '', '/assets');
    render(<App />);

    expect(await screen.findByText('没有可访问的功能')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '退出登录' })).toBeInTheDocument();
    expect(screen.getAllByRole('menuitem')).toHaveLength(2);
    expect(screen.getByRole('link', { name: '个人安全与偏好' })).toBeInTheDocument();
  });
});
it('downgrades a direct console link without mounting admin content', async () => {
  const fetcher = mockFetch();
  vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) =>
    String(input).endsWith('/auth/me')
      ? Response.json(adminMe({ is_superuser: false, menu_permissions: ['assets'] }))
      : fetcher(input, init)
  ));
  localStorage.setItem('jg.lastSpace', 'console');
  localStorage.setItem('jg.locale', 'zh-CN');
  history.pushState(null, '', '/console/audits');
  render(<App />);
  expect(await screen.findByText('403')).toBeVisible();
  expect(location.pathname).toBe('/console/audits');
  expect(fetcher.mock.calls.some(([url]) => String(url).includes('/audits/'))).toBe(false);
});
