import { App as AntApp } from 'antd';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BrowserRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { AppShell } from './AppShell';

function installFetch(menuPermissions: string[]) {
  const calls: { url: string; method: string; authorization?: string }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const headers = new Headers(init?.headers);
    calls.push({ url, method, authorization: headers.get('Authorization') ?? undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({
        id: 1,
        username: 'admin',
        display_name: '管理员',
        is_superuser: true,
        permissions: ['admin'],
        menu_permissions: menuPermissions
      });
    }
    if (url.endsWith('/api/v1/auth/logout') && method === 'POST') {
      return new Response(null, { status: 204 });
    }
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderShell() {
  render(
    <AuthProvider>
      <AntApp>
        <BrowserRouter>
          <AppShell />
        </BrowserRouter>
      </AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  history.replaceState(null, '', '/assets');
});

describe('AppShell', () => {
  it('filters navigation by menu permissions and logs out through the header', async () => {
    const { fetchMock, calls } = installFetch(['assets', 'audits']);
    vi.stubGlobal('fetch', fetchMock);
    renderShell();

    expect(await screen.findByText('管理员')).toBeInTheDocument();
    expect(screen.getByRole('menuitem', { name: /资产/ })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: '控制台' }));
    expect(screen.getByRole('menuitem', { name: /审计日志/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /系统设置/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /账号与凭据/ })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '用户菜单' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: '退出登录' }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/auth/logout') &&
            call.authorization === 'Bearer token-1'
        )
      ).toBe(true)
    );
    await waitFor(() => expect(window.location.pathname).toBe('/login'));
  });

  it('shows the no-permission state and its logout action when no menus are granted', async () => {
    const { fetchMock, calls } = installFetch([]);
    vi.stubGlobal('fetch', fetchMock);
    renderShell();

    expect(await screen.findByText('没有可访问的功能')).toBeInTheDocument();
    expect(
      screen.getByText('当前账号没有被授予任何菜单权限，请联系管理员分配角色。')
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '退出登录' }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'POST' && call.url.endsWith('/api/v1/auth/logout'))).toBe(true)
    );
    await waitFor(() => expect(window.location.pathname).toBe('/login'));
  });

  it('redirects an unauthorized path to the first allowed menu', async () => {
    const { fetchMock } = installFetch(['audits']);
    vi.stubGlobal('fetch', fetchMock);
    history.replaceState(null, '', '/settings');
    renderShell();

    await screen.findByText('管理员');
    await waitFor(() => expect(window.location.pathname).toBe('/console/overview'));
    expect(screen.getByRole('menuitem', { name: /审计日志/ })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: /系统设置/ })).not.toBeInTheDocument();
  });
});

it('remembers desktop collapse and switches space from the compact navigation', async () => {
  vi.stubGlobal('fetch', installFetch(['assets', 'audits']).fetchMock);
  renderShell();
  await userEvent.click(await screen.findByRole('button', { name: '折叠侧边栏' }));
  expect(localStorage.getItem('jg.siderCollapsed')).toBe('true');
  await userEvent.click(screen.getByRole('button', { name: '切换至控制台' }));
  await waitFor(() => expect(location.pathname).toBe('/console/overview'));
  expect(localStorage.getItem('jg.lastSpace')).toBe('console');
  await userEvent.click(screen.getByRole('button', { name: '展开侧边栏' }));
  expect(localStorage.getItem('jg.siderCollapsed')).toBe('false');
});

it('temporarily expands tablet navigation without overwriting desktop preferences', async () => {
  const media = window.matchMedia;
  vi.spyOn(window, 'matchMedia').mockImplementation(query => ({ ...media(query), matches: query.includes('1279px') }));
  vi.stubGlobal('fetch', installFetch(['assets']).fetchMock);
  renderShell();
  await userEvent.click(await screen.findByRole('button', { name: '展开侧边栏' }));
  expect(screen.getByRole('button', { name: '折叠侧边栏' })).toBeVisible();
  expect(localStorage.getItem('jg.siderCollapsed')).toBeNull();
});

it('opens mobile navigation, closes it on dismissal and follows links in the drawer', async () => {
  const media = window.matchMedia;
  vi.spyOn(window, 'matchMedia').mockImplementation(query => ({ ...media(query), matches: query.includes('max-width') }));
  vi.stubGlobal('fetch', installFetch(['assets', 'sessions']).fetchMock);
  renderShell();
  const open = await screen.findByRole('button', { name: '打开导航' });
  expect(screen.queryByRole('navigation', { name: '主导航' })).toBeNull();
  await userEvent.click(open);
  const dialog = await screen.findByRole('dialog');
  expect(dialog.closest('.ant-drawer')).toHaveClass('ant-drawer-open');
  fireEvent.keyDown(dialog, { key: 'Escape', keyCode: 27 });
  await waitFor(() => expect(document.querySelector('.ant-drawer-open')).toBeNull());
  await userEvent.click(open);
  await userEvent.click(await screen.findByRole('link', { name: '我的会话' }));
  await waitFor(() => expect(location.pathname).toBe('/workspace/sessions'));
  await waitFor(() => expect(document.querySelector('.ant-drawer-open')).toBeNull());
});
