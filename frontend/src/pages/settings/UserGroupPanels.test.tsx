import { confirmAudit } from '../../test/confirmAudit';
import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { UserGroupPanels } from './UserGroupPanels';

const groups = [
  {
    id: 7,
    name: '运维一组',
    enabled: true,
    member_count: 2,
    member_ids: [2, 3],
    role_ids: ['ops'],
    roles: [{ id: 'ops', name: 'ops', display_name: '运维角色' }]
  },
  {
    id: 8,
    name: '停用组',
    enabled: false,
    member_count: 0,
    member_ids: [],
    role_ids: [],
    roles: []
  }
];

const roles = [
  { id: 'ops', name: 'ops', display_name: '运维角色' },
  { id: 'audit', name: 'audit', display_name: '' }
];

const directory = {
  items: [
    { id: 2, username: 'alice', display_name: '爱丽丝' },
    { id: 3, username: 'bob', display_name: '' }
  ],
  total: 2
};

function installFetch(options?: { failSave?: boolean }) {
  const calls: { url: string; method: string; body?: string }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true, permissions: ['admin'] });
    }
    if (url.includes('/api/v1/user-groups/') && method === 'GET') {
      return Response.json({ items: groups, total: groups.length });
    }
    if (url.includes('/api/v1/user-groups/') && method === 'POST') {
      if (options?.failSave) return Response.json({ code: 'GROUP_NAME_TAKEN', message: '名称已存在' }, { status: 400 });
      return Response.json({ id: 9 });
    }
    if (url.includes('/api/v1/user-groups/') && method === 'PATCH') {
      if (options?.failSave) return Response.json({ code: 'GROUP_NAME_TAKEN', message: '名称已存在' }, { status: 400 });
      return Response.json({ id: 7 });
    }
    if (url.includes('/api/v1/user-groups/') && method === 'DELETE') {
      return new Response(null, { status: 204 });
    }
    if (url.includes('/api/v1/roles/')) return Response.json({ items: roles, total: roles.length });
    if (url.includes('/api/v1/users/')) return Response.json(directory);
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderPanel(canWrite = true) {
  render(
    <AuthProvider>
      <AntApp>
        <UserGroupPanels canWrite={canWrite} />
      </AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('UserGroupPanels', () => {
  it('lists groups with role summary and status tags', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    const row = await screen.findByRole('row', { name: /运维一组/ });
    expect(within(row).getByText('运维角色')).toBeInTheDocument();
    expect(within(row).getByText('启用')).toBeInTheDocument();
    expect(within(row).getByText('2')).toBeInTheDocument();
    const disabled = screen.getByRole('row', { name: /停用组/ });
    expect(within(disabled).getByText('未绑角色')).toBeInTheDocument();
    expect(within(disabled).getByText('停用')).toBeInTheDocument();
  });

  it('creates a group with members and roles via the drawer', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    await userEvent.click(await screen.findByRole('button', { name: '创建用户组' }));
    const modal = await screen.findByRole('dialog', { name: '创建用户组' });
    await userEvent.type(within(modal).getByLabelText('名称'), '新组');
    await userEvent.click(within(modal).getByRole('button', { name: /保\s*存/ }));
    await confirmAudit();

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/user-groups/') &&
            call.body === JSON.stringify({ name: '新组', enabled: true, member_ids: [], role_ids: [] })
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已保存')).toBeInTheDocument();
  });

  it('edits an existing group through PATCH and surfaces save failures', async () => {
    const { fetchMock, calls } = installFetch({ failSave: true });
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    const row = await screen.findByRole('row', { name: /运维一组/ });
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const modal = await screen.findByRole('dialog', { name: '编辑用户组' });
    expect(within(modal).getByLabelText('名称')).toHaveValue('运维一组');
    await userEvent.click(within(modal).getByRole('button', { name: /保\s*存/ }));
    await confirmAudit();

    await waitFor(() =>
      expect(calls.some((call) => call.method === 'PATCH' && call.url.endsWith('/api/v1/user-groups/7'))).toBe(true)
    );
    expect(await screen.findByText('名称已存在')).toBeInTheDocument();
  });

  it('keeps the drawer draft when a permission reduction is cancelled, then saves only on confirmation', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    const row = await screen.findByRole('row', { name: /运维一组/ });
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const drawer = within(await screen.findByRole('dialog', { name: '编辑用户组' }));
    await userEvent.click(drawer.getByRole('switch'));
    const save = drawer.getByRole('button', { name: /保\s*存/ });
    await userEvent.click(save);
    const confirm = (await screen.findByLabelText('操作理由')).closest<HTMLElement>('[role="dialog"]')!;
    expect(confirm).toHaveTextContent('变更用户组权限');
    await userEvent.click(within(confirm).getByRole('button', { name: /取\s*消/ }));
    await waitFor(() => expect(save).toBeEnabled());
    expect(drawer.getByRole('switch')).not.toBeChecked();
    expect(calls.some(c => c.method === 'PATCH')).toBe(false);
    await userEvent.click(save);
    await userEvent.type(await screen.findByLabelText('操作理由'), '临时停用');
    await userEvent.click(screen.getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const writes = calls.filter(c => c.method === 'PATCH');
    expect(writes).toHaveLength(1);
    expect(JSON.parse(writes[0].body!)).toEqual({ name: '运维一组', enabled: false, member_ids: [2, 3], role_ids: ['ops'] });
  });

  it('deletes a group after confirmation and reloads the list', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    const row = await screen.findByRole('row', { name: /停用组/ });
    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    expect(
      (await screen.findAllByText('确定删除这个用户组？该组上的资产授权将移除；成员账号保留。')).length
    ).toBeGreaterThan(0);
    const confirm = screen.getByRole('dialog');
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'DELETE' && call.url.endsWith('/api/v1/user-groups/8'))).toBe(true)
    );
    expect(await screen.findByText('已删除')).toBeInTheDocument();
    await waitFor(() =>
      expect(calls.filter((call) => call.method === 'GET' && call.url.includes('/api/v1/user-groups/')).length
    ).toBeGreaterThan(1));
  });

  it('hides write actions for read-only viewers', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel(false);

    await screen.findByRole('row', { name: /运维一组/ });
    expect(screen.queryByRole('button', { name: '创建用户组' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
  });
});
