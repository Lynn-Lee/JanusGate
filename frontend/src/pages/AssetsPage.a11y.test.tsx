import { render, screen, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout, warmPageModules } from '../test/warmPages';

// E-3b：AssetsPage 管理/连接切换控件可访问名称与当前态，仅图标控件有名称。

const admin = {
  id: 1,
  username: 'admin',
  display_name: '管理员',
  email: 'admin@example.com',
  is_superuser: true,
  totp_enabled: false,
  menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings']
};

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

function installFetch() {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
      }
      if (url.endsWith('/api/v1/auth/me')) return Response.json(admin);
      if (url.endsWith('/api/v1/assets/platforms')) {
        return Response.json([{ id: 1, name: 'Linux', category: 'host', protocols: '["ssh"]', is_active: true }]);
      }
      if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') return Response.json([host]);
      if (url.endsWith('/api/v1/asset-nodes/') && method === 'GET') {
        return Response.json({
          items: [{ id: 'node-root', tenant_id: 'default', parent_id: null, name: '根', is_root: true, ancestor_ids: [] }]
        });
      }
      if (url.endsWith('/api/v1/asset-nodes/ungrouped-assets')) return Response.json({ items: [] });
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
  history.pushState(null, '', '/assets');
});

describe('AssetsPage 无障碍基线（E-3b）', () => {
  it('管理/连接切换控件有可访问名称，当前态经 aria-checked 表达', async () => {
    installFetch();
    render(<App />);

    const switcher = await screen.findByRole('radiogroup', { name: '切换空间' });
    const manage = within(switcher).getByRole('radio', { name: '控制台' });
    const connect = within(switcher).getByRole('radio', { name: '工作台' });
    expect(connect).toBeChecked();
    await userEvent.click(manage);
    await waitFor(() => expect(manage).toBeChecked());
    expect(connect).not.toBeChecked();
    await userEvent.click(connect);
    await waitFor(() => expect(connect).toBeChecked());
    expect(manage).not.toBeChecked();
    await userEvent.click(screen.getByRole('link', { name: '我的资产' }));
    // 切到连接视图后出现收藏星标（仅图标控件仍有可访问名称）。
    expect(await screen.findByRole('button', { name: '收藏' })).toBeInTheDocument();
  });

  it('资产页所有 button 都有可访问名称', async () => {
    installFetch();
    render(<App />);
    await screen.findByText('生产 SSH 主机');

    // name: /./ 只匹配可访问名称非空的 button（Testing Library 按 accname 规范计算，
    // 含 antd 分页按钮子图标的 aria-label）。
    const all = screen.getAllByRole('button');
    const named = screen.getAllByRole('button', { name: /./ });
    expect(named.length).toBe(all.length);
  });
});
