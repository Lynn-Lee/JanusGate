import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout, warmPageModules } from '../test/warmPages';

const user = { id: 1, username: 'admin', display_name: '管理员', email: 'admin@example.com', is_superuser: true, totp_enabled: false, menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings'] };
const asset = { id: 1, name: '生产 SSH 主机', address: '10.0.0.10', platform_id: 1, port: 22, username: 'root', is_active: true, description: '核心主机', created_at: '2026-07-01T00:00:00Z' };
const platform = { id: 1, name: 'Linux', category: 'host', protocols: '["ssh"]', is_active: true };
const request = { id: 'req-1', tenant_id: 'default', requester_id: '1', requester_username: 'admin', asset_id: '1', account_id: 'root', protocol: 'ssh', action: 'session.connect', reason: '排障', requested_ttl_seconds: 1800, status: 'pending', created_at: '2026-07-01T00:00:00Z', submitted_at: null, decided_at: null, expires_at: null, revoked_at: null, decision_reason: '', approver_id: '', approver_username: '', grant_id: '', metadata: {} };
const grant = { id: 'grant-1', tenant_id: 'default', workflow_request_id: 'req-1', subject_id: '1', asset_id: '1', account_id: 'root', protocol: 'ssh', action: 'session.connect', status: 'active', issued_at: '2026-07-01T00:01:00Z', expires_at: '2099-07-01T00:31:00Z', revoked_at: null, max_session_ttl_seconds: 1800, constraints: {} };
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
    if (url.startsWith('/api/v1/users/?'))return Response.json({items:[{id:2,username:'bob'}],total:1});
    if (url==='/api/v1/sessions/session-1')return Response.json({...session,recording_ids:[1],subject_id:'1'});
    if (url==='/api/v1/sessions/session-1/recordings')return Response.json([{id:1,started_at:session.created_at}]);
    if (url.includes('/connectable-accounts') || url.includes('/api/v1/admin/assets/')) return Response.json({ items: [], total: 0 });
    if (url.startsWith('/api/v1/job-center/') && method === 'GET') return Response.json({ items: [], total: 0 });
    if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') return Response.json([asset]);
    if (url.endsWith('/api/v1/assets/platforms')) return Response.json([platform]);
    if (url.endsWith('/api/v1/asset-nodes/') && method === 'GET') {
      return Response.json({
        items: [{ id: 'node-root', tenant_id: 'default', parent_id: null, name: '根', is_root: true, ancestor_ids: [] }]
      });
    }
    if (url.endsWith('/api/v1/asset-nodes/ungrouped-assets')) return Response.json({ items: [] });
    if (url.endsWith('/api/v1/workflows/requests') && method === 'GET') return Response.json({ items: [location.pathname==='/console/approvals'?{...request,requester_id:'2'}:request], total: 1 });
    if (url.endsWith('/api/v1/workflows/grants/active')) return Response.json({ items: [grant], total: 1 });
    if (url.endsWith('/api/v1/sessions/') && method === 'GET') return Response.json({ items: [session], total: 1 });
    if (url.includes('/api/v1/session-recordings/graphical-replayable')) return Response.json({ items: {} });
    if (url.endsWith('/api/v1/session-recordings/1/commands') && method === 'GET') return Response.json({ items: [sessionCommand], total: 1 });
    if (url.endsWith('/api/v1/audits/online-sessions') || url.includes('/api/v1/audits/login-sessions')) return Response.json({ items: [], total: 0 });
    if (url.includes('/api/v1/audits/events')) return Response.json({ items: [audit], total: 1, limit: 50, offset: 0 });
    if (url.endsWith('/api/v1/audits/reports/summary')) return Response.json(auditReportSummary);
    if (url.endsWith('/api/v1/audits/reports/compliance?template=soc2-access')) return Response.json(auditComplianceReport);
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
      return Response.json({ ...rotation, id: 8, reason: '例行轮换' }, { status: 201 });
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
      return Response.json({ ...sshCertificate, status: 'revoked', revoke_reason: '证书泄露' });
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

fullPageAsyncTimeout();

beforeAll(async () => {
  await warmPageModules();
}, 30_000);

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch());
});

describe('Wave 1 English business pages', () => {
  it.each([
    { path: '/workspace/sessions', labels: ['Open Terminal', 'Join Shared Session'],
      headers: ['Session', 'Started At', 'Closed At','Protocol'] },
    { path: '/console/assets', labels: ['Create Node', 'Asset Tree',
      'The root node only organizes the tree. Add assets and grant access on child nodes.'], headers: [] },
    { path: '/workspace/requests', labels: ['New Access Request', 'Active Grants', 'Temporary Access'],
      headers: ['Request ID', 'Approval Progress', 'Host Key'] },
    { path: '/console/jobs', labels: ['Create Playbook', 'Job Variables', 'No executions'],
      headers: ['Filename', 'Job ID', 'Error Code'] },
    { path: '/console/accounts', labels: ['Create Account', 'deploy', 'passwd-user'],
      headers: ['Rotation Policy'] },
    { path: '/console/ssh-ca', labels: ['Trust Bundle'], headers: ['Trusted Assets', 'Principal', 'Valid Until', 'Issued By'] }
  ])('translates $path with populated and empty sections', async ({ path, labels, headers }) => {
    localStorage.setItem('jg.locale', 'en-US');
    history.pushState(null, '', path);
    render(<App />);
    for (const label of labels) expect(await screen.findByText(label)).toBeVisible();
    for (const name of headers) expect(await screen.findByRole('columnheader', { name })).toBeVisible();
  });
});

describe('MVP pages', () => {
  it('shows Assets JIT CTA linked to Workflow', async () => {
    history.pushState(null, '', '/assets');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '我的资产' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: '控制台' }));
    await userEvent.click(await screen.findByRole('link', { name: '资产管理' }));
    expect(await screen.findByText('根节点只用于组织树，不能挂资产或授权。')).toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole('radio', { name: '工作台' }));
    await userEvent.click(await screen.findByRole('link', { name: '我的资产' }));
    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '申请临时访问' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '连接' })).toBeEnabled();
    await userEvent.click(screen.getByRole('button', { name: '申请临时访问' }));
    expect(location.pathname).toBe('/workspace/requests');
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

    expect(await screen.findByRole('heading', { name: '我的资产' })).toBeInTheDocument();
    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    expect(screen.queryByText('根节点只用于组织树，不能挂资产或授权。')).not.toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: '管理' })).not.toBeInTheDocument();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: '连接' })).toBeNull();
    expect(screen.getByText('未授予申请权限')).toBeVisible();
  });

  it('shows Workflow request and active grant panels and creates a server-backed session', async () => {
    history.pushState(null, '', '/workflow');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '我的申请' })).toBeInTheDocument();
    expect(await screen.findByText('生效中的授权')).toBeInTheDocument();
    expect(await screen.findByText('req-1')).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('tab',{name:'生效中的授权'}));
    await userEvent.click(await screen.findByRole('button',{name:'连接'}));
    const start=await screen.findByRole('button',{name:'创建连接会话'});
    await waitFor(()=>expect(start).toBeEnabled());
    await userEvent.click(start);
    expect(await screen.findByRole('button',{name:'打开 Web 终端'})).toBeEnabled();
    await userEvent.click(screen.getByRole('button',{name:'前往我的会话'}));
    expect(await screen.findByRole('heading', { name: '我的会话' })).toBeInTheDocument();
    expect(await screen.findByLabelText('复制 ID session-1')).toBeInTheDocument();
  });

  it('loads Sessions from the backend when local cache is empty', async () => {
    history.pushState(null, '', '/sessions');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '我的会话' })).toBeInTheDocument();
    expect(await screen.findByLabelText('复制 ID session-1')).toBeInTheDocument();
    expect(screen.queryByText('当前尚无会话')).not.toBeInTheDocument();
  });

  it('loads a session recording command timeline for playback review', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/sessions');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '我的会话' })).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button',{name:'查看详情'}));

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

  it('shows 重放 on session rows with replayable graphical recordings and opens the standalone player', async () => {
    const fallback = installFetch();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if(url==='/api/v1/sessions/')return Response.json({items:[{...session,protocol:'rdp',status:'closed'}],total:1});
      if(url==='/api/v1/session-recordings/7')return Response.json({...session,protocol:'rdp',asset_id:'asset-win',started_at:session.created_at});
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

    expect(await screen.findByRole('heading', { name: '我的会话' })).toBeInTheDocument();
    await waitFor(() => {
      expect(fetchMock.mock.calls.some((call) => String(call[0]).includes('graphical-replayable'))).toBe(true);
    });
    const open=vi.spyOn(window,'open').mockReturnValue(null);
    await userEvent.click(await screen.findByRole('button',{name:'重放'}));
    expect(open).toHaveBeenCalledWith('/replay/7','_blank','noopener');
    history.pushState(null,'','/replay/7');
    fireEvent.popState(window);
    expect(await screen.findByLabelText('图形会话重放窗口')).toBeVisible();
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

    expect(await screen.findByLabelText('复制 ID session-1')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'更多操作'}));
    await userEvent.click(await screen.findByRole('menuitem',{name:'创建共享'}));
    const dialog = await screen.findByRole('dialog');
    fireEvent.mouseDown(within(dialog).getByRole('combobox'));
    fireEvent.click(await screen.findByText('bob',{selector:'.ant-select-item-option-content'}));
    await userEvent.click(within(dialog).getByRole('button', { name: '创建共享' }));
    expect(await screen.findByText('opaque-share-token')).toBeInTheDocument();
    expect(screen.queryByText('ssh://10.0.0.10')).not.toBeInTheDocument();

    await userEvent.click(within(dialog).getByRole('button',{name:'取消'}));
    await userEvent.click(screen.getByRole('button',{name:'加入他人共享'}));
    vi.stubGlobal('WebSocket',class {close(){}});
    await userEvent.type(screen.getByPlaceholderText('分享 ID'), 'share-1');
    await userEvent.type(screen.getByPlaceholderText('分享 Token'), 'opaque-share-token');
    await userEvent.click(screen.getByRole('button', { name: '加入观察' }));
    expect(await screen.findByRole('button', { name: '离开观察' })).toBeInTheDocument();
    expect(location.search).toContain('joinId=join-1');
    expect(location.href).not.toContain('opaque-share-token');
  });

  it('redacts sensitive audit metadata in detail drawer', async () => {
    history.pushState(null, '', '/audits');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '审计日志' })).toBeInTheDocument();
    await userEvent.click(await screen.findByText('查看详情'));
    const drawer = await screen.findByRole('dialog');
    expect(within(drawer).getByText(/visible/)).toBeInTheDocument();
    expect(within(drawer).getByText(/\*\*\*\*\*\*/)).toBeInTheDocument();
    expect(screen.queryByText('secret-token')).not.toBeInTheDocument();
  });

  it('shows audit report summary without exposing raw audit details', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/console/audits/reports');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '合规与统计报表' })).toBeInTheDocument();
    expect(await screen.findByText('报表总事件')).toBeInTheDocument();
    expect(await screen.findByText('报表中心')).toBeInTheDocument();
    expect(await screen.findByText('审计汇总')).toBeInTheDocument();
    expect(screen.getByText('12')).toBeInTheDocument();
    expect(screen.getByText('高危事件')).toBeInTheDocument();
    expect(screen.getByText('SIEM')).toBeInTheDocument();
    expect(screen.getAllByText('3').length).toBeGreaterThanOrEqual(1);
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
    history.pushState(null, '', '/console/audits/reports');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '合规与统计报表' })).toBeInTheDocument();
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

  // 整页 App + Settings 渲染在 CI 慢机器上可能超过默认 5s；放宽外层超时，
  // findBy/waitFor 仍自带 1s 超时，真实挂起不会被掩盖。
  it('shows Settings runtime and security summaries', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/settings');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '系统设置' })).toBeInTheDocument();
    await waitFor(() => expect(screen.getByText('运行时状态')).toBeInTheDocument());
    expect(screen.getByText('JWT Bearer 访问令牌')).toBeInTheDocument();
    expect(screen.getByText('PostgreSQL / SQLAlchemy async')).toBeInTheDocument();
    expect(await screen.findByText('安全配置摘要')).toBeInTheDocument();
    // E-6b：商业授权下线后 Settings 不再渲染 License / Edition 卡片。
    expect(screen.queryByText('License / Edition 边界')).not.toBeInTheDocument();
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
  }, 20_000);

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
  }, 20_000);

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
  }, 20_000);

  it('shows Phase 4 tenancy organization, team, and project inventory', async () => {
    history.pushState(null, '', '/tenancy');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '组织与多租户' })).toBeInTheDocument();
    expect(await screen.findByText('Tenant A Ops')).toBeInTheDocument();
    expect(await screen.findByText('Ops Team')).toBeInTheDocument();
    expect(await screen.findByText('Production Project')).toBeInTheDocument();
  });

  it('shows account custody and schedules credential rotation without exposing secrets', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/accounts');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '账号与凭据' })).toBeInTheDocument();
    expect(await screen.findByText('deploy')).toBeInTheDocument();
    expect(screen.queryByText('sec_tenant_a_deploy')).toBeNull();
    await userEvent.click(screen.getByText('deploy'));
    expect(await screen.findByText(/vault:\/\/•/)).toBeVisible();
    await userEvent.click(screen.getByRole('button',{name:'显示引用'}));
    expect(screen.getByText('sec_tenant_a_deploy')).toBeVisible();
    await userEvent.click(screen.getByRole('tab',{name:'凭据轮换记录'}));
    expect(await screen.findByText('quarterly rotation')).toBeInTheDocument();
    expect(screen.queryByText('plaintext-password')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '调度轮换' }));
    await userEvent.type(await screen.findByLabelText('操作理由'), '例行轮换');
    await userEvent.click(screen.getByRole('button', { name: '确认' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/accounts/1/rotations',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ reason: '例行轮换' })
        })
      )
    );
  });

  it('shows push action only for key-type SSH accounts and confirms before enqueue', async () => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/accounts');
    render(<App />);

    expect(await screen.findByRole('heading', { name: '账号与凭据' })).toBeInTheDocument();
    const deployRow = (await screen.findByText('deploy')).closest('tr');
    expect(deployRow).not.toBeNull();
    const passwordRow = screen.getByText('passwd-user').closest('tr')!;
    await userEvent.click(within(passwordRow).getByRole('button',{name:'更多操作'}));
    expect(await screen.findByRole('menuitem',{name:'校验'})).toBeVisible();
    expect(screen.queryByRole('menuitem',{name:'推送'})).toBeNull();
    fireEvent.mouseDown(document.body);
    await userEvent.click(within(deployRow as HTMLElement).getByRole('button',{name:'更多操作'}));
    await userEvent.click(await screen.findByRole('menuitem',{name:'推送'}));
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

    expect(await screen.findByRole('heading', { name: '账号与凭据' })).toBeInTheDocument();
    const deployRow = (await screen.findByText('deploy')).closest('tr');
    const k8sRow = (await screen.findByText('deploy-sa')).closest('tr');
    expect(deployRow).not.toBeNull();
    expect(k8sRow).not.toBeNull();
    expect(within(deployRow as HTMLElement).getByRole('button', { name: '更多操作' })).toBeInTheDocument();
    expect(within(k8sRow as HTMLElement).queryByText('网关校验')).toBeNull();
    expect(screen.queryByText('ciphertext')).not.toBeInTheDocument();
    expect(screen.queryByText('plaintext-password')).not.toBeInTheDocument();

    await userEvent.click(within(deployRow as HTMLElement).getByRole('button', { name: '更多操作' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: '网关校验' }));
    const gatewayDialog = await screen.findByRole('dialog');
    await userEvent.click(within(gatewayDialog).getByRole('button', { name: /校\s*验/ }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/accounts/1/verify-gateway',
        expect.objectContaining({ method: 'POST' })
      )
    );

    await userEvent.click(within(deployRow as HTMLElement).getByRole('button', { name: '更多操作' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: '备份' }));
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

    expect(await screen.findByRole('heading', { name: '账号与凭据' })).toBeInTheDocument();
    expect(await screen.findByText('deploy-sa')).toBeInTheDocument();
    // list has no TokenRequest columns
    expect(screen.queryByText('开启短期令牌')).not.toBeInTheDocument();
    expect(screen.queryByText('令牌有效期（秒）')).not.toBeInTheDocument();

    const k8sRow = (await screen.findByText('deploy-sa')).closest('tr');
    expect(k8sRow).not.toBeNull();
    await userEvent.click(within(k8sRow as HTMLElement).getByRole('button',{name:'编辑'}));
    expect(await screen.findByText('开启短期令牌')).toBeInTheDocument();
    expect(screen.getByText('开启后，连接使用短期令牌，过期需重新建连。')).toBeInTheDocument();
    expect(screen.queryByText('令牌有效期（秒）')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('switch'));
    expect(await screen.findByText('令牌有效期（秒）')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'保存'}));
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

    expect(await screen.findByRole('heading', { name: 'SSH 证书管理' })).toBeInTheDocument();
    expect(await screen.findByText('Tenant A SSH CA')).toBeInTheDocument();
    expect(await screen.findByText('serial-5')).toBeInTheDocument();
    expect(await screen.findByText('1 台受信资产')).toBeInTheDocument();
    expect(screen.queryByText('private_key_secret_id')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '撤销证书 serial-5' }));
    await userEvent.type(await screen.findByLabelText('操作理由'), '证书泄露');
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: '撤销' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/ssh-certificates/5/revoke',
        expect.objectContaining({
          method: 'POST',
          body: JSON.stringify({ reason: '证书泄露' })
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
    const k8sGrant = { ...grant, id: 'grant-k8s', expires_at: '2099-01-01T00:00:00Z', asset_id: '2', account_id: 'deploy', protocol: 'k8s' };
    const fetchMock = installFetch();
    const sessionBodies: Record<string, unknown>[] = [];
    vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') {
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
    expect(await screen.findByText('生产 SSH 主机')).toBeInTheDocument();
    expect(screen.getByText('bastion')).toBeInTheDocument();
    expect(screen.getByText('prod-cluster')).toBeInTheDocument();
    const mixed = within(screen.getByText('bastion').closest('tr')!);
    expect(mixed.getByText('SSH')).toBeVisible();
    expect(mixed.getByText('K8S')).toBeVisible();
    expect(mixed.getByRole('button', { name: '连接' })).toBeEnabled();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();

    const clusterRow = screen.getByText('prod-cluster').closest('tr');
    expect(clusterRow).not.toBeNull();
    await userEvent.click(within(clusterRow as HTMLElement).getByRole('button', { name: '连接' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByLabelText('命名空间')).toHaveValue('prod');
    expect(within(dialog).getByLabelText('命名空间')).toHaveAttribute('readOnly');
    expect(within(dialog).getByLabelText('方式')).toBeInTheDocument();
    expect(within(dialog).getByRole('radio', { name: '交互终端' })).toBeChecked();
    expect(within(dialog).getByText('选择 Pod')).toBeInTheDocument();
    expect(within(dialog).getByText('默认容器')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: /创建连接会话|提交临时访问申请/ })).toBeDisabled();
    expect(within(dialog).getByRole('button', { name: '取消' })).toBeInTheDocument();

    fireEvent.mouseDown(within(dialog).getByRole('combobox', { name: 'Pod' }));
    const podOption = await screen.findByText('web-0', { selector: '.ant-select-item-option-content' });
    fireEvent.click(podOption);
    const connectBtn = within(dialog).getByRole('button', { name: /创建连接会话|提交临时访问申请/ });
    await waitFor(() => expect(connectBtn).not.toBeDisabled());
    await userEvent.click(connectBtn);
    expect(await within(dialog).findByText('会话已就绪')).toBeVisible();
    expect(within(dialog).getByRole('button', { name: '打开 Web 终端' })).toBeEnabled();
    await userEvent.click(within(dialog).getByRole('button', { name: '前往我的会话' }));
    expect(await screen.findByRole('heading', { name: '我的会话' })).toBeVisible();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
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
      if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') {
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
    await userEvent.click(await screen.findByRole('button', { name: /^连接$/ }));
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('combobox', { name: 'Pod' }));
    expect(await screen.findByText('没有可执行的 Pod')).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: /创建连接会话|提交临时访问申请/ })).toBeDisabled();
  });

  it('blocks connections inside the drawer when HTTPS or CA is missing', async () => {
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
      if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') {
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
    await userEvent.click(await screen.findByRole('button', { name: '连接' }));
    const drawer = within(await screen.findByRole('dialog'));
    expect(await drawer.findByText('无法连接（需要 HTTPS 和 CA）')).toBeVisible();
    expect(drawer.getByRole('button', { name: /创建连接会话|提交临时访问申请/ })).toBeDisabled();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByText('越权')).not.toBeInTheDocument();
  });

  it('shows the missing namespace error inside the drawer', async () => {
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
      if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') {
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
    await userEvent.click(await screen.findByRole('button', { name: '连接' }));
    const drawer = within(await screen.findByRole('dialog'));
    expect(await drawer.findByText('无法连接')).toBeVisible();
    expect(drawer.queryByRole('combobox', { name: 'Pod' })).toBeNull();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByText('越权')).not.toBeInTheDocument();
  });

  it('keeps pod errors and retry in the drawer', async () => {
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
      if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') {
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
    await userEvent.click(await screen.findByRole('button', { name: '连接' }));
    const drawer = within(await screen.findByRole('dialog'));
    expect(await drawer.findByText('无法连接')).toBeVisible();
    expect(drawer.getByRole('button', { name: /重\s*试/ })).toBeEnabled();
    expect(drawer.getByRole('button', { name: /创建连接会话|提交临时访问申请/ })).toBeDisabled();
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
    expect(screen.queryByText('越权')).not.toBeInTheDocument();
  });

  it('shows 首次连接：请确认主机指纹 for unknown host keys and not the change warning', async () => {
    const unknownRequest = {
      ...request,
      id: 'req-unknown',
      metadata: { host_key: { state: 'unknown', title: '首次连接：请确认主机指纹', fingerprint: 'SHA256:unknown' } }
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
    expect(await screen.findByText('首次连接：请确认主机指纹')).toBeInTheDocument();
    expect(screen.queryByText('警告：主机密钥已变更')).not.toBeInTheDocument();
  });

  it('shows 警告：主机密钥已变更 as a heavier warning than unknown confirm', async () => {
    const changedRequest = {
      ...request,
      id: 'req-changed',
      metadata: { host_key: { state: 'changed', title: '警告：主机密钥已变更', fingerprint: 'SHA256:new' } }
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
    const warning = await screen.findByText('警告：主机密钥已变更');
    expect(warning).toBeInTheDocument();
    expect(screen.queryByText('首次连接：请确认主机指纹')).not.toBeInTheDocument();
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
  }, 20_000);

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
    expect(await screen.findByRole('heading', { name: '我的申请' })).toBeInTheDocument();
    expect(await screen.findByRole('columnheader', { name: '命令' })).toBeInTheDocument();
    expect(screen.getByRole('columnheader', { name: '申请人' })).toBeInTheDocument();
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
    await userEvent.click(await screen.findByRole('tab',{name:'生效中的授权'}));
    await userEvent.click(await screen.findByRole('button',{name:'连接'}));
    const start=await screen.findByRole('button',{name:'创建连接会话'});
    await waitFor(()=>expect(start).toBeEnabled());
    await userEvent.click(start);
    // E-3b：错误同时进 toast 与全局 aria-live 播报区，存在性用 findAllByText（与本文件既有用法一致）。
    expect((await screen.findAllByText('无法连接')).length).toBeGreaterThan(0);
    expect(screen.queryByText('没有权限')).not.toBeInTheDocument();
  });

  it('shows multi-level progress copy when ticket flow is bound', async () => {
    const flowRequest = {
      ...request,
      id: 'req-flow', requester_id:'9',
      ticket_flow_id: 'tf-1',
      current_level: 1,
      total_levels: 2,
      steps: [
        { id: 'ts-1', level: 1, status: 'pending', approver_user_ids: ['1'] },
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
    history.pushState(null, '', '/console/approvals');
    render(<App />);
    expect(await screen.findByText('当前：第 1 级 / 共 2 级')).toBeInTheDocument();
    expect(screen.getByText('审批中')).toBeInTheDocument();
    expect(screen.getByText('未开始')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '审批通过' })).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button',{name:'查看详情'}));
    expect(await screen.findByRole('button',{name:'拒绝'})).toBeVisible();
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
      if (url.split('?')[0].endsWith('/api/v1/assets/') && method === 'GET') return Response.json([]);
      return fetchMock(input, init);
    });
    history.pushState(null, '', '/assets');
    render(<App />);
    expect(await screen.findByText('没有可连接的资产')).toBeInTheDocument();
    expect(screen.getByText('请联系管理员授权')).toBeInTheDocument();
  });
});

describe('Wave 1 route compatibility and high-risk decisions', () => {
  it('preserves both query and prefilled form state from a legacy workflow link', async () => {
    history.pushState({ usr: { assetId: '117', accountId: 'support', protocol: 'ssh' } }, '', '/workflow?source=asset#new');
    render(<App />);
    expect(await screen.findByText('117')).toBeVisible();
    expect(screen.getByLabelText('账号')).toHaveValue('support');
    expect(location.pathname + location.search + location.hash).toBe('/workspace/requests?source=asset#new');
    expect(screen.queryByRole('button', { name: '审批通过' })).toBeNull();
  });

  it.each(['approve', 'reject'] as const)('sends reviewer input for %s only after confirmation', async action => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    const path = '/api/v1/workflows/requests/req-1/' + action;
    history.pushState(null, '', '/console/approvals');
    render(<App />);
    const label = action === 'approve' ? '审批通过' : '拒绝';
    if(action==='reject'){
      await userEvent.click(await screen.findByRole('button',{name:'更多操作'}));
      await userEvent.click(await screen.findByRole('menuitem',{name:label}));
    }else await userEvent.click(await screen.findByRole('button',{name:label}));
    const dialog=await screen.findByRole('dialog');
    const submit = within(dialog).getByRole('button', { name: label });
    expect(submit).toBeDisabled();
    expect(fetchMock.mock.calls.some(([url]) => url === path)).toBe(false);
    fireEvent.change(within(dialog).getByLabelText('审批意见'), { target: { value: '  已复核范围  ' } });
    await userEvent.click(submit);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(path, expect.objectContaining({
      method: 'POST', body: expect.stringContaining('"decision_reason":"已复核范围"')
    })));
  }, 15000);

  it.each([
    ['/sessions', '关闭会话', '/api/v1/sessions/session-1/close'],
    ['/workflow', '撤销', '/api/v1/workflows/requests/req-1/revoke']
  ])('requires a reason for %s mutations', async (route, label, path) => {
    const fetchMock = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', route);
    render(<App />);
    if(route==='/sessions'){
      await userEvent.click(await screen.findByRole('button',{name:'更多操作'}));
      await userEvent.click(await screen.findByRole('menuitem',{name:label}));
    }else await userEvent.click(await screen.findByRole('button',{name:label}));
    const dialog=await screen.findByRole('dialog');
    const submit = within(dialog).getByRole('button', { name: label });
    expect(submit).toBeDisabled();
    expect(fetchMock.mock.calls.some(([url]) => url === path)).toBe(false);
    fireEvent.change(within(dialog).getByLabelText('操作理由'), { target: { value: '工单结束' } });
    await userEvent.click(submit);
    await waitFor(() => expect(fetchMock).toHaveBeenCalledWith(path, expect.objectContaining({
      method: 'POST', body: JSON.stringify({ reason: '工单结束' })
    })));
  }, 15000);

  it('uses the tenant online-session endpoint only for the console monitor', async () => {
    const fallback = installFetch();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (input === '/api/v1/audits/online-sessions') return Response.json({ items: [{ ...session, client_ip: '10.0.1.2' }] });
      return fallback(input, init);
    });
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/console/sessions');
    render(<App />);
    expect(await screen.findByText('10.0.1.2')).toBeVisible();
    expect(fetchMock.mock.calls.some(([url]) => url === '/api/v1/sessions/')).toBe(false);
  });

  it('keeps immediate jobs and scheduled execution behind confirmation', async () => {
    const fallback = installFetch();
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      if (input === '/api/v1/job-center/jobs/') return Response.json({ items: [
        { id: 5, name: 'check-uptime', kind: 'adhoc', target_asset_ids: [1], adhoc_args: 'uptime', enabled: true }
      ] });
      if (input === '/api/v1/job-center/scheduler/tick') return Response.json({ queued: 1 });
      if (String(input).includes('/job-center/')) return Response.json({ items: [] });
      return fallback(input, init);
    });
    vi.stubGlobal('fetch', fetchMock);
    history.pushState(null, '', '/jobs');
    render(<App />);
    expect(await screen.findByRole('heading', { level: 1, name: '作业中心' })).toBeVisible();
    for (const [label, path] of [['立即执行', 'jobs/5/run'], ['立即检查定时作业', 'scheduler/tick']]) {
      await userEvent.click(await screen.findByRole('button', { name: label }));
      const dialog = await screen.findByRole('dialog');
      const submit = within(dialog).getByRole('button', { name: '确认' });
      expect(submit).toBeDisabled();
      expect(fetchMock.mock.calls.some(([url]) => String(url).endsWith(path))).toBe(false);
      fireEvent.change(within(dialog).getByLabelText('操作理由'), { target: { value: '计划变更' } });
      await userEvent.click(submit);
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(fetchMock).toHaveBeenCalledWith('/api/v1/job-center/' + path, expect.objectContaining({ method: 'POST' }));
    }
  }, 20000);
});
