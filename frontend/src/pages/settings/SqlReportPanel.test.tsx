import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { SqlReportPanel } from './SqlReportPanel';

type Call = { url: string; method: string; body?: string };

function installFetch(options?: { failRun?: boolean; empty?: boolean; conflict?: boolean }) {
  const calls: Call[] = [];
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
    if (url.endsWith('/api/v1/governance/reports') && method === 'GET') {
      if (options?.empty) return Response.json({ items: [], total: 0 });
      return Response.json({
        items: [
          { id: null, name: '审计汇总', template_key: 'audit-summary', description: '', builtin: true },
          { id: 7, name: '资产清单', template_key: 'custom-sql', description: '只读', builtin: false, sql_text: 'SELECT id FROM assets WHERE tenant_id = :tenant_id', created_by: '1', created_at: '2026-12-18' }
        ],
        total: 2
      });
    }
    if (url.endsWith('/api/v1/governance/reports/sql') && method === 'POST') {
      if (options?.conflict) return Response.json({ detail: 'SQL_REPORT_NAME_CONFLICT', message: 'SQL_REPORT_NAME_CONFLICT' }, { status: 409 });
      return Response.json({ id: 9, name: '新报表', template_key: 'custom-sql', description: '', builtin: false, sql_text: 'SELECT id FROM assets WHERE tenant_id = :tenant_id' }, { status: 201 });
    }
    if (url.includes('/api/v1/governance/reports/7') && method === 'PATCH') {
      return Response.json({ id: 7, name: '改名', template_key: 'custom-sql', description: '', builtin: false, sql_text: 'SELECT id FROM assets WHERE tenant_id = :tenant_id' });
    }
    if (url.includes('/api/v1/governance/reports/7') && method === 'DELETE') {
      return new Response(null, { status: 204 });
    }
    if (url.endsWith('/api/v1/governance/reports/run') && method === 'POST') {
      if (options?.failRun) return Response.json({ detail: 'SQL_REPORT_FORBIDDEN', message: 'SQL_REPORT_FORBIDDEN' }, { status: 400 });
      return Response.json({
        template_key: 'custom-sql',
        result: { columns: ['id', 'name'], rows: [[1, 'prod-a'], [2, 'prod-b']], row_count: 2, truncated: false }
      });
    }
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderWith(children: ReactNode) {
  render(
    <AuthProvider>
      <AntApp>{children}</AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('SqlReportPanel', () => {
  it('lists only custom SQL reports and runs one showing the result table', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SqlReportPanel canWrite />);

    const row = await screen.findByRole('row', { name: /资产清单/ });
    expect(screen.queryByText('审计汇总')).not.toBeInTheDocument();
    await userEvent.click(within(row).getByRole('button', { name: '运行' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/governance/reports/run') &&
            JSON.parse(call.body ?? '{}').report_id === 7
        )
      ).toBe(true)
    );
    expect(await screen.findByText('报表已生成')).toBeInTheDocument();
    expect(await screen.findByText('prod-a')).toBeInTheDocument();
    expect(screen.getByText('2 行')).toBeInTheDocument();
  });

  it('creates a SQL report via POST /reports/sql', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SqlReportPanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建 SQL 报表' }));
    const nameInput = await screen.findByLabelText('名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '新报表');
    await userEvent.click(screen.getByRole('button', { name: 'OK' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/governance/reports/sql') &&
            JSON.parse(call.body ?? '{}').name === '新报表'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已创建报表')).toBeInTheDocument();
  });

  it('surfaces stable error codes on run failure and name conflict', async () => {
    const { fetchMock } = installFetch({ failRun: true, conflict: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SqlReportPanel canWrite />);

    const row = await screen.findByRole('row', { name: /资产清单/ });
    await userEvent.click(within(row).getByRole('button', { name: '运行' }));
    expect(await screen.findByText('SQL_REPORT_FORBIDDEN')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '创建 SQL 报表' }));
    const nameInput = await screen.findByLabelText('名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, 'dup');
    await userEvent.click(screen.getByRole('button', { name: 'OK' }));
    expect(await screen.findByText('SQL_REPORT_NAME_CONFLICT')).toBeInTheDocument();
  });

  it('edits and deletes a SQL report', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SqlReportPanel canWrite />);

    const row = await screen.findByRole('row', { name: /资产清单/ });
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const nameInput = await screen.findByLabelText('名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '改名');
    await userEvent.click(screen.getByRole('button', { name: 'OK' }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'PATCH' && call.url.includes('/api/v1/governance/reports/7'))).toBe(true)
    );
    expect(await screen.findByText('已更新报表')).toBeInTheDocument();

    const rowAgain = await screen.findByRole('row', { name: /资产清单/ });
    await userEvent.click(within(rowAgain).getByRole('button', { name: '删除' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(dialog).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() =>
      expect(calls.some((call) => call.method === 'DELETE' && call.url.includes('/api/v1/governance/reports/7'))).toBe(true)
    );
    expect(await screen.findByText('已删除报表')).toBeInTheDocument();
  });

  it('hides write actions when canWrite is false and shows empty state', async () => {
    const { fetchMock } = installFetch({ empty: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SqlReportPanel canWrite={false} />);

    expect(await screen.findByText('还没有自定义 SQL 报表')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '创建 SQL 报表' })).not.toBeInTheDocument();
  });

  it('read-only user can run but not edit or delete', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SqlReportPanel canWrite={false} />);

    const row = await screen.findByRole('row', { name: /资产清单/ });
    expect(within(row).getByRole('button', { name: '运行' })).toBeInTheDocument();
    expect(within(row).queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
    expect(within(row).queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '创建 SQL 报表' })).not.toBeInTheDocument();
  });
});
