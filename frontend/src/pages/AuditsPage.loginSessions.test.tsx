import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout, warmPageModules } from '../test/warmPages';
import { AUDIT_PAGE_SIZE } from './AuditsPage';
import type { AuditEvent, LoginSession } from './types';

const summary = {
  tenant_id: 'tenant-a',
  total: 1,
  high_or_critical_total: 0,
  by_severity: {},
  by_category: {},
  by_siem_delivery_status: { failed: 0 }
};

function event(overrides: Partial<AuditEvent>): AuditEvent {
  return {
    id: 'audit-1',
    tenant_id: 'tenant-a',
    actor_id: 'user-1',
    actor_username: 'alice',
    event_type: 'auth.login.succeeded',
    category: 'activity',
    action: 'auth.login.succeeded',
    resource_type: 'user',
    resource_id: '1',
    session_id: 'sid-1',
    severity: 'low',
    message: '登录成功',
    metadata: { method: 'password', ip: '10.0.0.8', status: 'completed', user_agent: 'SecretUA/1.0' },
    sequence_number: 1,
    created_at: '2026-10-09T08:00:00Z',
    ...overrides
  };
}

const loginFailed = event({
  id: 'act-fail',
  sequence_number: 1,
  actor_id: 'anonymous',
  actor_username: 'no-such-user',
  event_type: 'auth.login.failed',
  action: 'auth.login.failed',
  message: '登录失败',
  metadata: {
    method: 'password',
    attempted_username: 'no-such-user',
    ip: '10.1.1.1',
    status: 'failed',
    user_agent: 'SecretUA/1.0',
    password: 'S3cret-Password!'
  }
});
const loginOk = event({
  id: 'act-ok',
  sequence_number: 4,
  event_type: 'auth.login.succeeded',
  metadata: { method: 'totp', ip: '10.2.2.2', status: 'completed', user_agent: 'SecretUA/1.0' }
});
const loggedOut = event({
  id: 'act-out',
  sequence_number: 3,
  event_type: 'auth.logout',
  action: 'auth.logout',
  metadata: { method: 'password', ip: '10.3.3.3', status: 'completed' }
});
const revoked = event({
  id: 'act-kick',
  sequence_number: 2,
  actor_username: 'root',
  event_type: 'auth.session.revoked',
  action: 'auth.session.revoked',
  metadata: { operator_username: 'root', status: 'completed', ip: '10.4.4.4' }
});
const unmapped = event({
  id: 'act-raw',
  sequence_number: 5,
  event_type: 'mystery.activity',
  action: 'mystery.activity',
  metadata: {}
});

function session(overrides: Partial<LoginSession>): LoginSession {
  return {
    sid: 'sid-other',
    user_id: 2,
    username: 'bob',
    method: 'oidc',
    ip: '192.0.2.10',
    issued_at: '2026-10-09T09:00:00Z',
    current: false,
    ...overrides
  };
}

const otherSession = session({});
const currentSession = session({
  sid: 'sid-self',
  user_id: 1,
  username: 'admin',
  method: 'password',
  ip: '192.0.2.1',
  issued_at: '2026-10-09T10:00:00Z',
  current: true
});

function requestUrl(input: RequestInfo | URL): URL {
  return new URL(String(input), 'http://localhost');
}

function pageQuery(url: URL): { limit: number; offset: number } {
  return {
    limit: Number(url.searchParams.get('limit') ?? AUDIT_PAGE_SIZE),
    offset: Number(url.searchParams.get('offset') ?? 0)
  };
}

function installFetch(options?: {
  admin?: boolean;
  activity?: AuditEvent[];
  sessions?: LoginSession[];
  revokeStatus?: number;
}) {
  const admin = options?.admin ?? true;
  const activity = [...(options?.activity ?? [loginFailed, revoked, loggedOut, loginOk, unmapped])].sort(
    (left, right) => right.sequence_number - left.sequence_number
  );
  let sessions = options?.sessions ?? [otherSession, currentSession];
  const revokeStatus = options?.revokeStatus ?? 204;
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = requestUrl(input);
      const path = url.pathname;
      const method = init?.method ?? 'GET';
      if (path === '/api/v1/auth/token/refresh') {
        return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
      }
      if (path === '/api/v1/auth/me') {
        return Response.json({
          id: 1,
          username: 'admin',
          display_name: '管理员',
          email: 'admin@example.com',
          is_superuser: admin,
          totp_enabled: false,
          permissions: admin ? ['admin', 'audit:read'] : ['audit:read'],
          menu_permissions: admin ? ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings'] : ['dashboard', 'audits', 'sessions']
        });
      }
      if (path === '/api/v1/auth/logout') return new Response(null, { status: 204 });
      if (path === '/api/v1/audits/reports/summary') return Response.json(summary);
      if (path === '/api/v1/audits/events') return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
      if (path === '/api/v1/audits/activity-logs') {
        const { limit, offset } = pageQuery(url);
        return Response.json({
          items: activity.slice(offset, offset + limit),
          total: activity.length,
          limit,
          offset
        });
      }
      if (path === '/api/v1/audits/login-sessions' && method === 'GET') {
        const { limit, offset } = pageQuery(url);
        const ordered = [...sessions].sort((left, right) => right.issued_at.localeCompare(left.issued_at));
        return Response.json({
          items: ordered.slice(offset, offset + limit),
          total: ordered.length,
          limit,
          offset
        });
      }
      if (path.startsWith('/api/v1/audits/login-sessions/') && path.endsWith('/revoke') && method === 'POST') {
        if (revokeStatus === 204) {
          const sid = decodeURIComponent(path.split('/login-sessions/')[1]?.replace(/\/revoke$/, '') ?? '');
          sessions = sessions.filter((item) => item.sid !== sid);
          return new Response(null, { status: 204 });
        }
        return Response.json({ detail: 'nope' }, { status: revokeStatus });
      }
      if (path.startsWith('/api/v1/auth/') && path.endsWith('/login-options')) {
        return Response.json({ enabled: false, display_name: '' });
      }
      if (path === '/api/v1/audits/online-sessions') return Response.json({ items: [], total: 0 });
      if (path === '/api/v1/session-recordings/graphical-replayable') return Response.json({ items: {} });
      if (path === '/api/v1/governance/reports') return Response.json({ items: [], total: 0 });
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
});

describe('AuditsPage login activity and sessions', () => {
  it('renders activity columns from the design and hides secrets', async () => {
    installFetch();
    history.pushState(null, '', '/audits');
    render(<App />);

    await userEvent.click(await screen.findByRole('tab', { name: '活动日志' }));
    expect(await screen.findByRole('columnheader', { name: '用户' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '事件' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '方式' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: 'IP' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '结果' })).toBeInTheDocument();
    expect(screen.queryByRole('columnheader', { name: 'UA' })).not.toBeInTheDocument();
    expect(screen.getByText('TOTP')).toBeInTheDocument();
    expect(screen.getByText('登出')).toBeInTheDocument();
    expect(screen.getByText('被强制下线（操作人：root）')).toBeInTheDocument();
    expect(screen.getAllByText('登录').length).toBeGreaterThan(0);
    expect(screen.getByText('10.2.2.2')).toBeInTheDocument();
    expect(screen.getByText(/no-such-user/)).toBeInTheDocument();
    expect(screen.getByText('（尝试）')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /no-such-user/ })).not.toBeInTheDocument();
    expect(screen.getAllByText('mystery.activity').length).toBeGreaterThan(0);
    expect(screen.queryByText('SecretUA/1.0')).not.toBeInTheDocument();
    expect(screen.queryByText('S3cret-Password!')).not.toBeInTheDocument();
    expect(screen.getByText('失败')).toBeInTheDocument();
    const rows = within(screen.getByRole('columnheader', { name: '事件' }).closest<HTMLElement>('.ant-table-wrapper') as HTMLElement)
      .getAllByRole('row')
      .map((row) => row.textContent ?? '');
    const newer = rows.findIndex((row) => row.includes('TOTP'));
    const older = rows.findIndex((row) => row.includes('（尝试）'));
    expect(newer).toBeGreaterThan(-1);
    expect(older).toBeGreaterThan(newer);
  });

  it('leaves PAM monitoring on its own page and lists login sessions for an admin', async () => {
    installFetch();
    history.pushState(null, '', '/audits');
    render(<App />);

    expect(await screen.findByRole('tab', { name: '登录会话' })).toBeVisible();
    expect(screen.queryByRole('tab', { name: '在线 PAM 会话' })).toBeNull();
    expect(screen.queryByRole('tab', { name: '在线会话' })).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('tab', { name: '登录会话' }));
    expect(await screen.findByText('仅列出本次上线后签发的登录会话；会话缓存重启后列表会清空，历史登录记录请看活动日志。')).toBeInTheDocument();
    expect(screen.getByText('当前会话')).toBeInTheDocument();
    expect(screen.getByText('OIDC')).toBeInTheDocument();
    const pane = screen.getByText('仅列出本次上线后签发的登录会话；会话缓存重启后列表会清空，历史登录记录请看活动日志。').parentElement;
    if (!pane) throw new Error('missing login session pane');
    expect(within(pane).getByRole('columnheader', { name: '操作' })).toBeInTheDocument();
    expect(within(pane).getAllByRole('button', { name: '强制下线' })).toHaveLength(2);

    const bobRow = screen.getByText('bob').closest('tr');
    if (!bobRow) throw new Error('missing bob row');
    await userEvent.click(within(bobRow).getByRole('button', { name: '强制下线' }));
    expect(await screen.findByText('下线后该会话立即失效，对方需要重新登录。')).toBeInTheDocument();
    const dialog = screen.getByRole('dialog');
    await userEvent.type(await screen.findByLabelText('操作理由'), '终止异常登录');
    await userEvent.click(within(dialog).getByRole('button', { name: '强制下线' }));
    expect(await screen.findByText('已下线')).toBeInTheDocument();
    expect(screen.queryByText('bob')).not.toBeInTheDocument();
    expect(screen.getByText('admin')).toBeInTheDocument();
  }, 20_000);

  it('warns before revoking the current session and returns to login', async () => {
    installFetch();
    history.pushState(null, '', '/audits');
    render(<App />);

    await userEvent.click(await screen.findByRole('tab', { name: '登录会话' }));
    const currentRow = (await screen.findByText('当前会话')).closest('tr');
    if (!currentRow) throw new Error('missing current session row');
    await userEvent.click(within(currentRow).getByRole('button', { name: '强制下线' }));
    expect(await screen.findByText('这是你当前的会话，下线后你将被登出。')).toBeInTheDocument();
    await userEvent.type(await screen.findByLabelText('操作理由'), '终止异常登录');
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '强制下线' }));
    expect(await screen.findByRole('heading', { name: '登录 JanusGate' })).toBeInTheDocument();
  });

  it('refreshes when the session is already gone and reports other failures', async () => {
    installFetch({ revokeStatus: 404 });
    history.pushState(null, '', '/audits');
    render(<App />);
    await userEvent.click(await screen.findByRole('tab', { name: '登录会话' }));
    const bobRow = screen.getByText('bob').closest('tr');
    if (!bobRow) throw new Error('missing bob row');
    await userEvent.click(within(bobRow).getByRole('button', { name: '强制下线' }));
    await userEvent.type(await screen.findByLabelText('操作理由'), '终止异常登录');
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '强制下线' }));
    expect(await screen.findByText('该会话已不在线')).toBeInTheDocument();

    installFetch({ revokeStatus: 500 });
    await userEvent.click(within(bobRow).getByRole('button', { name: '强制下线' }));
    await userEvent.type(await screen.findByLabelText('操作理由'), '终止异常登录');
    await userEvent.click(within(await screen.findByRole('dialog')).getByRole('button', { name: '强制下线' }));
    expect(await screen.findByText('下线失败')).toBeInTheDocument();
  }, 20_000);

  it('hides the action column for a non-admin and shows the empty state', async () => {
    installFetch({ admin: false, sessions: [] });
    history.pushState(null, '', '/audits');
    render(<App />);
    await userEvent.click(await screen.findByRole('tab', { name: '登录会话' }));
    expect(await screen.findByText('没有在线的登录会话')).toBeInTheDocument();
    const hint = screen.getByText('仅列出本次上线后签发的登录会话；会话缓存重启后列表会清空，历史登录记录请看活动日志。');
    expect(hint).toBeInTheDocument();
    const pane = hint.parentElement;
    if (!pane) throw new Error('missing login session pane');
    expect(within(pane).queryByRole('columnheader', { name: '操作' })).not.toBeInTheDocument();
    expect(within(pane).queryByRole('button', { name: '强制下线' })).not.toBeInTheDocument();
  });

  it('shows the newest activity and sessions on page one and does not repeat them', async () => {
    const activity = Array.from({ length: AUDIT_PAGE_SIZE + 1 }, (_, index) => {
      const sequence = index + 1;
      return event({
        id: `act-${sequence}`,
        sequence_number: sequence,
        actor_username: `actor-${sequence}`,
        event_type: 'auth.login.succeeded',
        action: 'auth.login.succeeded',
        message: `login-${sequence}`
      });
    });
    const sessions = Array.from({ length: AUDIT_PAGE_SIZE + 1 }, (_, index) => session({
      sid: `sid-${index}`,
      username: `sess-${index}`,
      issued_at: new Date(Date.UTC(2026, 9, 9, 0, index)).toISOString()
    }));
    installFetch({ activity, sessions });
    history.pushState(null, '', '/audits');
    render(<App />);

    await userEvent.click(await screen.findByRole('tab', { name: '活动日志' }));
    expect(await screen.findByText(`actor-${AUDIT_PAGE_SIZE + 1}`)).toBeInTheDocument();
    expect(screen.queryByText('actor-1')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('listitem', { name: '下一页' }));
    expect(await screen.findByText('actor-1')).toBeInTheDocument();
    expect(screen.queryByText(`actor-${AUDIT_PAGE_SIZE + 1}`)).not.toBeInTheDocument();
    expect(screen.queryByText('actor-2')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('tab', { name: '登录会话' }));
    expect(await screen.findByText(`sess-${AUDIT_PAGE_SIZE}`)).toBeInTheDocument();
    expect(screen.queryByText('sess-0')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('listitem', { name: '下一页' }));
    expect(await screen.findByText('sess-0')).toBeInTheDocument();
    expect(screen.queryByText(`sess-${AUDIT_PAGE_SIZE}`)).not.toBeInTheDocument();
    expect(screen.queryByText('sess-1')).not.toBeInTheDocument();

    const calls = vi.mocked(fetch).mock.calls.map((call) => String(call[0]));
    expect(calls.some((url) => url.includes('/api/v1/audits/activity-logs') && url.includes('offset=50'))).toBe(true);
    expect(calls.some((url) => url.includes('/api/v1/audits/login-sessions') && url.includes('offset=50'))).toBe(true);
  }, 20_000);

  it('renders a rate-limited password row and an SSO row without a username', async () => {
    installFetch({
      activity: [
        event({
          id: 'act-rl-password',
          sequence_number: 8,
          actor_id: 'anonymous',
          actor_username: 'alice',
          event_type: 'auth.login.rate_limited',
          action: 'auth.login.rate_limited',
          message: '登录被限流',
          metadata: {
            dimension: 'username',
            method: 'password',
            attempted_username: 'alice',
            ip: '203.0.113.9',
            rejected_count: 1,
            status: 'rate_limited'
          }
        }),
        event({
          id: 'act-rl-sso',
          sequence_number: 7,
          actor_id: 'anonymous',
          actor_username: '',
          event_type: 'auth.login.rate_limited',
          action: 'auth.login.rate_limited',
          message: '登录被限流',
          metadata: {
            dimension: 'ip',
            method: 'oidc',
            attempted_username: '',
            ip: '203.0.113.8',
            rejected_count: 1,
            status: 'rate_limited'
          }
        })
      ]
    });
    history.pushState(null, '', '/audits');
    render(<App />);
    await userEvent.click(await screen.findByRole('tab', { name: '活动日志' }));

    const table = (await screen.findByRole('columnheader', { name: '事件' })).closest<HTMLElement>('.ant-table-wrapper');
    if (!table) throw new Error('missing activity table');
    const rows = within(table).getAllByRole('row').map((row) => row.textContent ?? '');
    const passwordRow = rows.find((row) => row.includes('203.0.113.9'));
    const ssoRow = rows.find((row) => row.includes('203.0.113.8'));
    expect(passwordRow).toContain('alice');
    expect(passwordRow).toContain('（尝试）');
    expect(passwordRow).toContain('登录');
    expect(passwordRow).toContain('密码');
    expect(passwordRow).toContain('已限流');
    expect(ssoRow).toContain('OIDC');
    expect(ssoRow).toContain('已限流');
    expect(ssoRow).toContain('—');
    expect(ssoRow).not.toContain('（尝试）');
  });
});
