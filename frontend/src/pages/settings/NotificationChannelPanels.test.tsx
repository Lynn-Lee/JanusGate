import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import {
  InAppMessagePanel,
  NotificationChannelPanel,
  SystemMessageSubscriptionPanel
} from './NotificationChannelPanels';

const channels = [
  {
    id: 9,
    name: 'ops-webhook',
    url: 'https://hooks.example.test/ops',
    channel_type: 'webhook',
    event_types: ['audit.event.created'],
    status: 'active',
    credential_configured: false
  },
  {
    id: 10,
    name: '租户站内信',
    url: '',
    channel_type: 'inbox',
    event_types: ['session.created'],
    status: 'active',
    credential_configured: false
  }
];

const subscriptions = [
  {
    id: 5,
    name: '审计订阅',
    event_types: ['audit.event.created'],
    webhook_endpoint_id: 9,
    webhook_endpoint_name: 'ops-webhook',
    channel_type: 'webhook',
    recipient_user_id: null,
    status: 'active'
  }
];

const directory = {
  items: [{ id: 2, username: 'alice', display_name: '爱丽丝' }],
  total: 1
};

function installFetch(options?: { failCreate?: boolean }) {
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
    if (url.includes('/api/v1/webhook-endpoints/') && method === 'GET') {
      return Response.json({ items: channels, total: channels.length });
    }
    if (url.includes('/api/v1/webhook-endpoints/') && method === 'POST') {
      if (options?.failCreate) {
        return Response.json({ code: 'CHANNEL_HOST_NOT_ALLOWED', message: 'IM 只允许官方 host' }, { status: 400 });
      }
      return Response.json({ id: 11 });
    }
    if (url.includes('/api/v1/notification-subscriptions/') && method === 'GET') {
      return Response.json({ items: subscriptions, total: subscriptions.length });
    }
    if (url.includes('/api/v1/notification-subscriptions/') && method === 'POST') {
      return Response.json({ id: 6 });
    }
    if (url.includes('/api/v1/in-app-messages/')) {
      return Response.json({
        items: [{ id: 1, event_type: 'session.created', title: '会话已建立', created_at: '2026-12-17 10:00:00' }],
        total: 1
      });
    }
    if (url.includes('/api/v1/users/')) return Response.json(directory);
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

describe('NotificationChannelPanel', () => {
  it('lists channels with type labels and inbox target copy', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationChannelPanel canWrite />);

    const webhook = await screen.findByRole('row', { name: /ops-webhook/ });
    expect(within(webhook).getByText('通用 WebHook')).toBeInTheDocument();
    expect(within(webhook).getByText('未配置')).toBeInTheDocument();
    const inbox = screen.getByRole('row', { name: /租户站内信/ });
    expect(within(inbox).getByText('当前租户站内信')).toBeInTheDocument();
  });

  it('creates a webhook channel and omits url for inbox', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationChannelPanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建渠道' }));
    const modal = await screen.findByRole('dialog', { name: '创建通知渠道' });
    await userEvent.type(within(modal).getByLabelText('名称'), '新渠道');
    await userEvent.type(within(modal).getByLabelText('HTTPS URL'), 'https://hooks.example.test/new');
    await userEvent.click(within(modal).getByRole('button', { name: /保\s*存/ }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/webhook-endpoints/') &&
            JSON.parse(call.body ?? '{}').url === 'https://hooks.example.test/new'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已保存')).toBeInTheDocument();
  });

  it('surfaces create failures from the backend contract', async () => {
    const { fetchMock } = installFetch({ failCreate: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationChannelPanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建渠道' }));
    const modal = await screen.findByRole('dialog', { name: '创建通知渠道' });
    await userEvent.type(within(modal).getByLabelText('名称'), '钉钉渠道');
    await userEvent.type(within(modal).getByLabelText('HTTPS URL'), 'https://evil.example.test/hook');
    await userEvent.click(within(modal).getByRole('button', { name: /保\s*存/ }));
    expect(await screen.findByText('IM 只允许官方 host')).toBeInTheDocument();
  });

  it('hides the create action for read-only viewers', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationChannelPanel canWrite={false} />);

    await screen.findByRole('row', { name: /ops-webhook/ });
    expect(screen.queryByRole('button', { name: '创建渠道' })).not.toBeInTheDocument();
  });
});

describe('SystemMessageSubscriptionPanel', () => {
  it('lists subscriptions with channel and recipient columns', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SystemMessageSubscriptionPanel canWrite />);

    const row = await screen.findByRole('row', { name: /审计订阅/ });
    expect(within(row).getByText('ops-webhook（通用 WebHook）')).toBeInTheDocument();
    expect(within(row).getByText('—')).toBeInTheDocument();
    expect(within(row).getByText('启用')).toBeInTheDocument();
  });

  it('requires a recipient when the selected channel is inbox', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SystemMessageSubscriptionPanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建订阅' }));
    const modal = await screen.findByRole('dialog', { name: '创建系统消息订阅' });
    await userEvent.type(within(modal).getByLabelText('名称'), '站内信订阅');
    await userEvent.click(within(modal).getByLabelText('通知渠道'));
    await userEvent.click(await screen.findByTitle('租户站内信（站内信）'));
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));

    expect(await screen.findByText('站内信必须指定接收人')).toBeInTheDocument();
    expect(calls.some((call) => call.method === 'POST' && call.url.includes('/api/v1/notification-subscriptions/'))).toBe(false);
  });

  it('creates a subscription on a non-inbox channel without recipient', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<SystemMessageSubscriptionPanel canWrite />);

    await userEvent.click(await screen.findByRole('button', { name: '创建订阅' }));
    const modal = await screen.findByRole('dialog', { name: '创建系统消息订阅' });
    await userEvent.type(within(modal).getByLabelText('名称'), 'WebHook 订阅');
    await userEvent.click(within(modal).getByLabelText('通知渠道'));
    await userEvent.click(await screen.findByTitle('ops-webhook（通用 WebHook）'));
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/notification-subscriptions/') &&
            JSON.parse(call.body ?? '{}').webhook_endpoint_id === 9
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已保存')).toBeInTheDocument();
  });
});

describe('InAppMessagePanel', () => {
  it('lists inbox messages of the current user', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<InAppMessagePanel />);

    const row = await screen.findByRole('row', { name: /会话已建立/ });
    expect(within(row).getByText('session.created')).toBeInTheDocument();
    expect(within(row).getByText('2026-12-17 10:00:00')).toBeInTheDocument();
  });
});


it('edits without posting back a masked credential and queues one test delivery', async () => {
  const { fetchMock, calls } = installFetch();
  vi.stubGlobal('fetch', fetchMock);
  renderWith(<NotificationChannelPanel canWrite />);
  const channel = within(await screen.findByRole('row', { name: /ops-webhook/ }));
  await userEvent.click(channel.getByRole('button', { name: /编\s*辑/ }));
  const editor = within(await screen.findByRole('dialog'));
  await userEvent.type(editor.getByLabelText('名称'), '-2');
  await userEvent.click(editor.getByRole('button', { name: /保\s*存/ }));
  await waitFor(() => expect(calls.some(c => c.method === 'PATCH')).toBe(true));
  expect(JSON.parse(calls.find(c => c.method === 'PATCH')!.body!)).toEqual({
    name: 'ops-webhook-2', status: 'active', event_types: ['audit.event.created']
  });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  await userEvent.click((await screen.findAllByRole('button', { name: '测试投递' }))[0]);
  await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: /确\s*认/ }));
  await waitFor(() => expect(calls.filter(c => c.url.endsWith('/webhook-endpoints/9/test'))).toHaveLength(1));
});

it('confirms subscription disable and deletion', async () => {
  const { fetchMock, calls } = installFetch();
  vi.stubGlobal('fetch', fetchMock);
  renderWith(<SystemMessageSubscriptionPanel canWrite />);
  for (const [name, method] of [[/停\s*用/, 'PATCH'], [/删\s*除/, 'DELETE']] as const) {
    await userEvent.click(await screen.findByRole('button', { name }));
    const modal = within(await screen.findByRole('dialog'));
    if (method === 'DELETE') await userEvent.type(modal.getByLabelText('操作理由'), 'review');
    else expect(modal.queryByLabelText('操作理由')).toBeNull();
    await userEvent.click(modal.getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => expect(calls.some(c => c.method === method && c.url.endsWith('/notification-subscriptions/5'))).toBe(true));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  }
});
