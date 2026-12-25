import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout } from '../test/warmPages';

fullPageAsyncTimeout();
const user = { id: 21, username: 'pat', tenant_id: 'alpha', is_superuser: true, display_name: 'Pat',
  menu_permissions: ['assets', 'workflows', 'sessions', 'audits', 'rbac'] };
const asset = { id: 1, name: 'Edge', address: 'edge.example', description: 'West', platform_id: 1, username: 'deploy',
  connect_protocols: ['ssh', 'telnet'], port: 22, is_active: true, is_favorite: true };
const platform = { id: 1, name: 'Linux', category: 'host', asset_type: 'host', is_active: true, protocols: '["ssh"]' };
const account = { account_id: '27', username: 'ops', protocol: 'ssh', verify_status: 'success' };
const target = { asset_id: '1', account_id: '27', protocol: 'ssh', action: 'session.connect' };
const grant = { ...target, id: 'g-1', subject_id: '21', status: 'active', expires_at: '2099-12-20T12:00:00Z' };
const list = (...items: unknown[]) => ({ items, total: items.length });
type Handler = (body: Record<string, unknown>) => Response;
function mount(path: string, overrides: Record<string, unknown> = {}) {
  const records: Record<string, unknown> = {
    '/auth/token/refresh': { access_token: 'test-access', refresh_token: 'test-refresh' },
    '/auth/me': user, '/assets/': [asset], '/assets/platforms': [platform],
    '/assets/1/connectable-accounts': list(account), '/workflows/grants/active': list(),
    '/workflows/requests': list(), '/sessions/': list(), ...overrides
  };
  const requests: { method: string; path: string; body?: Record<string, unknown> }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const key = input.replace('/api/v1', '').split('?')[0];
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    const method = init?.method ?? 'GET';
    requests.push({ method, path: key, body });
    const response = records[method + ' ' + key] ?? records[input.replace('/api/v1', '')] ?? records[key] ?? list();
    return typeof response === 'function' ? (response as Handler)(body) : Response.json(response);
  }));
  history.pushState(null, '', path);
  render(<App />);
  return requests;
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('jg.locale', 'en-US');
  vi.restoreAllMocks();
  vi.spyOn(window, 'open').mockReturnValue(null);
});

it('keeps only a tenant-specific asset visit and retries submission without duplicating drafts', async () => {
  let attempt = 0;
  const calls = mount('/dashboard', {
    '/auth/me': { ...user, is_superuser: false, permissions: ['sessions:connect', 'assets:read'], menu_permissions: ['assets', 'sessions'] },
    'POST /workflows/requests': { id: 'draft' },
    'POST /workflows/requests/draft/submit': () => ++attempt === 1 ?
      Response.json({ request_id: 'submit-42' }, { status: 503 }) : Response.json({})
  });
  await userEvent.click(await screen.findByRole('button', { name: 'Connect' }));
  const drawer = within(await screen.findByRole('dialog'));
  expect(drawer.getByRole('radio', { name: 'TELNET' })).toBeDisabled();
  const submit = await drawer.findByRole('button', { name: 'Submit Access Request' });
  expect(submit).toBeDisabled();
  await userEvent.click(drawer.getByText('2 hours'));
  fireEvent.change(drawer.getByLabelText('Request reason'), { target: { value: 'Inspect disk' } });
  await userEvent.click(submit);
  expect(await drawer.findByText(/submit-42/)).toBeVisible();
  await userEvent.click(submit);
  expect(await drawer.findByText('Access request submitted')).toBeVisible();
  expect(calls.filter(c => c.method === 'POST' && c.path === '/workflows/requests')).toEqual([
    { method: 'POST', path: '/workflows/requests', body: { ...target, metadata: {}, reason: 'Inspect disk', requested_ttl_seconds: 7200 } }
  ]);
  expect(JSON.parse(localStorage.getItem('jg.workspace.recentAssets.alpha.21')!)).toEqual([{ assetId: 1, touchedAt: expect.any(String) }]);
  expect(calls.some(c => c.path.startsWith('/admin/') || c.path === '/accounts/')).toBe(false);
});

it('uses only the matching active grant and changes to review on the service decision', async () => {
  const calls = mount('/workspace/assets?view=card&protocol=ssh&q=West', {
    '/workflows/grants/active': list({ ...grant, subject_id: '99', id: 'other' }, grant),
    '/sessions/connection-token': () => Response.json({ detail: { code: 'ASSET_LOGIN_REVIEW_REQUIRED' } }, { status: 403 })
  });
  await userEvent.click(await screen.findByRole('button', { name: 'Connect' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Start Session' }));
  expect(await screen.findByText('Asset login review required')).toBeVisible();
  fireEvent.change(screen.getByLabelText('Request reason'), { target: { value: 'Emergency' } });
  await userEvent.click(screen.getByRole('button', { name: /review/i }));
  await waitFor(() => expect(calls.find(c => c.path === '/workflows/asset-login-reviews')?.body)
    .toMatchObject({ action: 'asset_login.review', reason: 'Emergency', account_id: '27' }));
  expect(calls.find(c => c.path === '/sessions/connection-token')?.body?.jit_grant_id).toBe('g-1');
  expect(calls.some(c => c.path === '/sessions/')).toBe(false);
});

it('renders graphical leases without displaying or persisting tickets', async () => {
  mount('/assets', {
    '/assets/': [{ ...asset, connect_protocols: ['rdp'] }], '/assets/1/connectable-accounts': list(),
    '/workflows/grants/active': list({ ...grant, account_id: 'deploy', protocol: 'rdp' }),
    '/sessions/graphical-token': { lease_id: 'lease-123', session_id:'desktop-123', graphical_ticket: 'ticket-private', expires_at: grant.expires_at }
  });
  await userEvent.click(await screen.findByRole('button', { name: 'Connect' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Start Session' }));
  expect(await screen.findByText('lease-123')).toBeVisible();
  expect(document.body).not.toHaveTextContent('ticket-private');
  expect(JSON.stringify(localStorage)).not.toContain('ticket-private');
  const open = vi.spyOn(window, 'open').mockReturnValue(null);
  await userEvent.click(screen.getByRole('button', { name: 'Open Web Terminal' }));
  expect(open).toHaveBeenCalledWith('/connect/desktop-123?protocol=rdp','_blank','noopener');
});

it('does not query audit, account or inventory data for an approvals-only overview', async () => {
  const calls = mount('/console/overview', { '/auth/me': { ...user, is_superuser: false,
    permissions: ['workflow:approve'], menu_permissions: ['workflows'] },
    '/workflows/requests': list({ ...target, id: 'r', status: 'pending', requested_ttl_seconds: 7200,
      reason: 'Verify backup', requester_username: 'Pat' }) });
  expect(await screen.findByText('Verify backup')).toBeVisible();
  expect(screen.getByText('SSH · 120 min')).toBeVisible();
  expect(screen.getByRole('link', { name: 'Review' })).toHaveAttribute('href', '/console/approvals?requestId=r');
  expect(calls.map(c => c.path)).toEqual(['/auth/token/refresh', '/auth/me', '/in-app-messages/', '/workflows/requests']);
  expect(screen.queryByText('Active PAM Sessions')).toBeNull();
});

it('retains individual metric retries but retries both failed alert feeds together', async () => {
  let attempts = 0;
  const fail = () => Response.json({ message: 'offline', request_id: 'metric-503' }, { status: 503 });
  mount('/console/overview', {
    '/audits/online-sessions': fail, '/workflows/requests': fail, '/asset-nodes/ungrouped-assets': fail,
    '/audits/reports/summary': fail, '/audits/events': () => ++attempts <= 2 ?
      Response.json({ request_id: 'feed-' + attempts }, { status: 503 }) : Response.json(list())
  });
  await screen.findByText('Quick Actions');
  const kpis = within(document.querySelector<HTMLElement>('.jg-kpis')!);
  expect(await kpis.findAllByRole('alert')).toHaveLength(4);
  expect(kpis.getAllByRole('button', { name: 'Retry' })).toHaveLength(4);
  const alerts = within(screen.getByText('Recent High-Severity Alerts').closest<HTMLElement>('.ant-card')!);
  expect(alerts.getAllByRole('alert')).toHaveLength(1);
  expect(alerts.getByText(/feed-1/)).toBeVisible();
  expect(alerts.getByText(/feed-2/)).toBeVisible();
  await userEvent.click(alerts.getByRole('button', { name: 'Retry' }));
  await waitFor(() => expect(attempts).toBe(4));
  expect(alerts.queryByRole('alert')).toBeNull();
});

it('refreshes grants in place after submission and can connect on approval', async () => {
  let polls = 0;
  mount('/workspace/assets', {
    '/workflows/grants/active': () => Response.json(++polls === 1 ? list() : list(grant)),
    'POST /workflows/requests': { id: 'r1' }, 'POST /workflows/requests/r1/submit': {}
  });
  await userEvent.click(await screen.findByRole('button', { name: 'Connect' }));
  const drawer = within(await screen.findByRole('dialog'));
  fireEvent.change(await drawer.findByLabelText('Request reason'), { target: { value: 'Inspect disk' } });
  await userEvent.click(drawer.getByRole('button', { name: 'Submit Access Request' }));
  expect(await drawer.findByRole('button', { name: 'Start Session' })).toBeEnabled();
  expect(polls).toBe(2);
});

it('localizes platform types and limits a tenant admin to reading global templates', async () => {
  localStorage.setItem('jg.locale', 'zh-CN');
  mount('/platforms', { '/auth/me': { ...user, is_superuser: false, permissions: ['admin', 'assets:write', 'assets:read'] },
    '/assets/platforms': [platform, { ...platform, id: 2, name: 'Kubernetes', asset_type: undefined, category: 'cloud' }] });
  expect(await screen.findAllByText('云与容器')).toHaveLength(2);
  expect(screen.getAllByText('主机')).toHaveLength(2);
  expect(screen.queryByRole('button', { name: /新建平台|编\s*辑|删\s*除/ })).toBeNull();
});

it('shows protected roles read-only and hides writes for a reader', async () => {
  mount('/users?tab=roles', {
    '/auth/me': { ...user, is_superuser: false, permissions: ['rbac:read'], menu_permissions: ['rbac'] },
    '/users/': list(user),
    '/user-groups/': list({ id: 7, name: 'Operators' }),
    '/role-bindings/': list(
      { id: 'b1', role_id: 'r', subject_type: 'user', subject_id: '21' },
      { id: 'b2', role_id: 'r', subject_type: 'user_group', subject_id: '7' }),
    '/roles/': list({ id: 'r', name: 'user', display_name: 'Member', is_builtin: true, scope_type: 'system',
      permissions: ['assets:read'], menu_permissions: ['assets'] })
  });
  expect(await screen.findByRole('row', { name: /Member.*Pat/ })).toBeVisible();
  expect(screen.getByRole('row', { name: /Member.*Operators/ })).toBeVisible();
  await userEvent.click(await screen.findByRole('button', { name: 'View Details' }));
  const drawer = within(await screen.findByRole('dialog'));
  expect(drawer.getByText('Built-in roles cannot be edited or deleted')).toBeVisible();
  expect(drawer.queryByRole('button', { name: 'Save' })).toBeNull();
  expect(drawer.getByRole('checkbox', { name: 'assets:read' })).toBeDisabled();
  expect(screen.queryByRole('button', { name: 'New Role' })).toBeNull();
});

it('limits user managers to user actions and surfaces a duplicate username with its request id', async () => {
  mount('/users', { '/auth/me': { ...user, is_superuser: false, permissions: ['users:manage'], menu_permissions: [] },
    '/admin/users/': list({ ...user, auth_type: 'local', is_active: true, security_key_count: 1, mfa_method: 'security_key' }),
    'POST /admin/users/': () => Response.json({ detail: 'USERNAME_EXISTS', request_id: 'user-409' }, { status: 409 }) });
  await userEvent.click((await screen.findAllByRole('button', { name: /New User/ }))[0]);
  const drawer = within(await screen.findByRole('dialog'));
  fireEvent.change(drawer.getByLabelText('Username'), { target: { value: 'pat' } });
  fireEvent.change(drawer.getByLabelText('Password'), { target: { value: 'Test-only-42!' } });
  await userEvent.click(drawer.getByRole('button', { name: 'Save' }));
  expect(await drawer.findByText('Username already in use')).toBeVisible();
  expect(drawer.getByText(/user-409/)).toBeVisible();
  expect(screen.queryByRole('tab', { name: 'User Groups' })).toBeNull();
});

it('looks up a platform protocol and edits the serialized selection', async () => {
  const protocol = { id: 'ssh', protocol_id: 'ssh', name: 'SSH', is_primary: true, default_port: 22,
    channel_wired: true, credential_types: ['password'] };
  const calls = mount('/platforms', { '/assets/platforms/1/protocols': list(protocol),
    '/protocols/by-asset-type/host': list(protocol) });
  await userEvent.click(await screen.findByRole('button', { name: 'View Protocols' }));
  expect(await screen.findByText('Primary')).toBeVisible();
  fireEvent.keyDown(screen.getByRole('dialog'), { key: 'Escape', keyCode: 27 });
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  await userEvent.click(screen.getByRole('button', { name: 'Edit' }));
  const drawer = within(await screen.findByRole('dialog'));
  fireEvent.change(drawer.getByLabelText('Name'), { target: { value: 'Servers' } });
  await userEvent.click(drawer.getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(calls.find(c => c.method === 'PATCH')?.body)
    .toEqual({ name: 'Servers', category: 'host', is_active: true, protocols: '["ssh"]' }));
});

it.each([
  [{ max_uses: null, remaining_uses: null }, 'Unlimited within window', true],
  [{ max_uses: 1, used_count: 0 }, '1 / 1 uses left', true],
  [{ constraints: { max_uses: 4, used_count: 3 } }, 'Last 1 / 4 use left', true],
  [{ max_uses: 3, remaining_uses: 0 }, 'Exhausted', false],
  [{ status: 'expired', expires_at: '2025-01-01T10:00:00Z' }, 'Expired', false]
] as const)('renders grant usage %s', async (limits, label, allowed) => {
  mount('/assets', { '/workflows/grants/active': list({ ...grant, ...limits }) });
  await userEvent.click(await screen.findByRole('button', { name: 'Connect' }));
  const drawer = within(await screen.findByRole('dialog'));
  expect(await drawer.findByText(label)).toBeVisible();
  if (allowed) expect(drawer.getByRole('button', { name: 'Start Session' })).toBeEnabled();
  else {
    expect(drawer.queryByText('Start Session')).toBeNull();
    expect(drawer.getByRole('button', { name: 'Submit Access Request' })).toBeDisabled();
  }
});

it('offers renewal within 15 minutes without spending the remaining use', async () => {
  const calls = mount('/assets', { '/workflows/grants/active': list({
    ...grant, expires_at: new Date(Date.now() + 600000).toISOString(), max_uses: 3, remaining_uses: 2
  }) });
  await userEvent.click(await screen.findByRole('button', { name: 'Connect' }));
  await userEvent.click(await screen.findByRole('button', { name: 'Request renewal' }));
  expect(await screen.findByLabelText('Request reason')).toBeVisible();
  expect(calls.some(c => c.path.includes('connection-token'))).toBe(false);
});


it('counts the complete favorites result and hydrates a recent asset beyond the first page', async () => {
  mount('/dashboard', {
    '/assets/?favorite=true&offset=0&limit=8': { items: [asset], total: 20 },
    '/assets/?offset=0&limit=100&ids=501': list({ ...asset, id: 501, name: 'Beyond page one' }),
    '/sessions/': list({ id: 's', asset_id: '501', status: 'closed', protocol: 'ssh' })
  });
  expect(await screen.findByText('20')).toBeVisible();
  expect(await screen.findByText('Beyond page one')).toBeVisible();
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('ids=501'))).toBe(true));
});

it('searches the server from the JIT drawer and hydrates the selected asset', async () => {
  mount('/workspace/requests', {
    '/assets/?q=501&offset=0&limit=25': list({ ...asset, id: 501, name: 'Server 501' }),
    '/assets/?offset=0&limit=100&ids=501': list({ ...asset, id: 501, name: 'Server 501' })
  });
  await userEvent.click(await screen.findByRole('button', { name: 'New Access Request' }));
  const input = await screen.findByRole('combobox', { name: 'Asset' });
  await userEvent.type(input, '501');
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('q=501&offset=0'))).toBe(true));
  await userEvent.click(await screen.findByText(/Server 501/, { selector: '.ant-select-item-option-content' }));
  await waitFor(() => expect(vi.mocked(fetch).mock.calls.some(([url]) => String(url).includes('ids=501'))).toBe(true));
});

it('opens a ready panel when a permanent session popup is blocked and never submits a ticket', async () => {
  const popup = vi.spyOn(window, 'open').mockReturnValue(null);
  const calls = mount('/workspace/assets?view=card', {
    '/assets/': [{ ...asset, connect_protocols: ['ssh'], access_mode: 'permanent', default_account_id: '27' }],
    '/sessions/connection-token': { connection_token: 'temporary' },
    'POST /sessions/': { id: 'direct', connection_url: 'ssh://example.test' }
  });
  await userEvent.click(await screen.findByTestId('asset-card-direct-connect-1'));
  expect(await screen.findByRole('button', { name: 'Open Web Terminal' })).toBeEnabled();
  expect(popup).toHaveBeenCalledWith('about:blank', '_blank');
  expect(calls.filter(c => c.method === 'POST').map(c => c.path)).toEqual(['/auth/token/refresh', '/sessions/connection-token', '/sessions/']);
  expect(calls.find(c => c.path === '/sessions/connection-token')?.body).toEqual(target);
});

it('keeps a matching JIT grant on the single-account shortcut', async () => {
  vi.spyOn(window, 'open').mockReturnValue(null);
  const calls = mount('/workspace/assets?view=card', {
    '/assets/': [{ ...asset, connect_protocols: ['ssh'], access_mode: 'jit_required', default_account_id: '27' }],
    '/workflows/grants/active': list({ ...grant, subject_id: '5', id: 'wrong' }, grant),
    '/sessions/connection-token': { connection_token: 'temporary' }, 'POST /sessions/': { id: 'jit' }
  });
  await userEvent.click(await screen.findByTestId('asset-card-direct-connect-1'));
  await screen.findByRole('button', { name: 'Open Web Terminal' });
  expect(calls.find(c => c.path === '/sessions/connection-token')?.body?.jit_grant_id).toBe('g-1');
});

it('fetches an off-list request by id and closes without losing the search', async () => {
  mount('/workspace/requests?q=ops&tab=invalid&status=invalid&requestId=outside', {
    '/workflows/requests/outside': { ...target, id: 'outside', status: 'pending', requester_id: '21',
      requested_ttl_seconds: 1800, reason: 'Off-list approval', asset_name: 'Ops server' }
  });
  const dialog = within(await screen.findByRole('dialog'));
  expect(dialog.getByText('Off-list approval')).toBeVisible();
  await userEvent.click(dialog.getByRole('button', { name: /close/i }));
  await waitFor(() => expect(location.search).toBe('?q=ops'));
});

