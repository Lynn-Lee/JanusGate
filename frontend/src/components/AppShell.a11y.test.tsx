import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BrowserRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { AppShell } from './AppShell';

// E-3b：AppShell 语义与键盘基线（landmark/skip link/aria-current/加载与无权限态）。

function installFetch(menuPermissions: string[], options?: { mePromise?: Promise<Response> }) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
      }
      if (url.endsWith('/api/v1/auth/me')) {
        if (options?.mePromise) {
          return options.mePromise;
        }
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
    })
  );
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

describe('AppShell 无障碍基线（E-3b）', () => {
  it('提供主导航与 main landmark，菜单图标对读屏隐藏', async () => {
    installFetch(['assets', 'audits']);
    renderShell();

    await screen.findByText('管理员');
    const nav = screen.getByRole('navigation', { name: '主导航' });
    expect(screen.getByRole('main')).toBeInTheDocument();
    expect(within(nav).getByRole('menuitem', { name: /资产/ })).toBeInTheDocument();
    expect(within(nav).queryByRole('img')).not.toBeInTheDocument();
  });

  it('skip link 键盘聚焦可见，回车把焦点移到主要内容区', async () => {
    installFetch(['assets']);
    renderShell();
    await screen.findByText('管理员');

    const skip = screen.getByRole('link', { name: '跳到主要内容' });
    expect(skip).toHaveAttribute('href', '#jg-main-content');
    expect(skip).toHaveClass('jg-skip-link');

    await userEvent.tab();
    expect(skip).toHaveFocus();

    await userEvent.keyboard('{Enter}');
    const main = screen.getByRole('main');
    expect(main).toHaveAttribute('id', 'jg-main-content');
    expect(main).toHaveFocus();
  });

  it('当前路由菜单链接标记 aria-current="page"，其余不标记', async () => {
    installFetch(['assets', 'audits']);
    renderShell();
    await screen.findByText('管理员');

    expect(screen.getByRole('link', { name: '我的资产' })).toHaveAttribute('aria-current', 'page');
    expect(screen.getByRole('link', { name: '个人安全与偏好' })).not.toHaveAttribute('aria-current');
  });

  it('用户加载态有 aria-live 与可读文案', async () => {
    let resolveMe!: (response: Response) => void;
    const mePromise = new Promise<Response>((resolve) => {
      resolveMe = resolve;
    });
    installFetch(['assets'], { mePromise });
    renderShell();

    const loading = await screen.findByText('正在恢复登录状态…');
    expect(loading.closest('[aria-live="polite"]')).not.toBeNull();

    resolveMe(
      Response.json({
        id: 1,
        username: 'admin',
        display_name: '管理员',
        is_superuser: true,
        permissions: ['admin'],
        menu_permissions: ['assets']
      })
    );
    await waitFor(() => expect(screen.queryByText('正在恢复登录状态…')).not.toBeInTheDocument());
  });

  it('无菜单权限态保持可读标题与可聚焦退出动作', async () => {
    installFetch([]);
    renderShell();

    expect(await screen.findByRole('heading', { name: '没有可访问的功能' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '退出登录' })).toBeInTheDocument();
    expect(screen.getByRole('main')).toBeInTheDocument();
    expect(screen.getByRole('navigation', { name: '主导航' })).toBeInTheDocument();
  });
});
