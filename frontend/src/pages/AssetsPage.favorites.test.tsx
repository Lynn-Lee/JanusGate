import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout, warmPageModules } from '../test/warmPages';

const viewer = {
  id: 7,
  username: 'alice',
  display_name: 'alice',
  email: 'alice@example.com',
  is_superuser: false,
  totp_enabled: false,
  menu_permissions: ['dashboard', 'assets', 'sessions']
};

const admin = {
  id: 1,
  username: 'admin',
  display_name: '管理员',
  email: 'admin@example.com',
  is_superuser: true,
  totp_enabled: false,
  menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings']
};

const platform = { id: 1, name: 'Linux', category: 'host', protocols: '["ssh"]', is_active: true };

const host = {
  id: 1,
  name: '生产 SSH 主机',
  address: '10.0.0.10',
  platform_id: 1,
  port: 22,
  username: 'root',
  is_active: true,
  description: '',
  created_at: '2026-07-01T00:00:00Z',
  is_favorite: false,
  connect_protocols: ['ssh']
};

const other = {
  ...host,
  id: 2,
  name: '备用主机',
  address: '10.0.0.11',
  is_favorite: false
};

function installFetch(options?: {
  user?: typeof viewer;
  assets?: unknown[];
  favorites?: unknown[];
  failFavorite?: boolean;
}) {
  const currentUser = options?.user ?? viewer;
  const assets = options?.assets ?? [host];
  const favorites = options?.favorites ?? [];
  const calls: Array<{ url: string; method: string }> = [];
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) return Response.json(currentUser);
    if (url.endsWith('/api/v1/assets/node-counts')) return Response.json({ ungrouped: assets.length });
    if (url.endsWith('/api/v1/assets/platforms')) return Response.json([platform]);
    if (url.includes('/api/v1/assets/?favorite=true') && method === 'GET') return Response.json({ items: favorites, total: favorites.length });
    if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') return Response.json({ items: assets, total: assets.length });
    if (url.includes('/favorite') && (method === 'PUT' || method === 'DELETE')) {
      if (options?.failFavorite) {
        return Response.json({ message: '失败' }, { status: 500 });
      }
      return Response.json({ is_favorite: method === 'PUT' });
    }
    return Response.json({ items: [], total: 0 });
  });
  return calls;
}

fullPageAsyncTimeout();

beforeAll(async () => {
  await warmPageModules();
}, 30_000);

beforeEach(() => {
  localStorage.clear();
  history.pushState(null, '', '/assets');
});

describe('资产收藏', () => {
  it('把星标放在连接视图每一行的最左边，管理视图不放', async () => {
    installFetch({ user: admin, assets: [host] });
    history.pushState(null, '', '/console/assets');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '资产管理' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '收藏' })).not.toBeInTheDocument();
    expect(screen.queryByRole('switch', { name: '只看收藏' })).not.toBeInTheDocument();

    await userEvent.click(await screen.findByRole('radio', { name: '工作台' }));
    await userEvent.click(await screen.findByRole('link', { name: '我的资产' }));
    const row = (await screen.findByText('生产 SSH 主机')).closest('tr');
    expect(row).not.toBeNull();
    const cells = within(row as HTMLElement).getAllByRole('cell');
    const star = within(cells[0]).getByRole('button', { name: '收藏' });
    expect(star.querySelector('.asset-favorite-star--empty')).toBeTruthy();
    expect(within(row as HTMLElement).getByRole('button', { name: '连接' })).toBeInTheDocument();
  });

  it('点星标只切换收藏，不进入连接', async () => {
    const calls = installFetch({ user: viewer, assets: [host] });
    render(<App />);

    const star = await screen.findByRole('button', { name: '收藏' });
    await userEvent.click(star);

    const filled = await screen.findByRole('button', { name: '取消收藏' });
    expect(filled.querySelector('.asset-favorite-star--filled')).toBeTruthy();
    expect(calls.some((call) => call.method === 'PUT' && call.url.endsWith('/api/v1/assets/1/favorite'))).toBe(true);
    expect(window.location.pathname).toBe('/workspace/assets');
    expect(screen.queryByRole('heading', { name: '我的申请' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: '连接' })).toBeNull();
    expect(screen.queryByRole('button', { name: '连接' })).toBeNull();
    expect(screen.getByText('未授予申请权限')).toBeVisible();
  });

  it('接口失败时恢复星标并提示操作失败', async () => {
    installFetch({ user: viewer, assets: [host], failFavorite: true });
    render(<App />);

    await userEvent.click(await screen.findByRole('button', { name: '收藏' }));
    expect(await screen.findByText('操作失败')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '收藏' })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '取消收藏' })).not.toBeInTheDocument();
  });

  it('只看收藏写进 URL，并只列出收藏', async () => {
    const calls = installFetch({
      user: viewer,
      assets: [host, other],
      favorites: [{ ...host, is_favorite: true }]
    });
    render(<App />);

    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    expect(screen.getByText('备用主机')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('switch', { name: '只看收藏' }));

    await waitFor(() => expect(window.location.search).toContain('favorite=1'));
    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    await waitFor(() => expect(screen.queryByText('备用主机')).not.toBeInTheDocument());
    expect(calls.some((call) => call.url.includes('/api/v1/assets/?favorite=true'))).toBe(true);
  });

  it('没有可连接资产时，打开只看收藏仍显示原来的空态', async () => {
    installFetch({ user: viewer, assets: [], favorites: [] });
    history.pushState(null, '', '/assets?favorite=1');
    render(<App />);

    expect(await screen.findByText('没有可连接的资产')).toBeInTheDocument();
    expect(screen.getByText('请联系管理员授权')).toBeInTheDocument();
    expect(screen.queryByText('还没有收藏的资产')).not.toBeInTheDocument();
    expect(screen.queryByText('在资产行点星标即可收藏')).not.toBeInTheDocument();
  });

  it('有可连接资产但没有收藏时使用收藏空态文案', async () => {
    installFetch({ user: viewer, assets: [host], favorites: [] });
    history.pushState(null, '', '/assets?favorite=1');
    render(<App />);

    expect(await screen.findByText('还没有收藏的资产')).toBeInTheDocument();
    expect(screen.getByText('在资产行点星标即可收藏')).toBeInTheDocument();
    expect(screen.queryByText('没有可连接的资产')).not.toBeInTheDocument();
  });
});
