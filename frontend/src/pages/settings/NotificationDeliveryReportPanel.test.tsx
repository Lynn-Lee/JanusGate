import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { NotificationDeliveryReportPanel } from './NotificationDeliveryReportPanel';

const reportBody = {
  total: 25,
  limit: 20,
  offset: 0,
  status_counts: { pending: 5, delivered: 12, failed: 6, dead_letter: 2 },
  failed_count: 6,
  dead_letter_count: 2,
  attempts_distribution: { '0': 5, '1': 12, '2': 6, '3+': 2 },
  recent_failures: [
    {
      id: 9,
      event_type: 'session.created',
      status: 'dead_letter',
      attempts: 3,
      last_error: 'WEBHOOK_DELIVERY_HTTP_FAILED',
      updated_at: '2026-12-18T11:00:00Z'
    }
  ],
  items: [
    {
      id: 25,
      notification_rule_id: 2,
      webhook_endpoint_id: 9,
      event_type: 'audit.event.created',
      status: 'failed',
      attempts: 1,
      last_error: 'WEBHOOK_DELIVERY_TRANSPORT_FAILED',
      created_at: '2026-12-18T10:00:00Z',
      updated_at: '2026-12-18T10:05:00Z'
    }
  ]
};

function installFetch(options?: { failReport?: boolean; empty?: boolean }) {
  const calls: { url: string; method: string }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true, permissions: ['admin'] });
    }
    if (url.includes('/api/v1/notification-deliveries/report')) {
      if (options?.failReport) {
        return Response.json({ code: 'INTERNAL', message: '报表加载失败' }, { status: 500 });
      }
      if (options?.empty) {
        return Response.json({
          ...reportBody,
          total: 0,
          status_counts: { pending: 0, delivered: 0, failed: 0, dead_letter: 0 },
          failed_count: 0,
          dead_letter_count: 0,
          attempts_distribution: { '0': 0, '1': 0, '2': 0, '3+': 0 },
          recent_failures: [],
          items: []
        });
      }
      return Response.json(reportBody);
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

describe('NotificationDeliveryReportPanel', () => {
  it('renders status counts, attempts distribution and recent failures', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationDeliveryReportPanel />);

    expect(await screen.findByText('总量 25')).toBeInTheDocument();
    expect(screen.getByText('已送达 12')).toBeInTheDocument();
    expect(screen.getByText('失败合计 6')).toBeInTheDocument();
    expect(screen.getByText('死信合计 2')).toBeInTheDocument();
    expect(screen.getByText('尝试 3+ 次 2')).toBeInTheDocument();
    const failureRow = screen.getByRole('row', { name: /WEBHOOK_DELIVERY_HTTP_FAILED/ });
    expect(within(failureRow).getByText('session.created')).toBeInTheDocument();
    const itemRow = screen.getByRole('row', { name: /WEBHOOK_DELIVERY_TRANSPORT_FAILED/ });
    expect(within(itemRow).getByText('audit.event.created')).toBeInTheDocument();
  });

  it('shows empty state when no deliveries match', async () => {
    const { fetchMock } = installFetch({ empty: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationDeliveryReportPanel />);

    expect(await screen.findByText('没有符合条件的投递记录')).toBeInTheDocument();
    expect(screen.queryByText('最近失败')).not.toBeInTheDocument();
  });

  it('shows error state with retry', async () => {
    const { fetchMock } = installFetch({ failReport: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationDeliveryReportPanel />);

    expect(await screen.findByRole('alert')).toHaveTextContent('报表加载失败');
    expect(screen.getByRole('button', { name: /重\s*试/ })).toBeInTheDocument();
  });

  it('applies status/channel/event/rule filters to the query', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationDeliveryReportPanel />);

    await screen.findByText('总量 25');
    await userEvent.click(screen.getByLabelText('状态'));
    await userEvent.click(await screen.findByTitle('失败待重试'));
    await userEvent.click(screen.getByLabelText('渠道'));
    await userEvent.click(await screen.findByTitle('钉钉'));
    await userEvent.type(screen.getByLabelText('事件类型'), 'session.created');
    await userEvent.type(screen.getByLabelText('规则 ID'), '2');
    await userEvent.click(screen.getByRole('button', { name: /查\s*询/ }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.url.includes('status=failed') &&
            call.url.includes('channel_type=dingtalk') &&
            call.url.includes('event_type=session.created') &&
            call.url.includes('rule_id=2')
        )
      ).toBe(true)
    );
  });

  it('paginates server-side with offset', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationDeliveryReportPanel />);

    await screen.findByText('总量 25');
    await userEvent.click(screen.getByTitle('2'));
    await waitFor(() =>
      expect(calls.some((call) => call.url.includes('offset=20') && call.url.includes('limit=20'))).toBe(true)
    );
  });

  it('reset clears filters back to the unfiltered query', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<NotificationDeliveryReportPanel />);

    await screen.findByText('总量 25');
    await userEvent.type(screen.getByLabelText('事件类型'), 'session.created');
    await userEvent.click(screen.getByRole('button', { name: /查\s*询/ }));
    await waitFor(() => expect(calls.some((call) => call.url.includes('event_type=session.created'))).toBe(true));
    await userEvent.click(screen.getByRole('button', { name: /重\s*置/ }));
    await waitFor(() => {
      const last = calls[calls.length - 1];
      expect(last.url).not.toContain('event_type=');
    });
  });
});