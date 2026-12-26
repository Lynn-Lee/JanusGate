import { render,screen,within,waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout, warmPageModules } from '../test/warmPages';
import type { AuditEvent } from './types';

const user = {
  id: 1,
  username: 'admin',
  display_name: '管理员',
  email: 'admin@example.com',
  is_superuser: true,
  totp_enabled: false,
  menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings']
};

const summary = {
  tenant_id: 'tenant-a',
  total: 3,
  high_or_critical_total: 0,
  by_severity: {},
  by_category: {},
  by_siem_delivery_status: { failed: 0 }
};

const secret = 'plaintext-password-do-not-log';

function event(overrides: Partial<AuditEvent>): AuditEvent {
  return {
    id: 'audit-1',
    tenant_id: 'tenant-a',
    actor_id: 'user-1',
    actor_username: 'alice',
    event_type: 'asset.create',
    category: 'operate',
    action: 'asset.create',
    resource_type: 'asset',
    resource_id: '7',
    session_id: null,
    severity: 'low',
    message: '创建资产 web-1',
    metadata: {},
    sequence_number: 1,
    created_at: '2026-10-09T08:00:00Z',
    ...overrides
  };
}

const olderAsset = event({
  id: 'op-old',
  sequence_number: 1,
  action: 'asset.create',
  event_type: 'asset.create',
  metadata: { resource_name: 'older-host', password: secret }
});
const newerAsset = event({
  id: 'op-new',
  sequence_number: 4,
  action: 'asset.update',
  event_type: 'asset.update',
  message: '不要把字段值显示出来',
  metadata: { resource_name: 'web-1', changed_fields: ['name', 'address'], password: secret }
});
const deletedAsset = event({
  id: 'op-deleted',
  sequence_number: 3,
  action: 'asset.delete',
  event_type: 'asset.delete',
  resource_id: '8',
  metadata: { resource_name: 'retired-web' }
});
const unmappedOperate = event({
  id: 'op-raw',
  sequence_number: 2,
  action: 'mystery.action',
  event_type: 'mystery.event',
  metadata: {}
});
const passwordLog = event({
  id: 'pw-1',
  sequence_number: 1,
  category: 'password_change',
  event_type: 'auth.password_change',
  action: 'credential.rotate',
  resource_type: 'account',
  resource_id: '3',
  actor_id: 'system',
  actor_username: 'system',
  message: 'ROTATION_ERROR_DO_NOT_SHOW raw failure text',
  metadata: {
    status: 'failed',
    protocol: 'ssh',
    account_username: 'deploy',
    asset_name: 'prod-linux',
    rotation_id: 9,
    error: 'ROTATION_ERROR_DO_NOT_SHOW',
    secret_id: secret
  }
});
const selfServiceLog = event({
  id: 'pw-2',
  sequence_number: 2,
  category: 'password_change',
  action: 'password.change',
  event_type: 'auth.password_change',
  resource_type: 'user',
  resource_id: '1',
  actor_id: 'user-1',
  actor_username: 'alice',
  message: '登录密码已修改',
  metadata: { status: 'completed', password: secret }
});
const unmappedPassword = event({
  id: 'pw-raw',
  sequence_number: 3,
  category: 'password_change',
  action: 'password.reset',
  event_type: 'auth.password_reset',
  metadata: { status: 'queued' }
});
const jobLog = event({
  id: 'job-1',
  sequence_number: 1,
  category: 'job',
  event_type: 'job.run.completed',
  action: 'job.completed',
  resource_type: 'automation_job',
  resource_id: 'msg-1',
  actor_id: 'system',
  actor_username: 'system',
  message: 'ansible.playbook completed',
  metadata: {
    job_type: 'ansible.playbook',
    playbook_name: 'linux-baseline.yml',
    check_mode: true,
    status: 'completed',
    target_count: 2,
    password: secret
  }
});
const plainPlaybook = event({
  id: 'job-plain',
  sequence_number: 4,
  category: 'job',
  event_type: 'job.run.completed',
  action: 'job.completed',
  metadata: {
    job_type: 'ansible.playbook',
    playbook_name: 'site.yml',
    check_mode: false,
    status: 'completed',
    target_count: 1
  }
});
const adhocLog = event({
  id: 'job-2',
  sequence_number: 2,
  category: 'job',
  event_type: 'job.run.failed',
  action: 'job.failed',
  metadata: {
    job_type: 'job.adhoc',
    status: 'failed',
    target_count: 1,
    error_code: 'ADHOC_ERROR_DO_NOT_SHOW'
  }
});
const unmappedJob = event({
  id: 'job-raw',
  sequence_number: 3,
  category: 'job',
  event_type: 'job.run.custom',
  action: 'job.custom',
  metadata: { job_type: 'account.verify', status: 'completed' }
});

function list(items: AuditEvent[], params: URLSearchParams) {
  const offset = Number(params.get('offset'));
  const limit = Number(params.get('limit') ?? 50);
  return { items: items.slice(offset, offset + limit), total: items.length, limit, offset };
}

function installFetch(logs?: { operate: AuditEvent[]; password: AuditEvent[]; job: AuditEvent[] }, events: AuditEvent[] = []) {
  const typed = logs ?? {
    operate: [olderAsset, unmappedOperate, deletedAsset, newerAsset],
    password: [passwordLog, selfServiceLog, unmappedPassword],
    job: [jobLog, adhocLog, unmappedJob, plainPlaybook]
  };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
      }
      if (url.endsWith('/api/v1/auth/me')) return Response.json(user);
      if (url.endsWith('/api/v1/audits/reports/summary')) return Response.json(summary);
      const { pathname, searchParams } = new URL(url, 'http://localhost');
      if (pathname === '/api/v1/audits/events') return Response.json(list(events.filter(e=>{
        const q=searchParams.get('q')||'';
        return [e.actor_username,e.resource_id].join(' ').toLowerCase().includes(q)
          && (!searchParams.has('category')||e.category===searchParams.get('category'))
          && (!searchParams.has('result')||(e.event_type.endsWith('.failed')?'failed':e.metadata?.status)===searchParams.get('result'))
          && (!searchParams.has('start_time')||e.created_at>=searchParams.get('start_time')!);
      }),searchParams));
      if (pathname === '/api/v1/audits/operate-logs') return Response.json(list(typed.operate, searchParams));
      if (pathname === '/api/v1/audits/activity-logs') return Response.json(list([], searchParams));
      if (pathname === '/api/v1/audits/file-transfers') return Response.json(list([], searchParams));
      if (pathname === '/api/v1/audits/password-changes') return Response.json(list(typed.password, searchParams));
      if (pathname === '/api/v1/audits/job-logs') return Response.json(list(typed.job, searchParams));
      if (url.endsWith('/api/v1/audits/online-sessions')) return Response.json({ items: [], total: 0 });
      if (url.includes('/api/v1/session-recordings/graphical-replayable')) return Response.json({ items: {} });
      if (url.endsWith('/api/v1/governance/reports')) return Response.json({ items: [], total: 0 });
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

function rowsInTable(header: string): string[] {
  const column = screen.getByRole('columnheader', { name: header });
  const table = column.closest<HTMLElement>('.ant-table-wrapper');
  if (!table) throw new Error(`missing table for ${header}`);
  return within(table)
    .getAllByRole('row')
    .map((row) => row.textContent ?? '');
}

describe('AuditsPage typed logs', () => {
  it('removes one filter, drops category and resets the typed server offset', async () => {
    installFetch();
    history.pushState(null, '', '/console/audits?tab=activity&actor=ops&page=2&category=job&severity=medium');
    render(<App />);
    const chips = await screen.findByTestId('audit-filter-chips');
    expect(fetch).toHaveBeenCalledWith('/api/v1/audits/activity-logs?actor=ops&severity=medium&limit=50&offset=50', expect.anything());
    await userEvent.click(within(chips).getByRole('img', { name: '移除筛选 操作人: ops' }));
    expect(location.search).toBe('?tab=activity&severity=medium');
    expect(fetch).toHaveBeenCalledWith('/api/v1/audits/activity-logs?severity=medium&limit=50&offset=0', expect.anything());
  });

  it('maps the three tabs and falls back to the raw event type', async () => {
    installFetch();
    history.pushState(null, '', '/audits');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '审计日志' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '操作日志' }));
    expect(await screen.findByRole('columnheader', { name: '操作人' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '动作' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '摘要' })).toBeInTheDocument();
    expect(screen.getByText('更新')).toBeInTheDocument();
    expect(screen.getByText('资产 · web-1')).toBeInTheDocument();
    expect(screen.getByText('修改了：name、address')).toBeInTheDocument();
    expect(screen.getByText('删除')).toBeInTheDocument();
    expect(screen.getByText('资产 · retired-web')).toBeInTheDocument();
    expect(screen.getByText('创建')).toBeInTheDocument();
    expect(screen.getByText('资产 · older-host')).toBeInTheDocument();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
    expect(screen.getAllByText('mystery.event').length).toBeGreaterThan(0);
    expect(screen.queryByText('mystery.action')).not.toBeInTheDocument();
    expect(screen.queryByText('查看详情')).not.toBeInTheDocument();
    const operateRows = rowsInTable('摘要');
    const newer = operateRows.findIndex((row) => row.includes('资产 · web-1'));
    const older = operateRows.findIndex((row) => row.includes('资产 · older-host'));
    expect(newer).toBeGreaterThan(-1);
    expect(older).toBeGreaterThan(newer);

    await userEvent.click(screen.getByRole('tab', { name: '改密日志' }));
    expect(await screen.findByRole('columnheader', { name: '操作人' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '方式' })).toBeInTheDocument();
    expect(screen.getByText('系统')).toBeInTheDocument();
    expect(screen.getByText('deploy @ prod-linux')).toBeInTheDocument();
    expect(screen.getByText('轮换')).toBeInTheDocument();
    expect(screen.getByText('失败')).toBeInTheDocument();
    expect(screen.getByText('自助改密')).toBeInTheDocument();
    expect(screen.getByText('登录密码')).toBeInTheDocument();
    expect(screen.queryByText('auth.password_change')).not.toBeInTheDocument();
    expect(screen.getByText('成功')).toBeInTheDocument();
    expect(screen.getAllByText('auth.password_reset').length).toBeGreaterThan(0);
    expect(screen.queryByText('ROTATION_ERROR_DO_NOT_SHOW')).not.toBeInTheDocument();
    expect(screen.queryByText('ROTATION_ERROR_DO_NOT_SHOW raw failure text')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('tab', { name: '作业日志' }));
    expect(await screen.findByRole('columnheader', { name: '发起人' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '作业类型' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '目标数' })).toBeInTheDocument();
    expect(screen.getByText('系统')).toBeInTheDocument();
    expect(screen.getByText('Playbook：linux-baseline.yml（检查模式）')).toBeInTheDocument();
    expect(screen.getByText('Playbook：site.yml')).toBeInTheDocument();
    expect(screen.getByText('临时命令')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(screen.getAllByText('成功').length).toBeGreaterThan(0);
    expect(screen.getByText('失败')).toBeInTheDocument();
    expect(screen.getAllByText('job.run.custom').length).toBeGreaterThan(0);
    expect(screen.queryByText('account.verify')).not.toBeInTheDocument();
    expect(screen.queryByText('ADHOC_ERROR_DO_NOT_SHOW')).not.toBeInTheDocument();
    expect(screen.queryByText(secret)).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: '审计日志' })).toBeInTheDocument();
  });

  it('pages typed logs on the server without subdividing the first 50 rows', async () => {
    const operate = Array.from({ length: 51 }, (_, i) => event({ id: String(i), actor_username: 'actor-' + i }));
    installFetch({ operate, password: [], job: [] });
    history.pushState(null, '', '/audits');
    render(<App />);
    await userEvent.click(await screen.findByRole('tab', { name: '操作日志' }));
    const panel = within(screen.getByRole('tabpanel', { name: '操作日志' }));
    expect(await panel.findAllByText(/^actor-/)).toHaveLength(50);
    await userEvent.click(panel.getByTitle('2'));
    expect(await panel.findByText('actor-50')).toBeVisible();
    expect(panel.queryByText('actor-0')).toBeNull();
    expect(fetch).toHaveBeenCalledWith('/api/v1/audits/operate-logs?limit=50&offset=50', expect.anything());
  });

  it('uses the same empty state on the three tabs', async () => {
    installFetch({ operate: [], password: [], job: [] });
    history.pushState(null, '', '/audits');
    render(<App />);

    await userEvent.click(await screen.findByRole('tab', { name: '操作日志' }));
    expect(await screen.findByText('还没有记录')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '改密日志' }));
    expect(await screen.findByText('还没有记录')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '作业日志' }));
    expect(await screen.findByText('还没有记录')).toBeInTheDocument();
  });
});

it('searches beyond the first server page and resets pagination', async () => {
  installFetch(undefined, Array.from({ length: 51 }, (_, i) => event({ id: String(i), actor_username: 'user-' + i })));
  history.pushState(null, '', '/audits');
  render(<App />);
  expect(await screen.findByText('user-0')).toBeVisible();
  expect(screen.getAllByText(/^user-/)).toHaveLength(50);
  const panel = screen.getByRole('tabpanel', { name: '全部事件' });
  expect(panel.querySelectorAll('.ant-pagination')).toHaveLength(1);
  await userEvent.click(within(panel).getByTitle('2'));
  expect(await within(panel).findByText('user-50')).toBeVisible();
  await userEvent.type(within(panel).getByRole('searchbox'), 'user-50');
  await waitFor(()=>expect(fetch).toHaveBeenCalledWith('/api/v1/audits/events?q=user-50', expect.anything()));
  expect(location.search).not.toContain('page');
  expect(await within(panel).findByText('user-50')).toBeVisible();
}, 15000);

it.each(['result=failed', 'from=2026-10-09T08:00:00Z&to=2026-10-09T09:00:00Z'])(
  'forwards filters to the server for %s', async query => {
    localStorage.setItem('jg.locale', 'en-US');
    installFetch(undefined, [event({ event_type: 'auth.login.failed',siem_delivery_status:'failed' }),
      event({ id: 'older', created_at: '2026-10-09T07:59:59Z' })]);
    history.pushState(null, '', '/audits?' + query);
    render(<App />);
    expect(await screen.findByText('auth.login.failed')).toBeVisible();
    expect(fetch).toHaveBeenCalledWith(expect.stringContaining(query.startsWith('from')?'start_time=':'result=failed'),expect.anything());
    expect(screen.queryByText('asset.create')).toBeNull();
  }
);

it('filters all events by actor, resource, category and result and persists filters in the URL', async () => {
  installFetch(undefined, [
    event({ id: 'a', event_type: 'auth.login.failed', category: 'auth', actor_username: 'Alice', resource_id: 'host-a' }),
    event({ id: 'b', event_type: 'session.close', category: 'session', actor_username: 'bob', resource_id: 'host-b' })
  ]);
  history.pushState(null, '', '/audits?keep=1');
  render(<App />);
  expect(await screen.findByText('session.close')).toBeVisible();
  const search = screen.getByLabelText('关键词 / 资源 / 操作人');
  await userEvent.type(search, 'alice');
  expect(screen.queryByText('session.close')).toBeNull();
  expect(screen.getByText('auth.login.failed')).toBeVisible();
  await userEvent.clear(search);
  await userEvent.type(search, 'host-b');
  expect(screen.queryByText('auth.login.failed')).toBeNull();
  await userEvent.clear(search);
  await userEvent.click(screen.getByRole('combobox', { name: '事件类型' }));
  await userEvent.click(await screen.findByText('身份认证', { selector: '.ant-select-item-option-content' }));
  expect(screen.queryByText('session.close')).toBeNull();
  expect(fetch).toHaveBeenCalledWith('/api/v1/audits/events?category=auth', expect.anything());
  await userEvent.click(screen.getByRole('combobox', { name: '结果' }));
  await userEvent.click(await screen.findByText('成功', { selector: '.ant-select-item-option-content *' }));
  expect(await screen.findByText('当前筛选无匹配结果')).toBeVisible();
  expect(location.search).toContain('result=success');
  await userEvent.click(screen.getByRole('button', { name: '重置' }));
  expect(await screen.findByText('session.close')).toBeVisible();
  expect(location.search).toBe('?keep=1');
}, 15000);

it('shows removable filter chips, time presets and a separate filtered empty state', async () => {
  installFetch(undefined, []);
  history.pushState(null, '', '/audits');
  render(<App />);
  expect(await screen.findByText('暂无审计记录')).toBeVisible();
  expect(screen.queryByTestId('audit-filter-chips')).toBeNull();

  await userEvent.click(screen.getByTestId('audit-time-preset-24h'));
  expect(await screen.findByTestId('audit-empty-filtered')).toHaveTextContent('当前筛选无匹配结果');
  expect(new URLSearchParams(location.search).get('preset')).toBe('24h');
  const start = Date.parse(new URLSearchParams(location.search).get('start_time')!);
  expect(Math.abs(Date.now() - start - 86400000)).toBeLessThan(60000);
  await userEvent.type(screen.getByPlaceholderText('操作人'), 'bob');
  const chips = screen.getByTestId('audit-filter-chips');
  expect(chips).toHaveTextContent('最近 24 小时');
  expect(chips).toHaveTextContent('操作人: bob');

  await userEvent.click(within(chips).getByRole('img', { name: '移除筛选 最近 24 小时' }));
  expect(location.search).toBe('?actor=bob');
  await userEvent.click(screen.getByTestId('audit-filter-clear-all'));
  expect(location.search).toBe('');
  expect(await screen.findByText('暂无审计记录')).toBeVisible();
}, 15000);
