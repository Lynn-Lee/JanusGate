import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';

const user = { id: 1, username: 'admin', display_name: '管理员', email: 'admin@example.com', is_superuser: true, totp_enabled: false, menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings'] };
const asset = { id: 1, name: '生产 SSH 主机', address: '10.0.0.10', platform_id: 1, port: 22, username: 'root', is_active: true, description: '核心主机', created_at: '2026-07-01T00:00:00Z' };
const platform = { id: 1, name: 'Linux', category: 'host', protocols: '["ssh"]', is_active: true };
const request = { id: 'req-1', tenant_id: 'default', requester_id: '1', requester_username: 'admin', asset_id: '1', account_id: 'root', protocol: 'ssh', action: 'session.connect', reason: '排障', requested_ttl_seconds: 1800, status: 'pending', created_at: '2026-07-01T00:00:00Z', submitted_at: null, decided_at: null, expires_at: null, revoked_at: null, decision_reason: '', approver_id: '', approver_username: '', grant_id: '', metadata: {} };
const grant = { id: 'grant-1', tenant_id: 'default', workflow_request_id: 'req-1', subject_id: '1', asset_id: '1', account_id: 'root', protocol: 'ssh', action: 'session.connect', status: 'active', issued_at: '2026-07-01T00:01:00Z', expires_at: '2026-07-01T00:31:00Z', revoked_at: null, max_session_ttl_seconds: 1800, constraints: {} };
const audit = { id: 'audit-1', tenant_id: 'default', actor_id: '1', actor_username: 'admin', event_type: 'workflow.request.approved', category: 'workflow', action: 'approve', resource_type: 'workflow_request', resource_id: 'req-1', session_id: null, severity: 'medium', message: '审批通过', metadata: { token: 'secret-token', safe: 'visible' }, sequence_number: 1, created_at: '2026-07-01T00:02:00Z' };
const auditReportSummary = {
  tenant_id: 'tenant-a',
  total: 12,
  high_or_critical_total: 3,
  by_severity: { high: 2, critical: 1, medium: 4, low: 5 },
  by_category: { workflow: 5, session: 4, connector: 3 },
  by_siem_delivery_status: { delivered: 9, failed: 3 }
};
const auditComplianceReport = {
  schema_version: 'janusgate.audit-compliance.v1',
  export_format: 'json',
  content_type: 'application/vnd.janusgate.audit-compliance+json;version=1',
  download_filename: 'janusgate-soc2-access-tenant-a-20260705T154000Z.json',
  tenant_id: 'tenant-a',
  template: 'soc2-access',
  total: 2,
  event_ids: ['audit-1', 'audit-2'],
  hash_chain_start: 'sha256-start',
  hash_chain_end: 'sha256-end',
  period_start: '2026-07-05T15:30:00Z',
  period_end: '2026-07-05T15:35:00Z',
  generated_at: '2026-07-05T15:40:00Z',
  report_signature: 'hmac-sha256-signed',
  report_signature_algorithm: 'hmac-sha256',
  report_signature_key_id: 'local-secret-key',
  worm_storage_status: 'recorded',
  worm_record_id: 'worm-report-1',
  worm_sequence_number: 1,
  worm_content_hash: 'sha256-report-payload'
};
const licenseSummary = {
  configured_edition: 'enterprise',
  effective_edition: 'community',
  license_status: 'invalid',
  enabled_features: ['audit_reports', 'core_pam', 'workflow_jit'],
  disabled_features: ['admin_console', 'edition_feature_flags', 'license_management'],
  expires_at: null
};
const session = { id: 'session-1', asset_id: '1', account_id: 'root', connector_id: 'connector-1', protocol: 'ssh', status: 'active', connection_url: 'ssh://10.0.0.10', workflow_request_id: 'req-1', jit_grant_id: 'grant-1', created_at: '2026-07-01T00:03:00Z', updated_at: '2026-07-01T00:03:00Z', closed_at: null, audit_event_ids: [] };
const sessionCommand = {
  id: 11,
  tenant_id: 'tenant-a',
  recording_id: 1,
  session_id: 'session-1',
  sequence: 1,
  command: 'sudo systemctl restart nginx',
  exit_code: 0,
  output_excerpt: 'password=[REDACTED]',
  occurred_at: '2026-07-04T10:10:00Z'
};
const organization = { id: 'org-a', tenant_id: 'tenant-a', name: 'Tenant A Ops', status: 'active' };
const team = { id: 'team-a', tenant_id: 'tenant-a', organization_id: 'org-a', name: 'Ops Team' };
const project = { id: 'project-a', tenant_id: 'tenant-a', organization_id: 'org-a', team_id: 'team-a', name: 'Production Project', status: 'active' };
const account = {
  id: 1,
  tenant_id: 'tenant-a',
  asset_id: 1,
  username: 'deploy',
  protocol: 'ssh',
  secret_id: 'sec_tenant_a_deploy',
  organization_id: 'org-a',
  team_id: 'team-a',
  project_id: 'project-a',
  status: 'active',
  rotation_policy: 'manual',
  use_token_request: false,
  token_ttl_seconds: 900,
  credential_type: 'private_key'
};
const passwordAccount = {
  ...account,
  id: 3,
  username: 'passwd-user',
  secret_id: 'sec_password_user',
  credential_type: 'password'
};
const k8sAccount = {
  ...account,
  id: 2,
  username: 'deploy-sa',
  protocol: 'k8s',
  secret_id: 'sec_k8s_bootstrap',
  use_token_request: false,
  token_ttl_seconds: 900
};
const rotation = {
  id: 7,
  tenant_id: 'tenant-a',
  account_id: 1,
  status: 'scheduled',
  reason: 'quarterly rotation',
  requested_by: 'admin',
  scheduled_at: '2026-07-04T10:00:00Z'
};
const sshCa = {
  id: 3,
  tenant_id: 'tenant-a',
  name: 'Tenant A SSH CA',
  public_key: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITenantACa',
  status: 'active',
  validity_seconds: 1800
};
const sshTrustBundle = {
  items: [
    {
      ca_id: 3,
      name: 'Tenant A SSH CA',
      public_key: 'ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITenantACa',
      trusted_asset_ids: [1]
    }
  ],
  total: 1
};
const sshCertificate = {
  id: 5,
  tenant_id: 'tenant-a',
  ca_id: 3,
  asset_id: 1,
  account_id: 1,
  principal: 'deploy',
  public_key: 'ssh-ed25519 AAAAC3NzaClient',
  serial: 'serial-5',
  certificate_body: 'ssh-ed25519-cert-v01@openssh.com AAAAissued',
  requested_by: 'admin',
  valid_after: '2026-07-04T10:00:00Z',
  valid_before: '2026-07-04T10:30:00Z',
  status: 'issued',
  revoked_at: null,
  revoke_reason: null
};

function installFetch() {
  return vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) return Response.json(user);
    if (url.endsWith('/api/v1/assets/') && method === 'GET') return Response.json([asset]);
    if (url.endsWith('/api/v1/assets/platforms')) return Response.json([platform]);
    if (url.endsWith('/api/v1/asset-nodes/') && method === 'GET') {
      return Response.json({
        items: [{ id: 'node-root', tenant_id: 'default', parent_id: null, name: '根', is_root: true, ancestor_ids: [] }]
      });
    }
    if (url.endsWith('/api/v1/asset-nodes/ungrouped-assets')) return Response.json({ items: [] });
    if (url.endsWith('/api/v1/workflows/requests') && method === 'GET') return Response.json({ items: [request], total: 1 });
    if (url.endsWith('/api/v1/workflows/grants/active')) return Response.json({ items: [grant], total: 1 });
    if (url.endsWith('/api/v1/sessions/') && method === 'GET') return Response.json({ items: [session], total: 1 });
    if (url.includes('/api/v1/session-recordings/graphical-replayable')) return Response.json({ items: {} });
    if (url.endsWith('/api/v1/session-recordings/1/commands') && method === 'GET') return Response.json({ items: [sessionCommand], total: 1 });
    if (url.endsWith('/api/v1/audits/events')) return Response.json({ items: [audit], total: 1, limit: 50, offset: 0 });
    if (url.endsWith('/api/v1/audits/reports/summary')) return Response.json(auditReportSummary);
    if (url.endsWith('/api/v1/audits/reports/compliance?template=soc2-access')) return Response.json(auditComplianceReport);
    if (url.endsWith('/api/v1/admin/license-summary')) return Response.json(licenseSummary);
    if (url.endsWith('/api/v1/admin/license-config') && method === 'POST') {
      return Response.json({
        ...licenseSummary,
        effective_edition: 'enterprise',
        license_status: 'active',
        enabled_features: ['admin_console', 'audit_reports', 'core_pam', 'license_management', 'workflow_jit'],
        disabled_features: []
      });
    }
    if (url.endsWith('/api/v1/tenancy/organizations')) return Response.json({ items: [organization], total: 1 });
    if (url.endsWith('/api/v1/tenancy/teams')) return Response.json({ items: [team], total: 1 });
    if (url.endsWith('/api/v1/tenancy/projects')) return Response.json({ items: [project], total: 1 });
    if (url.endsWith('/api/v1/accounts/') && method === 'GET') return Response.json({ items: [account, k8sAccount, passwordAccount], total: 3 });
    if (url.endsWith('/api/v1/accounts/1/rotations') && method === 'GET') {
      return Response.json({ items: [rotation], total: 1 });
    }
    if (url.endsWith('/api/v1/accounts/2/rotations') && method === 'GET') {
      return Response.json({ items: [], total: 0 });
    }
    if (url.endsWith('/api/v1/accounts/1/push') && method === 'POST') {
      return Response.json({ job_id: 'push-1', job_type: 'account.push', status: 'queued', account_id: 1 }, { status: 202 });
    }
    if (url.endsWith('/api/v1/accounts/1/verify-gateway') && method === 'POST') {
      return Response.json({
        job_id: 'gw-1',
        job_type: 'account.verify_gateway',
        status: 'queued',
        account_id: 1,
        gateway_verify_status: 'verifying'
      }, { status: 202 });
    }
    if (url.endsWith('/api/v1/accounts/1/backups') && method === 'POST') {
      return Response.json({ job_id: 'bak-1', job_type: 'account.backup', status: 'queued', account_id: 1 }, { status: 202 });
    }
    if (url.endsWith('/api/v1/accounts/1/backups') && method === 'GET') {
      return Response.json({
        items: [{ id: 9, account_id: 1, message_id: 'bak-1', secret_id: 'sec_tenant_a_deploy', created_at: '2026-10-03T00:00:00Z' }],
        total: 1
      });
    }
    if (url.endsWith('/api/v1/accounts/1/rotations') && method === 'POST') {
      return Response.json({ ...rotation, id: 8, reason: 'console requested rotation' }, { status: 201 });
    }
    if (url.endsWith('/api/v1/accounts/1') && method === 'PATCH') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      return Response.json({ ...account, ...body });
    }
    if (url.endsWith('/api/v1/accounts/2') && method === 'PATCH') {
      const body = JSON.parse(String(init?.body ?? '{}')) as Record<string, unknown>;
      return Response.json({ ...k8sAccount, ...body });
    }
    if (url.endsWith('/api/v1/ssh-certificate-authorities/') && method === 'GET') {
      return Response.json({ items: [sshCa], total: 1 });
    }
    if (url.endsWith('/api/v1/ssh-certificate-authorities/trust-bundle')) {
      return Response.json(sshTrustBundle);
    }
    if (url.endsWith('/api/v1/ssh-certificates/') && method === 'GET') {
      return Response.json({ items: [sshCertificate], total: 1 });
    }
    if (url.endsWith('/api/v1/ssh-certificates/5/revoke') && method === 'POST') {
      return Response.json({ ...sshCertificate, status: 'revoked', revoke_reason: 'console revoked' });
    }
    if (url.endsWith('/health')) return Response.json({ status: 'ok', version: '0.1.0' });
    if (url.endsWith('/api/v1/users/') && method === 'GET') return Response.json({ items: [], total: 0 });
    if (url.endsWith('/api/v1/login-acls/')) return Response.json({ items: [], total: 0 });
    if (url.endsWith('/api/v1/login-asset-acls/')) return Response.json({ items: [], total: 0 });
    if (url.endsWith('/api/v1/connect-method-acls/')) return Response.json({ items: [], total: 0 });
    if (url.endsWith('/api/v1/account-templates/') || url.includes('/api/v1/account-templates')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.endsWith('/api/v1/automation/jobs/runs')) return Response.json({ items: [], total: 0 });
    if (url.endsWith('/api/v1/zones/')) return Response.json({ items: [], total: 0 });
    if (url.endsWith('/api/v1/user-groups/') || url.includes('/api/v1/user-groups')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.endsWith('/api/v1/roles/') || url.includes('/api/v1/roles/')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.includes('/api/v1/workflows/ticket-flows')) return Response.json({ items: [], total: 0 });
    if (url.endsWith('/api/v1/governance/preferences')) {
      return Response.json({
        items: [
          { key: 'locale', value: 'zh-CN' },
          { key: 'page_size', value: 20 },
          { key: 'theme', value: 'light' }
        ]
      });
    }
    if (url.endsWith('/api/v1/governance/labels/') || url.includes('/api/v1/governance/labels')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.endsWith('/api/v1/governance/settings')) {
      return Response.json({
        items: [
          { key: 'session_idle_timeout_minutes', value: 30 },
          { key: 'password_min_length', value: 8 },
          { key: 'weak_password_check_enabled', value: true },
          { key: 'ui_timezone', value: 'Asia/Singapore' }
        ]
      });
    }
    if (url.endsWith('/api/v1/governance/leak-passwords')) {
      return Response.json({ items: [], total: 0, builtin_count: 5 });
    }
    if (url.endsWith('/api/v1/governance/reports')) {
      return Response.json({
        items: [
          { id: null, name: '审计汇总', template_key: 'audit-summary', description: '聚合计数', builtin: true },
          { id: null, name: 'SOC2 访问合规', template_key: 'soc2-access', description: '合规导出', builtin: true }
        ],
        total: 2
      });
    }
    if (url.endsWith('/api/v1/zones/gateway-candidates/')) return Response.json([]);
    if (url.endsWith('/api/v1/auth/security-keys/')) {
      return Response.json({ items: [], total: 0 });
    }
    if (url.endsWith('/api/v1/auth/radius/settings')) {
      return Response.json({
        enabled: false,
        host: '',
        port: 1812,
        timeout_seconds: 5,
        nas_identifier: 'janusgate',
        secret_configured: false
      });
    }
    if (url.includes('/api/v1/auth/oidc/settings')) {
      return Response.json({
        enabled: false,
        display_name: '',
        issuer_url: '',
        client_id: '',
        client_secret_configured: false,
        scopes: 'openid profile email',
        callback_url: 'https://example.test/api/v1/auth/oidc/callback'
      });
    }
    if (url.includes('/api/v1/webhook-endpoints')) return Response.json({ items: [], total: 0 });
    if (url.includes('/api/v1/notification-rules')) return Response.json({ items: [], total: 0 });
    if (url.includes('/api/v1/notification-subscriptions')) return Response.json({ items: [], total: 0 });
    if (url.includes('/api/v1/in-app-messages')) return Response.json({ items: [], total: 0 });
    if (url.includes('/api/v1/admin/users/') && !url.includes('security-keys')) {
      return Response.json({ items: [], total: 0, limit: 50, offset: 0 });
    }
    return Response.json(session);
  });
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch());
});

describe('MVP pages', () => {
  it('shows Assets JIT CTA linked to Workflow', async () => {
    history.pushState(null, '', '/assets');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '资产列表' })).toBeInTheDocument();
    expect(await screen.findByText('根节点只用于组织树，不能挂资产或授权。')).toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    await userEvent.click(await screen.findByText('连接'));
    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: '发起 JIT 申请' })[0]).toHaveAttribute('href', '/workflow');
    expect(screen.getByRole('link', { name: '连接' })).toHaveAttribute('href', '/workflow');
  });

  it('hides manage/connect switch from non-admin users', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json({
          id: 2,
          username: 'bob',
          display_name: '普通用户',
          email: 'bob@example.com',
          is_superuser: false,
          totp_enabled: false,
          menu_permissions: ['dashboard', 'assets', 'sessions']
        });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '资产列表' })).toBeInTheDocument();
    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    expect(screen.queryByText('根节点只用于组织树，不能挂资产或授权。')).not.toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: '管理' })).not.toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.getByRole('link', { name: '连接' })).toHaveAttribute('href', '/workflow');
  });

  it('shows Workflow request and active grant panels and creates a server-backed session', async () => {
    history.pushState(null, '', '/workflow');
    render(<App />);

    expect(await screen.findByRole('heading', { name: 'Workflow/JIT 申请审批' })).toBeInTheDocument();
    expect(await screen.findByText('Active grants')).toBeInTheDocument();
    expect(await screen.findByText('req-1')).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: '创建会话' }));
    expect(await screen.findByRole('heading', { name: '会话列表' })).toBeInTheDocument();
    expect(await screen.findByText('session-1')).toBeInTheDocument();
  });

  it('loads Sessions from the backend when local cache is empty', async () => {
    history.pushState(null, '', '/sessions');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '会话列表' })).toBeInTheDocument();
    expect(await screen.findByText('session-1')).toBeInTheDocument();
    expect(screen.queryByText('当前尚无会话。请在 Workflow/JIT 页面使用 active grant 创建会话。')).not.toBeInTheDocument();
  });

  it('loads a session recording command timeline for playback review', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/sessions');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '会话列表' })).toBeInTheDocument();
    await userEvent.clear(screen.getByLabelText('Recording ID'));
    await userEvent.type(screen.getByLabelText('Recording ID'), '1');
    await userEvent.click(screen.getByRole('button', { name: '加载回放时间线' }));

    expect(await screen.findByText('sudo systemctl restart nginx')).toBeInTheDocument();
    expect(screen.getByText('password=[REDACTED]')).toBeInTheDocument();
    expect(screen.queryByText('raw-secret')).not.toBeInTheDocument();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/session-recordings/1/commands',
        expect.any(Object)
      )
    );
  });

  it('shows 重放 on session rows with replayable graphical recordings and opens in-console player', async () => {
    const fallback = installFetch();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/v1/session-recordings/graphical-replayable')) {
        return Response.json({ items: { 'session-1': 7 } });
      }
      if (url.endsWith('/api/v1/session-recordings/7/graphical-playback')) {
        return Response.json({
          recording_id: 7,
          tenant_id: 'tenant-a',
          status: 'completed',
          storage_uri: 'local://tenant-a/graphical/7.guac',
          byte_count: 12,
          content_sha256: 'a'.repeat(64),
          started_at: '2026-09-30T12:00:00Z',
          ended_at: '2026-09-30T12:01:00Z',
          session_id: 'session-1',
          subject_id: 'user-1',
          asset_id: 'asset-win',
          account_id: 'Administrator',
          protocol: 'rdp',
          audit_marks: []
        });
      }
      if (url.endsWith('/api/v1/session-recordings/7/graphical-content')) {
        return new Response(new Blob(['guac-stream']), {
          status: 200,
          headers: { 'content-type': 'application/octet-stream' }
        });
      }
      return fallback(input, init);
    });
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/sessions');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '会话列表' })).toBeInTheDocument();
    await waitFor(() => {
      expect(fetchMock.mock.calls.some((call) => String(call[0]).includes('graphical-replayable'))).toBe(true);
    });
    expect(await screen.findByText('当前有 1 条可重放录像。', {}, { timeout: 3000 })).toBeInTheDocument();
    const replayButton = await screen.findByRole('button', { name: /重\s*放/ });
    await userEvent.click(replayButton);
    expect(await screen.findByLabelText('图形会话重放')).toBeInTheDocument();
    expect(await screen.findByText(/asset-win/)).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: /播\s*放/ })).toBeInTheDocument();
    expect(screen.queryByText('下载 .guac 录像')).not.toBeInTheDocument();
  });

  it('creates and joins a session share without exposing connection data', async () => {
    const fallback = installFetch();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/session-sharing/sessions/session-1/shares') && init?.method === 'POST') {
        return Response.json({
          share_id: 'share-1',
          session_id: 'session-1',
          participant_user_id: '2',
          status: 'active',
          expires_at: '2026-07-01T00:08:00Z',
          created_at: '2026-07-01T00:03:00Z',
          share_token: 'opaque-share-token'
        }, { status: 201 });
      }
      if (url.endsWith('/api/v1/session-sharing/shares/share-1/join') && init?.method === 'POST') {
        return Response.json({
          join_id: 'join-1',
          share_id: 'share-1',
          session_id: 'session-1',
          participant_user_id: '2',
          status: 'active',
          joined_at: '2026-07-01T00:04:00Z',
          left_at: null
        }, { status: 201 });
      }
      return fallback(input, init);
    });
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/sessions');
    render(<App />);

    expect(await screen.findByText('session-1')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '创建共享' }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.type(within(dialog).getByLabelText('观察者用户 ID'), '2');
    await userEvent.click(within(dialog).getByRole('button', { name: '创建共享' }));
    expect(await screen.findByText('opaque-share-token')).toBeInTheDocument();
    expect(screen.queryByText('ssh://10.0.0.10')).not.toBeInTheDocument();

    await userEvent.type(screen.getByLabelText('分享 ID'), 'share-1');
    await userEvent.type(screen.getByLabelText('分享 Token'), 'opaque-share-token');
    await userEvent.click(screen.getByRole('button', { name: '加入观察' }));
    expect(await screen.findByText('观察状态：active')).toBeInTheDocument();
  });

  it('redacts sensitive audit metadata in detail drawer', async () => {
    history.pushState(null, '', '/audits');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '审计日志' })).toBeInTheDocument();
    await userEvent.click(await screen.findByText('查看脱敏 metadata'));
    const drawer = await screen.findByRole('dialog');
    expect(within(drawer).getByText(/visible/)).toBeInTheDocument();
    expect(within(drawer).getByText(/\*\*\*\*\*\*/)).toBeInTheDocument();
    expect(screen.queryByText('secret-token')).not.toBeInTheDocument();
  });

  it('shows audit report summary without exposing raw audit details', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/audits');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '审计日志' })).toBeInTheDocument();
    expect(await screen.findByText('报表总事件')).toBeInTheDocument();
    expect(await screen.findByText('报表中心')).toBeInTheDocument();
    expect(await screen.findByText('审计汇总')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.getByText('高危事件')).toBeInTheDocument();
    expect(screen.getByText('SIEM failed')).toBeInTheDocument();
    expect(screen.getAllByText('3')).toHaveLength(2);
    expect(screen.queryByText('secret-token')).not.toBeInTheDocument();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/audits/reports/summary',
        expect.any(Object)
      )
    );
  });

  it('downloads a signed compliance report without exposing raw audit details', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: vi.fn(() => 'blob:compliance-report') });
    Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
    const clickMock = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    history.pushState(null, '', '/audits');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '审计日志' })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: '下载 SOC2 报表' }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/audits/reports/compliance?template=soc2-access',
        expect.any(Object)
      )
    );
    expect(await screen.findByText('hmac-sha256-signed')).toBeInTheDocument();
    expect(clickMock).toHaveBeenCalled();
    const clickedAnchor = clickMock.mock.contexts[0] as HTMLAnchorElement;
    expect(clickedAnchor.download).toBe(auditComplianceReport.download_filename);
    expect((URL.createObjectURL as unknown as ReturnType<typeof vi.fn>).mock.calls[0]?.[0].type).toBe(
      auditComplianceReport.content_type
    );
    expect(screen.queryByText('secret-token')).not.toBeInTheDocument();
  });

  it('shows Settings runtime and security summaries', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText('运行时状态')).toBeInTheDocument());
    expect(screen.getByText('JWT Bearer 访问令牌')).toBeInTheDocument();
    expect(screen.getByText('PostgreSQL / SQLAlchemy async')).toBeInTheDocument();
    expect(await screen.findByText('License / Edition 边界')).toBeInTheDocument();
    expect(await screen.findByText('configured: enterprise')).toBeInTheDocument();
    expect(screen.getByText('effective: community')).toBeInTheDocument();
    expect(screen.getByText('invalid')).toBeInTheDocument();
    expect(screen.getByText('audit_reports')).toBeInTheDocument();
    expect(screen.getByText('license_management')).toBeInTheDocument();
    expect(screen.queryByText('JANUSGATE_LICENSE_KEY')).not.toBeInTheDocument();
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/admin/license-summary', expect.any(Object))
    );
    expect(await screen.findByText('账号模板')).toBeInTheDocument();
    expect(screen.getByText('还没有账号模板')).toBeInTheDocument();
    expect(await screen.findByText('审批流')).toBeInTheDocument();
    expect(await screen.findByText('还没有审批流')).toBeInTheDocument();
    expect(await screen.findByText('通知渠道')).toBeInTheDocument();
    expect(await screen.findByText('还没有通知渠道')).toBeInTheDocument();
    expect(await screen.findByText('系统消息订阅')).toBeInTheDocument();
    expect(await screen.findByText('还没有系统消息订阅')).toBeInTheDocument();
    expect(await screen.findByText('站内信')).toBeInTheDocument();
    expect(await screen.findByText('还没有站内信')).toBeInTheDocument();
    expect(await screen.findByText('用户组')).toBeInTheDocument();
    expect(await screen.findByText('还没有用户组')).toBeInTheDocument();
    expect(await screen.findByText('网域')).toBeInTheDocument();
    expect(await screen.findByText('还没有网域')).toBeInTheDocument();
    expect(await screen.findByText('登录 ACL')).toBeInTheDocument();
    expect(await screen.findByText('资产登录 ACL')).toBeInTheDocument();
    expect(await screen.findByText('连接方式 ACL')).toBeInTheDocument();
    expect(screen.getByText('只限制从网页或客户端登录，用 API Key 访问不受影响。')).toBeInTheDocument();
    expect(await screen.findByText('用户偏好')).toBeInTheDocument();
    expect(await screen.findByText('资源标签')).toBeInTheDocument();
    expect(screen.getByText('还没有资源标签')).toBeInTheDocument();
    expect(await screen.findByText('系统配置')).toBeInTheDocument();
    expect(await screen.findByText('泄露密码库')).toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
  });

  it('hides overlay ACL lists without acl:read', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json({
          id: 2,
          username: 'bob',
          display_name: '普通用户',
          email: 'bob@example.com',
          is_superuser: false,
          totp_enabled: false,
          permissions: [],
          menu_permissions: ['dashboard', 'assets', 'sessions', 'settings']
        });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    expect(await screen.findByText('运行时状态')).toBeInTheDocument();
    expect(screen.queryByText('用户组')).not.toBeInTheDocument();
    expect(screen.queryByText('网域')).not.toBeInTheDocument();
    expect(screen.queryByText('登录 ACL')).not.toBeInTheDocument();
    expect(screen.queryByText('资源标签')).not.toBeInTheDocument();
    expect(screen.queryByText('系统配置')).not.toBeInTheDocument();
    expect(screen.queryByText('泄露密码库')).not.toBeInTheDocument();
    expect(screen.queryByText('资产登录 ACL')).not.toBeInTheDocument();
    expect(screen.queryByText('连接方式 ACL')).not.toBeInTheDocument();
    expect(screen.queryByText('通知渠道')).not.toBeInTheDocument();
    expect(screen.queryByText('系统消息订阅')).not.toBeInTheDocument();
    expect(await screen.findByText('站内信')).toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
  });

  it('shows overlay ACL lists with acl:read', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json({
          id: 3,
          username: 'acl-reader',
          display_name: 'ACL 只读',
          email: 'acl@example.com',
          is_superuser: false,
          totp_enabled: false,
          permissions: ['acl:read'],
          menu_permissions: ['dashboard', 'assets', 'sessions', 'settings']
        });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(screen.queryByText('账号模板')).not.toBeInTheDocument();
    expect(screen.queryByText('用户组')).not.toBeInTheDocument();
    expect(await screen.findByText('网域')).toBeInTheDocument();
    expect(await screen.findByText('还没有网域')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '创建网域' })).not.toBeInTheDocument();
    expect(await screen.findByText('登录 ACL')).toBeInTheDocument();
    expect(await screen.findByText('资产登录 ACL')).toBeInTheDocument();
    expect(await screen.findByText('连接方式 ACL')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '新增' })).not.toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
  });

  it('activates a persisted license config without echoing secrets', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: '保存 License 配置' }));
    await userEvent.type(screen.getByLabelText('License key'), 'signed.enterprise.license');
    await userEvent.type(screen.getByLabelText('Signing secret'), 'super-secret-signing-key');
    await userEvent.click(screen.getByRole('button', { name: '激活 License' }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/admin/license-config',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            configured_edition: 'enterprise',
            license_verifier: 'hmac',
            license_key: 'signed.enterprise.license',
            license_signing_secret: 'super-secret-signing-key',
            license_public_key: ''
          })
        })
      )
    );
    expect(await screen.findByText('active')).toBeInTheDocument();
    expect(screen.getByText('effective: enterprise')).toBeInTheDocument();
    expect(screen.queryByText('signed.enterprise.license')).not.toBeInTheDocument();
    expect(screen.queryByText('super-secret-signing-key')).not.toBeInTheDocument();
  });

  it('activates an external license verifier without submitting local signing material', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: '保存 License 配置' }));
    await userEvent.click(screen.getByLabelText('License verifier'));
    await userEvent.click(await screen.findByText('external-http'));
    await userEvent.type(screen.getByLabelText('License key'), 'opaque-commercial-license');
    await userEvent.click(screen.getByRole('button', { name: '激活 License' }));

    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/admin/license-config',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({
            configured_edition: 'enterprise',
            license_verifier: 'external-http',
            license_key: 'opaque-commercial-license',
            license_signing_secret: '',
            license_public_key: ''
          })
        })
      )
    );
    expect(screen.queryByText('opaque-commercial-license')).not.toBeInTheDocument();
  });

  it('shows Phase 4 tenancy organization, team, and project inventory', async () => {
    history.pushState(null, '', '/tenancy');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '多租户组织结构' })).toBeInTheDocument();
    expect(await screen.findByText('Tenant A Ops')).toBeInTheDocument();
    expect(await screen.findByText('Ops Team')).toBeInTheDocument();
    expect(await screen.findByText('Production Project')).toBeInTheDocument();
  });

  it('shows account custody and schedules credential rotation without exposing secrets', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/accounts');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '账号托管与凭据轮换' })).toBeInTheDocument();
    expect(await screen.findByText('deploy')).toBeInTheDocument();
    // 备份表也展示同一 secret_id；把断言限定在账号行，避免跨表重复匹配。
    const custodyRow = (await screen.findByText('deploy')).closest('tr') as HTMLElement;
    expect(within(custodyRow).getByText('sec_tenant_a_deploy')).toBeInTheDocument();
    expect(await screen.findByText('quarterly rotation')).toBeInTheDocument();
    expect(screen.queryByText('plaintext-password')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '调度轮换' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/accounts/1/rotations',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ reason: 'console requested rotation' })
        })
      )
    );
  });

  it('shows push action only for key-type SSH accounts and confirms before enqueue', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/accounts');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '账号托管与凭据轮换' })).toBeInTheDocument();
    const deployRow = (await screen.findByText('deploy')).closest('tr');
    expect(deployRow).not.toBeNull();
    expect(within(deployRow as HTMLElement).getByRole('button', { name: '推送' })).toBeInTheDocument();

    const passwordRow = screen.getByText('passwd-user').closest('tr');
    expect(passwordRow).not.toBeNull();
    expect(within(passwordRow as HTMLElement).queryByRole('button', { name: '推送' })).not.toBeInTheDocument();

    await userEvent.click(within(deployRow as HTMLElement).getByRole('button', { name: '推送' }));
    expect(await screen.findByText('将把该账号公钥写入目标主机的 authorized_keys。确定推送？')).toBeInTheDocument();
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByRole('button', { name: /取\s*消/ })).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: /推\s*送/ }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/accounts/1/push',
        expect.objectContaining({ method: 'POST' })
      )
    );
  });

  it('enqueues gateway verify and sealed backup without rendering plaintext', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/accounts');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '账号托管与凭据轮换' })).toBeInTheDocument();
    const deployRow = (await screen.findByText('deploy')).closest('tr');
    const k8sRow = (await screen.findByText('deploy-sa')).closest('tr');
    expect(deployRow).not.toBeNull();
    expect(k8sRow).not.toBeNull();
    expect(within(deployRow as HTMLElement).getByRole('button', { name: '网关校验 deploy' })).toBeInTheDocument();
    expect(within(k8sRow as HTMLElement).queryByRole('button', { name: '网关校验 deploy-sa' })).not.toBeInTheDocument();
    expect(await screen.findByText('bak-1')).toBeInTheDocument();
    expect(screen.queryByText('ciphertext')).not.toBeInTheDocument();
    expect(screen.queryByText('plaintext-password')).not.toBeInTheDocument();

    await userEvent.click(within(deployRow as HTMLElement).getByRole('button', { name: '网关校验 deploy' }));
    const gatewayDialog = await screen.findByRole('dialog');
    await userEvent.click(within(gatewayDialog).getByRole('button', { name: /校\s*验/ }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/accounts/1/verify-gateway',
        expect.objectContaining({ method: 'POST' })
      )
    );

    await userEvent.click(within(deployRow as HTMLElement).getByRole('button', { name: '备份 deploy' }));
    const backupDialog = await screen.findByRole('dialog');
    await userEvent.click(within(backupDialog).getByRole('button', { name: /备\s*份/ }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/accounts/1/backups',
        expect.objectContaining({ method: 'POST' })
      )
    );
  });

  it('edits k8s account TokenRequest toggle and TTL only on account form', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/accounts');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '账号托管与凭据轮换' })).toBeInTheDocument();
    expect(await screen.findByText('deploy-sa')).toBeInTheDocument();
    // list has no TokenRequest columns
    expect(screen.queryByText('开启短期令牌')).not.toBeInTheDocument();
    expect(screen.queryByText('令牌有效期（秒）')).not.toBeInTheDocument();

    const k8sRow = (await screen.findByText('deploy-sa')).closest('tr');
    expect(k8sRow).not.toBeNull();
    await userEvent.click(within(k8sRow as HTMLElement).getByRole('radio'));
    await userEvent.click(screen.getByRole('button', { name: '编辑账号' }));
    expect(await screen.findByText('开启短期令牌')).toBeInTheDocument();
    expect(screen.getByText('开启后，连接使用短期令牌，过期需重新建连。')).toBeInTheDocument();
    expect(screen.queryByText('令牌有效期（秒）')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('switch'));
    expect(await screen.findByText('令牌有效期（秒）')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /确\s*定/ }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/accounts/2',
        expect.objectContaining({
          method: 'PATCH',
          body: expect.stringContaining('"use_token_request":true')
        })
      )
    );
  });

  it('shows SSH CA authorities, trust bundle, and issued certificates without private key references', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/ssh-ca');
    render(<App />);

    expect(await screen.findByRole('heading', { name: 'SSH CA 与临时证书' })).toBeInTheDocument();
    expect(await screen.findByText('Tenant A SSH CA')).toBeInTheDocument();
    expect(await screen.findByText('serial-5')).toBeInTheDocument();
    expect(await screen.findByText('1 trusted assets')).toBeInTheDocument();
    expect(screen.queryByText('private_key_secret_id')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '撤销证书 serial-5' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/ssh-certificates/5/revoke',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ reason: 'console revoked' })
        })
      )
    );
  });
});


describe('#t69 host key overlay and connect list', () => {
  it('shows k8s assets on the connect list and opens 建连弹层 after listing pods', async () => {
    const k8sPlatform = { id: 2, name: 'Kubernetes', category: 'cloud', protocols: '["k8s"]', is_active: true };
    const mixedPlatform = { id: 3, name: 'Mixed', category: 'host', protocols: '["ssh","k8s"]', is_active: true };
    const k8sAsset = {
      id: 2,
      name: 'prod-cluster',
      address: 'https://k8s.internal:6443',
      platform_id: 2,
      port: 443,
      username: 'deploy',
      is_active: true,
      description: '',
      created_at: '2026-07-01T00:00:00Z',
      namespace: 'prod',
      has_server_ca: true
    };
    const mixedAsset = { id: 3, name: 'bastion', address: 'https://10.0.0.11', platform_id: 3, port: 22, username: 'ops', is_active: true, description: '', created_at: '2026-07-01T00:00:00Z', namespace: 'prod', has_server_ca: true };
    const k8sGrant = { ...grant, id: 'grant-k8s', asset_id: '2', account_id: 'deploy', protocol: 'k8s' };
    const fetchMock = installFetch();
    const sessionBodies: Record<string, unknown>[] = [];
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/assets/') && method === 'GET') {
        return Response.json([asset, k8sAsset, mixedAsset]);
      }
      if (url.endsWith('/api/v1/assets/platforms')) {
        return Response.json([platform, k8sPlatform, mixedPlatform]);
      }
      if (url.includes('/k8s/pods') && method === 'GET') {
        return Response.json({
          namespace: 'prod',
          items: [{ name: 'web-0', containers: ['app', 'sidecar'] }],
          total: 1
        });
      }
      if (url.endsWith('/api/v1/workflows/grants/active') && method === 'GET') {
        return Response.json({ items: [k8sGrant], total: 1 });
      }
      if (url.endsWith('/api/v1/sessions/connection-token') && method === 'POST') {
        return Response.json({
          connection_token: 'tok-k8s',
          expires_at: '2026-07-01T00:10:00Z',
          jit_grant_id: k8sGrant.id,
          workflow_request_id: request.id,
          asset_id: k8sGrant.asset_id,
          account_id: k8sGrant.account_id,
          protocol: k8sGrant.protocol,
          action: k8sGrant.action
        }, { status: 201 });
      }
      if (url.endsWith('/api/v1/sessions/') && method === 'POST') {
        sessionBodies.push(JSON.parse(String(init?.body || '{}')) as Record<string, unknown>);
        return Response.json({ ...session, id: 'session-k8s', asset_id: '2', account_id: 'deploy', protocol: 'k8s' }, { status: 201 });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);
    await userEvent.click(await screen.findByText('连接'));
    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    expect(screen.getByText('bastion')).toBeInTheDocument();
    expect(screen.getByText('prod-cluster')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: '连接 ssh' })).toHaveAttribute('href', '/workflow');
    expect(screen.getByRole('button', { name: '连接 k8s' })).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    const clusterRow = screen.getByText('prod-cluster').closest('tr');
    expect(clusterRow).not.toBeNull();
    await userEvent.click(within(clusterRow as HTMLElement).getByRole('button', { name: '连接' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByLabelText('Namespace')).toHaveValue('prod');
    expect(within(dialog).getByLabelText('Namespace')).toHaveAttribute('readOnly');
    expect(within(dialog).getByLabelText('方式')).toBeInTheDocument();
    expect(within(dialog).getByRole('radio', { name: '交互终端' })).toBeChecked();
    expect(within(dialog).getByText('选择 Pod')).toBeInTheDocument();
    expect(within(dialog).getByText('默认容器')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '连接' })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: '取消' })).toBeInTheDocument();

    fireEvent.mouseDown(within(dialog).getByRole('combobox', { name: 'Pod' }));
    const podOption = await screen.findByText('web-0', { selector: '.ant-select-item-option-content' });
    fireEvent.click(podOption);
    const connectBtn = within(dialog).getByRole('button', { name: '连接' });
    await waitFor(() => expect(connectBtn).not.toBeDisabled());
    await userEvent.click(connectBtn);
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(await screen.findByRole('heading', { name: 'Workflow/JIT 申请审批' })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: '创建会话' }));
    await waitFor(() => expect(sessionBodies).toHaveLength(1));
    expect(sessionBodies[0]).toMatchObject({ protocol: 'k8s', pod: 'web-0', k8s_stream_mode: 'pty' });
    expect(sessionBodies[0]).not.toHaveProperty('namespace');
    expect(fetchMock.mock.calls.some((call) => String(call[0]).includes('/api/v1/assets/') && (call[1]?.method ?? 'GET') === 'PATCH')).toBe(false);
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByText('越权')).not.toBeInTheDocument();
  });

  it('shows 没有可执行的 Pod when the namespace has no running pods', async () => {
    const k8sPlatform = { id: 2, name: 'Kubernetes', category: 'cloud', protocols: '["k8s"]', is_active: true };
    const k8sAsset = {
      id: 2,
      name: 'prod-cluster',
      address: 'https://k8s.internal:6443',
      platform_id: 2,
      port: 443,
      username: 'deploy',
      is_active: true,
      description: '',
      created_at: '2026-07-01T00:00:00Z',
      namespace: 'prod',
      has_server_ca: true
    };
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/assets/') && method === 'GET') {
        return Response.json([k8sAsset]);
      }
      if (url.endsWith('/api/v1/assets/platforms')) {
        return Response.json([k8sPlatform]);
      }
      if (url.includes('/api/v1/assets/2/k8s/pods') && method === 'GET') {
        return Response.json({ namespace: 'prod', items: [], total: 0 });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);
    await userEvent.click(await screen.findByText('连接'));
    await userEvent.click(await screen.findByRole('button', { name: /^连接$/ }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('combobox', { name: 'Pod' }));
    expect(await screen.findByText('没有可执行的 Pod')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: '连接' })).toBeDisabled();
  });

  it('does not open the modal when HTTPS or CA is missing', async () => {
    const k8sPlatform = { id: 2, name: 'Kubernetes', category: 'cloud', protocols: '["k8s"]', is_active: true };
    const k8sAsset = {
      id: 2,
      name: 'prod-cluster',
      address: 'http://k8s.internal:6443',
      platform_id: 2,
      port: 443,
      username: 'deploy',
      is_active: true,
      description: '',
      created_at: '2026-07-01T00:00:00Z',
      namespace: 'prod',
      has_server_ca: false
    };
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/assets/') && method === 'GET') {
        return Response.json([k8sAsset]);
      }
      if (url.endsWith('/api/v1/assets/platforms')) {
        return Response.json([k8sPlatform]);
      }
      if (url.includes('/k8s/pods')) {
        throw new Error('should not list pods');
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);
    await userEvent.click(await screen.findByText('连接'));
    await userEvent.click(await screen.findByRole('button', { name: '连接' }));
    expect((await screen.findAllByText('无法连接（需要 HTTPS 和 CA）')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByText('越权')).not.toBeInTheDocument();
  });

  it('does not open the modal when namespace is missing', async () => {
    const k8sPlatform = { id: 2, name: 'Kubernetes', category: 'cloud', protocols: '["k8s"]', is_active: true };
    const k8sAsset = {
      id: 2,
      name: 'prod-cluster',
      address: 'https://k8s.internal:6443',
      platform_id: 2,
      port: 443,
      username: 'deploy',
      is_active: true,
      description: '',
      created_at: '2026-07-01T00:00:00Z',
      namespace: '',
      has_server_ca: true
    };
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/assets/') && method === 'GET') {
        return Response.json([k8sAsset]);
      }
      if (url.endsWith('/api/v1/assets/platforms')) {
        return Response.json([k8sPlatform]);
      }
      if (url.includes('/k8s/pods')) {
        throw new Error('should not list pods');
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);
    await userEvent.click(await screen.findByText('连接'));
    await userEvent.click(await screen.findByRole('button', { name: '连接' }));
    expect((await screen.findAllByText('无法连接')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByText('越权')).not.toBeInTheDocument();
  });

  it('does not open the modal when listing pods is overreach', async () => {
    const k8sPlatform = { id: 2, name: 'Kubernetes', category: 'cloud', protocols: '["k8s"]', is_active: true };
    const k8sAsset = {
      id: 2,
      name: 'prod-cluster',
      address: 'https://k8s.internal:6443',
      platform_id: 2,
      port: 443,
      username: 'deploy',
      is_active: true,
      description: '',
      created_at: '2026-07-01T00:00:00Z',
      namespace: 'prod',
      has_server_ca: true
    };
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/assets/') && method === 'GET') {
        return Response.json([k8sAsset]);
      }
      if (url.endsWith('/api/v1/assets/platforms')) {
        return Response.json([k8sPlatform]);
      }
      if (url.includes('/api/v1/assets/2/k8s/pods') && method === 'GET') {
        return Response.json({ code: 'K8S_NAMESPACE_FORBIDDEN', message: '无法连接', detail: '无法连接' }, { status: 403 });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);
    await userEvent.click(await screen.findByText('连接'));
    await userEvent.click(await screen.findByRole('button', { name: '连接' }));
    expect((await screen.findAllByText('无法连接')).length).toBeGreaterThan(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByText('越权')).not.toBeInTheDocument();
  });

  it('shows 确认这台主机 for unknown host keys and not the change warning', async () => {
    const unknownRequest = {
      ...request,
      id: 'req-unknown',
      metadata: { host_key: { state: 'unknown', title: '确认这台主机', fingerprint: 'SHA256:unknown' } }
    };
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/workflows/requests') && (init?.method ?? 'GET') === 'GET') {
        return Response.json({ items: [unknownRequest], total: 1 });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/workflow');
    render(<App />);
    expect(await screen.findByText('确认这台主机')).toBeInTheDocument();
    expect(screen.queryByText('这台主机的密钥变了')).not.toBeInTheDocument();
  });

  it('shows 这台主机的密钥变了 as a heavier warning than unknown confirm', async () => {
    const changedRequest = {
      ...request,
      id: 'req-changed',
      metadata: { host_key: { state: 'changed', title: '这台主机的密钥变了', fingerprint: 'SHA256:new' } }
    };
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/workflows/requests') && (init?.method ?? 'GET') === 'GET') {
        return Response.json({ items: [changedRequest], total: 1 });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/workflow');
    render(<App />);
    const warning = await screen.findByText('这台主机的密钥变了');
    expect(warning).toBeInTheDocument();
    expect(screen.queryByText('确认这台主机')).not.toBeInTheDocument();
    expect(warning.closest('.jg-hostkey-changed')).not.toBeNull();
  });



  it('shows TicketFlow type column and command review label', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/v1/workflows/ticket-flows') && (init?.method ?? 'GET') === 'GET') {
        return Response.json({
          items: [
            {
              id: 'tf-1',
              name: '命令复核流',
              flow_type: 'command_review',
              enabled: true,
              level_count: 1,
              levels: [{ level: 1, approver_user_ids: ['u1'] }]
            }
          ],
          total: 1
        });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/settings');
    render(<App />);
    expect(await screen.findByText('审批流')).toBeInTheDocument();
    expect(await screen.findByText('命令复核')).toBeInTheDocument();
    expect(screen.getByText('命令复核流')).toBeInTheDocument();
    expect(screen.getByText('类型')).toBeInTheDocument();
  });

  it('shows Workflow command column with truncated command and locked copy strings on reject confirm path', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/workflows/requests') && (init?.method ?? 'GET') === 'GET') {
        return Response.json({
          items: [
            {
              ...request,
              id: 'wr-cmd',
              action: 'command.review',
              requester_username: 'alice',
              metadata: {
                ticket_type: 'command_review',
                command: 'rm -rf /very/long/path/that/should/be/truncated/for/the/workflow/table/column/display'
              },
              status: 'pending',
              ticket_flow_id: '',
              current_level: 0,
              total_levels: 0,
              steps: []
            }
          ],
          total: 1
        });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/workflow');
    render(<App />);
    expect(await screen.findByRole('heading', { name: 'Workflow/JIT 申请审批' })).toBeInTheDocument();
    expect(await screen.findByText('命令')).toBeInTheDocument();
    expect(screen.getByText('申请人')).toBeInTheDocument();
    expect(await screen.findByText(/rm -rf \/very\/long\/path/)).toBeInTheDocument();
  });

  it('surfaces 无法连接 and never 没有权限 when host key is unapproved', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/sessions/connection-token') && method === 'POST') {
        return Response.json({
          connection_token: 'tok-1',
          expires_at: '2026-07-01T00:10:00Z',
          jit_grant_id: grant.id,
          workflow_request_id: request.id,
          asset_id: grant.asset_id,
          account_id: grant.account_id,
          protocol: grant.protocol,
          action: grant.action
        }, { status: 201 });
      }
      if (url.endsWith('/api/v1/sessions/') && method === 'POST') {
        return Response.json({ code: 'HOST_KEY_UNAPPROVED', message: '无法连接', detail: '无法连接', request_id: '' }, { status: 403 });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/workflow');
    render(<App />);
    await userEvent.click(await screen.findByRole('button', { name: '创建会话' }));
    // E-3b：错误同时进 toast 与全局 aria-live 播报区，存在性用 findAllByText（与本文件既有用法一致）。
    expect((await screen.findAllByText('无法连接')).length).toBeGreaterThan(0);
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
  });

  it('shows multi-level progress copy when ticket flow is bound', async () => {
    const flowRequest = {
      ...request,
      id: 'req-flow',
      ticket_flow_id: 'tf-1',
      current_level: 1,
      total_levels: 2,
      steps: [
        { id: 'ts-1', level: 1, status: 'pending', approver_user_ids: ['2'] },
        { id: 'ts-2', level: 2, status: 'not_started', approver_user_ids: ['3'] }
      ]
    };
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/workflows/requests') && (init?.method ?? 'GET') === 'GET') {
        return Response.json({ items: [flowRequest], total: 1 });
      }
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/workflow');
    render(<App />);
    expect(await screen.findByText('当前：第 1 级 / 共 2 级')).toBeInTheDocument();
    expect(screen.getByText('第1级·进行中')).toBeInTheDocument();
    expect(screen.getByText('第2级·未开始')).toBeInTheDocument();
    expect(screen.getByText(/通\s*过/)).toBeInTheDocument();
    expect(screen.getByText(/拒\s*绝/)).toBeInTheDocument();
  });
});

describe('#t76-A zero-permission user empty state', () => {
  it('shows the connect empty state with the contact-admin hint', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json({ ...user, id: 7, username: 'alice', display_name: 'alice', is_superuser: false });
      }
      if (url.endsWith('/api/v1/assets/') && method === 'GET') return Response.json([]);
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);
    expect(await screen.findByText('没有可连接的资产')).toBeInTheDocument();
    expect(screen.getByText('请联系管理员授权')).toBeInTheDocument();
  });
});
