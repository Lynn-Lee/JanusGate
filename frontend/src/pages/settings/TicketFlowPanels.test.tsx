import { confirmAudit } from '../../test/confirmAudit';
import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { TicketFlowPanels } from './TicketFlowPanels';

const flows = [
  {
    id: 3,
    name: '资产授权两级',
    flow_type: 'asset_grant',
    enabled: true,
    level_count: 2,
    levels: [{ approver_user_ids: [2] }, { approver_user_ids: [3] }]
  },
  {
    id: 4,
    name: '命令复核单级',
    flow_type: 'command_review',
    enabled: false,
    level_count: 1,
    levels: [{ approver_user_ids: [2] }]
  }
];

const directory = {
  items: [
    { id: 2, username: 'alice', display_name: '爱丽丝' },
    { id: 3, username: 'bob', display_name: '' }
  ],
  total: 2
};

function installFetch() {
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
    if (url.includes('/api/v1/workflows/ticket-flows') && method === 'GET') {
      return Response.json({ items: flows, total: flows.length });
    }
    if (url.includes('/api/v1/workflows/ticket-flows') && method === 'POST') {
      return Response.json({ id: 5 });
    }
    if (url.includes('/api/v1/workflows/ticket-flows') && method === 'PATCH') {
      return Response.json({ id: 3 });
    }
    if (url.includes('/api/v1/workflows/ticket-flows') && method === 'DELETE') {
      return new Response(null, { status: 204 });
    }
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
        <TicketFlowPanels canWrite={canWrite} />
      </AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('TicketFlowPanels', () => {
  it('lists flows with type labels and level counts', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    const grant = await screen.findByRole('row', { name: /资产授权两级/ });
    expect(within(grant).getByText('资产授权')).toBeInTheDocument();
    expect(within(grant).getByText('2 级')).toBeInTheDocument();
    expect(within(grant).getByText('启用')).toBeInTheDocument();
    const review = screen.getByRole('row', { name: /命令复核单级/ });
    expect(within(review).getByText('命令复核')).toBeInTheDocument();
    expect(within(review).getByText('停用')).toBeInTheDocument();
  });

  it('rejects saving a flow without approvers', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    await userEvent.click(await screen.findByRole('button', { name: '创建审批流' }));
    const modal = await screen.findByRole('dialog', { name: '创建审批流' });
    await userEvent.type(within(modal).getByLabelText('名称'), '空审批流');
    await userEvent.click(within(modal).getByRole('button', { name: /保\s*存/ }));

    expect(await screen.findByText('请选择审批人')).toBeInTheDocument();
    expect(calls.some((call) => call.method === 'POST' && call.url.includes('/api/v1/workflows/ticket-flows'))).toBe(false);
  });

  it('creates a flow with approvers and confirms replacing the enabled flow of same type', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    await userEvent.click(await screen.findByRole('button', { name: '创建审批流' }));
    const modal = await screen.findByRole('dialog', { name: '创建审批流' });
    await userEvent.type(within(modal).getByLabelText('名称'), '新资产授权流');
    const approverSelect = within(modal).getAllByRole('combobox')[1];
    await userEvent.click(approverSelect);
    await userEvent.click(await screen.findByTitle('alice（爱丽丝）'));
    await userEvent.click(within(modal).getByRole('switch'));
    await userEvent.click(within(modal).getByRole('button', { name: /保\s*存/ }));

    expect((await screen.findAllByText('将停用当前启用的同类型审批流')).length).toBeGreaterThan(0);
    await userEvent.type(screen.getByLabelText('操作理由'), '审批流调整');
    await userEvent.click(screen.getByRole('button', { name: /继\s*续/ }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/workflows/ticket-flows') &&
            JSON.parse(call.body ?? '{}').flow_type === 'asset_grant'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已保存')).toBeInTheDocument();
  });

  it('edits a flow via PATCH keeping the type locked', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    const row = await screen.findByRole('row', { name: /命令复核单级/ });
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const modal = await screen.findByRole('dialog', { name: '编辑审批流' });
    expect(within(modal).getByLabelText('名称')).toHaveValue('命令复核单级');
    await userEvent.click(within(modal).getByRole('button', { name: /保\s*存/ }));
    await confirmAudit();

    await waitFor(() =>
      expect(
        calls.some((call) => call.method === 'PATCH' && call.url.endsWith('/api/v1/workflows/ticket-flows/4'))
      ).toBe(true)
    );
  });

  it('deletes a flow after confirmation and reloads the list', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();

    const row = await screen.findByRole('row', { name: /命令复核单级/ });
    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    expect((await screen.findAllByText('确定删除这条审批流？')).length).toBeGreaterThan(0);
    const confirm = screen.getByRole('dialog');
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));

    await waitFor(() =>
      expect(
        calls.some((call) => call.method === 'DELETE' && call.url.endsWith('/api/v1/workflows/ticket-flows/4'))
      ).toBe(true)
    );
    expect(await screen.findByText('已删除')).toBeInTheDocument();
  });

  it('hides write actions for read-only viewers', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel(false);

    await screen.findByRole('row', { name: /资产授权两级/ });
    expect(screen.queryByRole('button', { name: '创建审批流' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
  });
});
