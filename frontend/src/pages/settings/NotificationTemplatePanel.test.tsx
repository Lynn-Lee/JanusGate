import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { NotificationTemplatePanel } from './NotificationTemplatePanel';

const templates = [
  {
    id: 3,
    name: '运维模板',
    description: '运维通知',
    event_types: ['audit.event.created'],
    channel_types: ['*'],
    title_template: '[{{ event_type }}] {{ resource_name }}',
    body_template: '资源 {{ resource_name }}',
    status: 'active'
  },
  {
    id: 4,
    name: '停用模板',
    description: '',
    event_types: ['session.created'],
    channel_types: ['inbox'],
    title_template: 't',
    body_template: 'b',
    status: 'disabled'
  }
];

function installFetch(options?: { failCreate?: boolean; failPreview?: boolean }) {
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
    if (url.includes('/api/v1/notification-templates/preview') && method === 'POST') {
      if (options?.failPreview) {
        return Response.json(
          { code: 'NOTIFICATION_TEMPLATE_INVALID_PLACEHOLDER', message: '占位符不在白名单' },
          { status: 400 }
        );
      }
      return Response.json({ title: '[audit.event.created] bastion', body: '资源 bastion' });
    }
    if (url.includes('/api/v1/notification-templates/') && method === 'GET') {
      return Response.json({ items: templates, total: templates.length });
    }
    if (url.includes('/api/v1/notification-templates/') && method === 'POST') {
      if (options?.failCreate) {
        return Response.json(
          { code: 'NOTIFICATION_TEMPLATE_NAME_CONFLICT', message: '模板名称已存在' },
          { status: 409 }
        );
      }
      return Response.json({ id: 5 });
    }
    if (url.includes('/api/v1/notification-templates/') && method === 'PATCH') {
      return Response.json({ id: 3 });
    }
    if (url.includes('/api/v1/notification-templates/') && method === 'DELETE') {
      return new Response(null, { status: 204 });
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

describe('NotificationTemplatePanel', () => {
  it('lists templates with channel labels and status tags', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationTemplatePanel canWrite />);

    const row = await screen.findByRole('row', { name: /运维模板/ });
    expect(within(row).getByText('全部渠道（*）')).toBeInTheDocument();
    expect(within(row).getByText('启用')).toBeInTheDocument();
    const disabled = screen.getByRole('row', { name: /停用模板/ });
    expect(within(disabled).getByText('停用')).toBeInTheDocument();
    expect(within(disabled).getByText('站内信')).toBeInTheDocument();
  });

  it('creates a template with whitelist placeholders', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationTemplatePanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建模板' }));
    const modal = await screen.findByRole('dialog', { name: '创建通知模板' });
    await userEvent.type(within(modal).getByLabelText('名称'), '新模板');
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/notification-templates/') &&
            JSON.parse(call.body ?? '{}').name === '新模板'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已保存')).toBeInTheDocument();
  });

  it('surfaces name conflicts from the backend contract', async () => {
    const { fetchMock } = installFetch({ failCreate: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationTemplatePanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建模板' }));
    const modal = await screen.findByRole('dialog', { name: '创建通知模板' });
    await userEvent.type(within(modal).getByLabelText('名称'), '运维模板');
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));
    expect(await screen.findByText('模板名称已存在')).toBeInTheDocument();
  });

  it('renders a preview via the preview endpoint with accessible status', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationTemplatePanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建模板' }));
    const modal = await screen.findByRole('dialog', { name: '创建通知模板' });
    await userEvent.click(within(modal).getByRole('button', { name: '渲染预览' }));

    const preview = await screen.findByRole('status');
    expect(within(preview).getByText('[audit.event.created] bastion')).toBeInTheDocument();
    expect(within(preview).getByText('资源 bastion')).toBeInTheDocument();
    expect(
      calls.some(
        (call) => call.method === 'POST' && call.url.endsWith('/api/v1/notification-templates/preview')
      )
    ).toBe(true);
  });

  it('shows preview validation errors as alert', async () => {
    const { fetchMock } = installFetch({ failPreview: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationTemplatePanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建模板' }));
    const modal = await screen.findByRole('dialog', { name: '创建通知模板' });
    await userEvent.click(within(modal).getByRole('button', { name: '渲染预览' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('占位符不在白名单');
  });

  it('toggles template status and deletes with confirmation', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationTemplatePanel canWrite />);

    const row = await screen.findByRole('row', { name: /运维模板/ });
    await userEvent.click(within(row).getByRole('button', { name: '停用' }));
    await userEvent.type(await screen.findByLabelText('操作理由'), '模板停用');
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'PATCH' &&
            call.url.endsWith('/api/v1/notification-templates/3') &&
            JSON.parse(call.body ?? '{}').status === 'disabled'
        )
      ).toBe(true)
    );

    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    const confirm = await screen.findByRole('dialog', { name: /确定删除这个通知模板/ });
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() =>
      expect(
        calls.some((call) => call.method === 'DELETE' && call.url.endsWith('/api/v1/notification-templates/3'))
      ).toBe(true)
    );
    expect(await screen.findByText('已删除')).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole('dialog', { name: /确定删除这个通知模板/ })).not.toBeInTheDocument()
    );
  });

  it('hides write actions for read-only viewers', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationTemplatePanel canWrite={false} />);

    await screen.findByRole('row', { name: /运维模板/ });
    expect(screen.queryByRole('button', { name: '创建模板' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '停用' })).not.toBeInTheDocument();
  });
});
