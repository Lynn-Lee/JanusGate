import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';

// E-3b：Settings 分区导航——按权限显隐、键盘可达、aria-controls/aria-current、
// 滚动定位到分区首卡，且既有卡片渲染不回归。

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
      if (url.endsWith('/api/v1/admin/license-summary')) {
        return Response.json({
          configured_edition: 'community',
          effective_edition: 'community',
          license_status: 'not_configured',
          enabled_features: [],
          disabled_features: [],
          expires_at: null
        });
      }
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

const ALL_SECTIONS = [
  '运行摘要',
  '单点登录',
  '治理策略',
  '部署摘要',
  '账号模板管理',
  '审批流管理',
  '通知订阅',
  '管理员维护',
  '用户组管理',
  '网域与 ACL'
];

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  history.pushState(null, '', '/settings');
  Element.prototype.scrollIntoView = vi.fn();
});

describe('Settings 分区导航（E-3b）', () => {
  it('超级管理员可见全部分区，aria-controls 指向真实分区容器', async () => {
    installFetch(superuser);
    render(<App />);

    await screen.findByText('管理员');
    const nav = await screen.findByRole('navigation', { name: '设置分区导航' });
    await waitFor(() => expect(within(nav).getAllByRole('button')).toHaveLength(ALL_SECTIONS.length));
    const buttons = within(nav).getAllByRole('button');
    expect(buttons.map((button) => button.textContent)).toEqual(ALL_SECTIONS);

    for (const button of buttons) {
      const controls = button.getAttribute('aria-controls');
      expect(controls).toBeTruthy();
      const section = document.getElementById(controls as string);
      expect(section).not.toBeNull();
      expect(section?.className).toContain('jg-settings-section');
      expect(section?.firstElementChild).not.toBeNull();
    }
    expect(buttons[0]).toHaveAttribute('aria-current', 'true');
    expect(buttons[1]).not.toHaveAttribute('aria-current');

    // 既有卡片渲染不回归。
    expect(await screen.findByText('运行时状态')).toBeInTheDocument();
    expect(await screen.findByText('License / Edition 边界')).toBeInTheDocument();
    expect(await screen.findByText('用户组')).toBeInTheDocument();
    expect(await screen.findByText('网域')).toBeInTheDocument();
    // E-5a：通知模板与投递报表面板对管理员可见。
    expect(await screen.findByText('通知消息模板')).toBeInTheDocument();
    expect(await screen.findByText('通知投递报表')).toBeInTheDocument();
  });

  it('键盘 Enter 激活分区并滚动定位，aria-current 跟随切换', async () => {
    installFetch(superuser);
    render(<App />);

    await screen.findByText('管理员');
    const nav = await screen.findByRole('navigation', { name: '设置分区导航' });
    await waitFor(() => expect(within(nav).getAllByRole('button')).toHaveLength(ALL_SECTIONS.length));
    const buttons = within(nav).getAllByRole('button');
    const target = buttons[7]; // 管理员维护
    const scrollMock = vi.fn();
    Element.prototype.scrollIntoView = scrollMock;
    target.focus();
    expect(target).toHaveFocus();

    await userEvent.keyboard('{Enter}');
    expect(target).toHaveAttribute('aria-current', 'true');
    expect(buttons[0]).not.toHaveAttribute('aria-current');
    const section = document.getElementById(target.getAttribute('aria-controls') as string);
    expect(scrollMock).toHaveBeenCalledTimes(1);
    expect(scrollMock.mock.instances[0]).toBe(section?.firstElementChild);
  });

  it('左右方向键在分区按钮间移动焦点', async () => {
    installFetch(superuser);
    render(<App />);

    await screen.findByText('管理员');
    const nav = await screen.findByRole('navigation', { name: '设置分区导航' });
    await waitFor(() => expect(within(nav).getAllByRole('button')).toHaveLength(ALL_SECTIONS.length));
    const buttons = within(nav).getAllByRole('button');
    buttons[0].focus();

    await userEvent.keyboard('{ArrowRight}');
    expect(buttons[1]).toHaveFocus();
    await userEvent.keyboard('{ArrowLeft}');
    expect(buttons[0]).toHaveFocus();
    await userEvent.keyboard('{ArrowLeft}');
    expect(buttons[buttons.length - 1]).toHaveFocus();
  });

  it('受限用户只见获授分区，管理分区不渲染', async () => {
    installFetch(limited);
    render(<App />);

    await screen.findByText('普通用户');
    const nav = await screen.findByRole('navigation', { name: '设置分区导航' });
    await waitFor(() => expect(within(nav).getAllByRole('button').length).toBe(4));
    expect(within(nav).getAllByRole('button').map((button) => button.textContent)).toEqual([
      '运行摘要',
      '治理策略',
      '部署摘要',
      '通知订阅'
    ]);
    expect(within(nav).queryByRole('button', { name: '管理员维护' })).not.toBeInTheDocument();
    expect(within(nav).queryByRole('button', { name: '用户组管理' })).not.toBeInTheDocument();
    expect(within(nav).queryByRole('button', { name: '网域与 ACL' })).not.toBeInTheDocument();
    expect(within(nav).queryByRole('button', { name: '单点登录' })).not.toBeInTheDocument();
    expect(document.getElementById('settings-admins')).toBeNull();
    expect(document.getElementById('settings-acls')).toBeNull();
    expect(await screen.findByText('运行时状态')).toBeInTheDocument();
    expect(screen.queryByText('用户组')).not.toBeInTheDocument();
    // E-5a：无 notifications 权限不渲染模板/报表面板。
    expect(screen.queryByText('通知消息模板')).not.toBeInTheDocument();
    expect(screen.queryByText('通知投递报表')).not.toBeInTheDocument();
  });

  it('设置页所有 button 都有可访问名称', async () => {
    installFetch(superuser);
    render(<App />);
    await screen.findByText('管理员');
    await screen.findByText('运行时状态');

    // name: /./ 只匹配可访问名称非空的 button（Testing Library 按 accname 规范计算，
    // 含 antd 分页按钮子图标的 aria-label）。
    const all = screen.getAllByRole('button');
    const named = screen.getAllByRole('button', { name: /./ });
    expect(named.length).toBe(all.length);
  });
});