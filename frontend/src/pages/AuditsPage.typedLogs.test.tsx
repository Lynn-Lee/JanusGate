import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import type { AuditEvent } from './types';

const user = {
  id: 1,
  username: 'admin',
  display_name: '管理员',
  email: 'admin@example.com',
  is_superuser: true,
  totp_enabled: false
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

const operateLog = event({
  id: 'op-1',
  metadata: { name: 'web-1', password: secret }
});
const passwordLog = event({
  id: 'pw-1',
  category: 'password_change',
  event_type: 'auth.password_change',
  action: 'credential.rotate',
  resource_type: 'account',
  resource_id: '3',
  actor_id: 'system',
  actor_username: 'system',
  message: '凭据轮换失败',
  metadata: {
    status: 'failed',
    protocol: 'ssh',
    account_username: 'deploy',
    rotation_id: 9,
    secret_id: secret
  }
});
const selfServiceLog = event({
  id: 'pw-2',
  category: 'password_change',
  action: 'password.change',
  resource_type: 'user',
  resource_id: '1',
  actor_id: 'user-1',
  actor_username: 'alice',
  message: '登录密码已修改',
  metadata: { status: 'completed', password: secret }
});
const jobLog = event({
  id: 'job-1',
  category: 'job',
  event_type: 'job.run.completed',
  action: 'job.completed',
  resource_type: 'automation_job',
  resource_id: 'msg-1',
  message: 'ansible.playbook completed',
  metadata: {
    job_type: 'ansible.playbook',
    status: 'completed',
    target_count: 2,
    password: secret
  }
});

function list(items: AuditEvent[]) {
  return { items, total: items.length, limit: 50, offset: 0 };
}

function installFetch(logs?: { operate: AuditEvent[]; password: AuditEvent[]; job: AuditEvent[] }) {
  const typed = logs ?? { operate: [operateLog], password: [passwordLog, selfServiceLog], job: [jobLog] };
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/me')) return Response.json(user);
      if (url.endsWith('/api/v1/audits/reports/summary')) return Response.json(summary);
      if (url.endsWith('/api/v1/audits/events')) return Response.json(list([]));
      if (url.endsWith('/api/v1/audits/operate-logs')) return Response.json(list(typed.operate));
      if (url.endsWith('/api/v1/audits/activity-logs')) return Response.json(list([]));
      if (url.endsWith('/api/v1/audits/file-transfers')) return Response.json(list([]));
      if (url.endsWith('/api/v1/audits/password-changes')) return Response.json(list(typed.password));
      if (url.endsWith('/api/v1/audits/job-logs')) return Response.json(list(typed.job));
      if (url.endsWith('/api/v1/audits/online-sessions')) return Response.json({ items: [], total: 0 });
      if (url.includes('/api/v1/session-recordings/graphical-replayable')) return Response.json({ items: {} });
      if (url.endsWith('/api/v1/governance/reports')) return Response.json({ items: [], total: 0 });
      return Response.json({ items: [], total: 0 });
    })
  );
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('janusgate-access-token', 'token-1');
  vi.restoreAllMocks();
});

describe('AuditsPage typed logs', () => {
  it('shows operate, password and job fields on the existing tabs', async () => {
    installFetch();
    history.pushState(null, '', '/audits');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '审计日志' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '操作日志' }));
    expect(await screen.findByRole('columnheader', { name: '操作人' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '动作' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '摘要' })).toBeInTheDocument();
    expect(screen.getByText('alice')).toBeInTheDocument();
    expect(screen.getByText('asset.create')).toBeInTheDocument();
    expect(screen.getByText('asset:7')).toBeInTheDocument();
    expect(screen.getByText('创建资产 web-1')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('tab', { name: '改密日志' }));
    expect(await screen.findByRole('columnheader', { name: '操作人或系统' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '方式' })).toBeInTheDocument();
    expect(screen.getByText('系统')).toBeInTheDocument();
    expect(screen.getByText('deploy')).toBeInTheDocument();
    expect(screen.getByText('自动轮换')).toBeInTheDocument();
    expect(screen.getByText('失败')).toBeInTheDocument();
    expect(screen.getByText('自助')).toBeInTheDocument();
    expect(screen.getByText('成功')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('tab', { name: '作业日志' }));
    expect(await screen.findByRole('columnheader', { name: '发起人' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '作业类型' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '目标数' })).toBeInTheDocument();
    expect(screen.getByText('ansible.playbook')).toBeInTheDocument();
    expect(screen.getByText('2')).toBeInTheDocument();
    expect(screen.getByText('成功')).toBeInTheDocument();
    expect(screen.queryByText(secret)).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: '审计日志' })).toBeInTheDocument();
  });

  it('keeps the existing empty state on the three tabs', async () => {
    installFetch({ operate: [], password: [], job: [] });
    history.pushState(null, '', '/audits');
    render(<App />);

    await userEvent.click(await screen.findByRole('tab', { name: '操作日志' }));
    expect(await screen.findByText('暂无操作日志。')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '改密日志' }));
    expect(await screen.findByText('暂无改密日志。')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '作业日志' }));
    expect(await screen.findByText('暂无作业日志。')).toBeInTheDocument();
  });
});
