import { App as AntApp } from 'antd';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { BrowserRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { OrganizationSwitcher } from './OrganizationSwitcher';

type Org = { id: string; name: string; status: string };

function installFetch(options: {
  organizations: Org[];
  active: string | null;
  switchStatus?: number;
  switchDelay?: Promise<void>;
}) {
  const state = { active: options.active };
  const calls: { url: string; method: string; body?: unknown }[] = [];
  const me = () => ({
    id: 1,
    username: 'admin',
    display_name: '管理员',
    is_superuser: false,
    permissions: ['assets:read'],
    menu_permissions: ['assets'],
    active_organization_id: state.active,
    organizations: options.organizations
  });
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json(me());
    }
    if (url.endsWith('/api/v1/tenancy/active-organization') && method === 'POST') {
      if (options.switchDelay) {
        await options.switchDelay;
      }
      if ((options.switchStatus ?? 200) >= 400) {
        return Response.json({ code: 'ORGANIZATION_NOT_FOUND', message: '组织不存在' }, { status: options.switchStatus });
      }
      state.active = body.organization_id;
      return Response.json({
        active_organization_id: state.active,
        organization: options.organizations.find((o) => o.id === state.active),
        permissions: ['assets:read'],
        menu_permissions: ['assets']
      });
    }
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls, state };
}

function renderSwitcher() {
  return render(
    <AuthProvider>
      <AntApp>
        <BrowserRouter>
          <OrganizationSwitcher />
        </BrowserRouter>
      </AntApp>
    </AuthProvider>
  );
}

const TWO_ORGS: Org[] = [
  { id: 'org-alpha', name: 'Alpha 组织', status: 'active' },
  { id: 'org-beta', name: 'Beta 组织', status: 'active' }
];

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('OrganizationSwitcher', () => {
  it('renders accessible name, current org and switches via API then refreshes me', async () => {
    const { fetchMock, calls } = installFetch({ organizations: TWO_ORGS, active: 'org-alpha' });
    vi.stubGlobal('fetch', fetchMock);
    renderSwitcher();

    const select = await screen.findByRole('combobox', { name: '切换当前组织' });
    const wrapper = select.closest('.ant-select') as HTMLElement;
    await waitFor(() => expect(wrapper).toHaveTextContent('Alpha 组织'));

    await userEvent.click(select);
    await userEvent.click(await screen.findByText('Beta 组织'));

    await waitFor(() => {
      const switchCall = calls.find(
        (c) => c.url.endsWith('/api/v1/tenancy/active-organization') && c.method === 'POST'
      );
      expect(switchCall?.body).toEqual({ organization_id: 'org-beta' });
    });
    // 切换后刷新 /auth/me 更新当前组织。
    await waitFor(() => expect(wrapper).toHaveTextContent('Beta 组织'));
  });

  it('disables switching when the only accessible organization is already active', async () => {
    const { fetchMock } = installFetch({ organizations: [TWO_ORGS[0]], active: 'org-alpha' });
    vi.stubGlobal('fetch', fetchMock);
    renderSwitcher();
    const select = await screen.findByRole('combobox', { name: '切换当前组织' });
    const wrapper = select.closest('.ant-select') as HTMLElement;
    await waitFor(() => expect(wrapper).toHaveTextContent('Alpha 组织'));
    expect(select).toBeDisabled();
  });

  it('allows switching to the only accessible organization when none is active', async () => {
    const { fetchMock, calls } = installFetch({ organizations: [TWO_ORGS[0]], active: null });
    vi.stubGlobal('fetch', fetchMock);
    renderSwitcher();
    const select = await screen.findByRole('combobox', { name: '切换当前组织' });
    await waitFor(() => expect(select).not.toBeDisabled());
    await userEvent.click(select);
    await userEvent.click(await screen.findByText('Alpha 组织'));
    await waitFor(() => {
      const switchCall = calls.find(
        (c) => c.url.endsWith('/api/v1/tenancy/active-organization') && c.method === 'POST'
      );
      expect(switchCall?.body).toEqual({ organization_id: 'org-alpha' });
    });
  });

  it('renders nothing when no organization is accessible', async () => {
    const { fetchMock } = installFetch({ organizations: [], active: null });
    vi.stubGlobal('fetch', fetchMock);
    const { container } = renderSwitcher();
    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    expect(screen.queryByRole('combobox', { name: '切换当前组织' })).toBeNull();
    expect(container.querySelector('.ant-select')).toBeNull();
  });

  it('shows an alert when switching fails', async () => {
    const { fetchMock } = installFetch({
      organizations: TWO_ORGS,
      active: 'org-alpha',
      switchStatus: 404
    });
    vi.stubGlobal('fetch', fetchMock);
    renderSwitcher();
    const select = await screen.findByRole('combobox', { name: '切换当前组织' });
    await userEvent.click(select);
    await userEvent.click(await screen.findByText('Beta 组织'));
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('组织切换失败');
  });

  it('exposes a status region while switching is in flight', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const { fetchMock } = installFetch({
      organizations: TWO_ORGS,
      active: 'org-alpha',
      switchDelay: gate
    });
    vi.stubGlobal('fetch', fetchMock);
    renderSwitcher();
    const select = await screen.findByRole('combobox', { name: '切换当前组织' });
    await userEvent.click(select);
    await userEvent.click(await screen.findByText('Beta 组织'));
    expect(await screen.findByRole('status')).toHaveTextContent('正在切换组织');
    release();
    await waitFor(() => expect(screen.queryByRole('status')).toBeNull());
  });
});