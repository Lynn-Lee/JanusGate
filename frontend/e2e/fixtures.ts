import type { Page, Route } from '@playwright/test';
import { onboardingStatus } from '../src/test/onboarding';

// E-1（基线 Q-03）：确定性 API 契约夹具。所有 /api 与 /health 请求由 page.route
// 拦截并按后端真实契约（ErrorResponse、列表 {items,total}、HttpOnly refresh cookie）
// 应答，不依赖真实后端/PG/Redis。夹具维护会话状态机：登录写 cookie、refresh 轮换、
// logout 清 cookie；access token 只存在于前端内存（与 C-7 模型一致）。

export type FixtureUser = {
  id: number;
  username: string;
  display_name: string;
  email: string;
  is_superuser: boolean;
  totp_enabled: boolean;
  permissions: string[];
  menu_permissions: string[];
  // E-5d：可选组织上下文；缺省无可访问组织（切换器不渲染，既有场景不受影响）。
  active_organization_id?: string | null;
  organizations?: { id: string; name: string; status: string }[];
};

export const CREDENTIALS = { username: 'e2e-admin', password: 'E2e-Passw0rd!' };

export const ADMIN_USER: FixtureUser = {
  id: 1,
  username: CREDENTIALS.username,
  display_name: 'E2E 管理员',
  email: 'e2e-admin@example.test',
  is_superuser: true,
  totp_enabled: false,
  permissions: ['admin'],
  menu_permissions: ['assets', 'accounts', 'sessions', 'workflows', 'tenancy', 'audits', 'settings', 'rbac']
};

export const LIMITED_USER: FixtureUser = {
  id: 2,
  username: 'e2e-limited',
  display_name: 'E2E 受限用户',
  email: 'e2e-limited@example.test',
  is_superuser: false,
  totp_enabled: false,
  permissions: ['assets:read'],
  menu_permissions: ['assets', 'audits']
};

export const NO_MENU_USER: FixtureUser = {
  id: 3,
  username: 'e2e-nomenu',
  display_name: 'E2E 无菜单用户',
  email: 'e2e-nomenu@example.test',
  is_superuser: false,
  totp_enabled: false,
  permissions: [],
  menu_permissions: []
};

// E-5d：带两个可访问组织的用户，用于组织切换 E2E 场景。
export const ORG_USER: FixtureUser = {
  id: 4,
  username: 'e2e-org',
  display_name: 'E2E 组织用户',
  email: 'e2e-org@example.test',
  is_superuser: false,
  totp_enabled: false,
  permissions: ['assets:read', 'accounts:read'],
  menu_permissions: ['assets', 'accounts', 'sessions', 'audits'],
  active_organization_id: 'org-alpha',
  organizations: [
    { id: 'org-alpha', name: 'Alpha 组织', status: 'active' },
    { id: 'org-beta', name: 'Beta 组织', status: 'active' }
  ]
};

// 浏览器 base64url（不依赖 Node Buffer，使 e2e 可纳入 DOM lib 的 typecheck）。
const b64url = (value: object): string =>
  btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');

// 前端 tokenPermissions 只解码 payload.permissions；签名不被前端校验，
// 夹具用固定占位签名，权限声明与 /auth/me 返回保持一致。
export function makeAccessToken(permissions: string[]): string {
  return [
    b64url({ alg: 'HS256', typ: 'JWT' }),
    b64url({ sub: '1', permissions, iat: 1_760_000_000, exp: 4_102_444_800, perm_ver: 1 }),
    'e2e-fixture-signature'
  ].join('.');
}

const REFRESH_COOKIE = 'janusgate_refresh';
const REFRESH_COOKIE_PATH = '/api/v1/auth';
const SET_COOKIE_LOGIN = `${REFRESH_COOKIE}=e2e-refresh-1; HttpOnly; Path=${REFRESH_COOKIE_PATH}; SameSite=Strict; Max-Age=604800`;
const SET_COOKIE_CLEAR = `${REFRESH_COOKIE}=; HttpOnly; Path=${REFRESH_COOKIE_PATH}; SameSite=Strict; Max-Age=0`;

// 字段与后端 app/schemas/asset.py AssetResponse 逐一对齐（P2-1）：
// required id/name/address/platform_id/asset_type/port/username/is_active/description/created_at。
export const ASSET_FIXTURES = [
  {
    id: 101,
    name: 'e2e-bastion-01',
    address: '10.0.0.11',
    platform_id: 1,
    asset_type: 'host',
    port: 22,
    username: 'root',
    is_active: true,
    description: 'E2E 契约夹具资产',
    created_at: '2026-12-17T00:00:00+00:00',
    namespace: '',
    has_server_ca: false,
    connect_protocols: ['ssh'],
    zone_id: null,
    is_favorite: false
  },
  {
    id: 102,
    name: 'e2e-db-01',
    address: '10.0.0.12',
    platform_id: 2,
    asset_type: 'database',
    port: 5432,
    username: 'postgres',
    is_active: true,
    description: '',
    created_at: '2026-12-17T00:00:00+00:00',
    namespace: '',
    has_server_ca: false,
    connect_protocols: ['postgresql'],
    zone_id: null,
    is_favorite: false
  }
];

// PlatformResponse（app/schemas/asset.py）：平台列按 platform_id 映射 name。
export const PLATFORM_FIXTURES = [
  { id: 1, name: 'Linux', category: 'host', asset_type: 'host', protocols: '["ssh"]', is_active: true },
  { id: 2, name: 'PostgreSQL', category: 'database', asset_type: 'database', protocols: '["postgresql"]', is_active: true }
];

export const ADMIN_USER_ROWS = [
  {
    id: 1,
    username: 'e2e-admin',
    display_name: 'E2E 管理员',
    email: 'e2e-admin@example.test',
    auth_type: 'local',
    is_active: true,
    security_key_count: 0,
    mfa_method: 'totp',
    mfa_method_after_security_key_clear: null
  },
  {
    id: 2,
    username: 'e2e-ldap-user',
    display_name: 'E2E LDAP 用户',
    email: 'ldap@example.test',
    auth_type: 'ldap',
    is_active: true,
    security_key_count: 1,
    mfa_method: 'security_key',
    mfa_method_after_security_key_clear: 'totp'
  }
];

// WebhookEndpointResponse（app/api/webhook_schemas.py）全字段。
export const CHANNEL_ROWS = [
  {
    id: 9,
    tenant_id: 'default',
    name: 'e2e-webhook',
    url: 'https://hooks.example.test/e2e',
    channel_type: 'webhook',
    event_types: ['audit.event.created'],
    status: 'active',
    signing_secret_configured: true,
    credential_configured: false,
    created_at: '2026-12-17T00:00:00+00:00',
    updated_at: '2026-12-17T00:00:00+00:00'
  }
];

const emptyList = { items: [], total: 0 };
// AuditEventList / LoginSessionList 额外 required limit/offset。
const emptyPagedList = { items: [], total: 0, limit: 50, offset: 0 };

export type ApiMockState = {
  loggedIn: boolean;
  accessToken: string | null;
  refreshCalls: number;
  logoutCalls: number;
  loginCalls: number;
  orgSwitchCalls: number;
  activeOrganizationId: string | null;
  unknownPaths: string[];
  requests: { method: string; path: string; authorization: string | null }[];
};

function errorBody(code: string, message: string) {
  return { code, message, detail: null, request_id: 'e2e-request-id' };
}

async function fulfillJson(route: Route, status: number, body: unknown, setCookie?: string) {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' };
  if (setCookie) headers['Set-Cookie'] = setCookie;
  await route.fulfill({ status, headers, body: JSON.stringify(body) });
}

export async function installApiFixtures(page: Page, user: FixtureUser = ADMIN_USER): Promise<ApiMockState> {
  let dismissed = false;
  const state: ApiMockState = {
    loggedIn: false,
    accessToken: null,
    refreshCalls: 0,
    logoutCalls: 0,
    loginCalls: 0,
    orgSwitchCalls: 0,
    activeOrganizationId: user.active_organization_id ?? null,
    unknownPaths: [],
    requests: []
  };

  await page.route(/\/(api\/|health)/, async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const method = request.method();
    state.requests.push({ method, path, authorization: request.headers()['authorization'] ?? null });

    if (path === '/health') {
      await fulfillJson(route, 200, { status: 'ok', version: '0.1.0-e2e' });
      return;
    }

    if (method === 'POST' && path === '/api/v1/auth/login') {
      state.loginCalls += 1;
      const body = request.postDataJSON() as { username?: string; password?: string };
      if (body?.username === CREDENTIALS.username && body?.password === CREDENTIALS.password) {
        state.loggedIn = true;
        state.accessToken = makeAccessToken(user.permissions);
        await fulfillJson(
          route,
          200,
          { access_token: state.accessToken, refresh_token: 'e2e-refresh-1', token_type: 'bearer' },
          SET_COOKIE_LOGIN
        );
      } else {
        await fulfillJson(route, 401, errorBody('INVALID_CREDENTIALS', '用户名或密码错误'));
      }
      return;
    }

    if (method === 'POST' && path === '/api/v1/auth/token/refresh') {
      state.refreshCalls += 1;
      if (state.loggedIn) {
        state.accessToken = makeAccessToken(user.permissions);
        await fulfillJson(
          route,
          200,
          { access_token: state.accessToken, refresh_token: 'e2e-refresh-rotated' },
          `${REFRESH_COOKIE}=e2e-refresh-rotated; HttpOnly; Path=${REFRESH_COOKIE_PATH}; SameSite=Strict; Max-Age=604800`
        );
      } else {
        await fulfillJson(route, 401, errorBody('UNAUTHORIZED', '会话已失效'));
      }
      return;
    }

    if (method === 'POST' && path === '/api/v1/auth/logout') {
      state.logoutCalls += 1;
      state.loggedIn = false;
      state.accessToken = null;
      await route.fulfill({ status: 204, headers: { 'Set-Cookie': SET_COOKIE_CLEAR } });
      return;
    }

    if (method === 'GET' && path === '/api/v1/auth/me') {
      if (state.loggedIn && request.headers()['authorization'] === `Bearer ${state.accessToken}`) {
        await fulfillJson(route, 200, {
          auth_type: 'local',
          ...user,
          active_organization_id: state.activeOrganizationId,
          organizations: user.organizations ?? []
        });
      } else {
        await fulfillJson(route, 401, errorBody('UNAUTHORIZED', '未认证'));
      }
      return;
    }

    if (method === 'GET' && path === '/api/v1/tenancy/organizations/accessible') {
      const organizations = user.organizations ?? [];
      await fulfillJson(route, 200, {
        items: organizations,
        active_organization_id: state.activeOrganizationId,
        total: organizations.length
      });
      return;
    }

    if (method === 'POST' && path === '/api/v1/tenancy/active-organization') {
      const body = request.postDataJSON() as { organization_id?: string };
      const organizations = user.organizations ?? [];
      const target = organizations.find((org) => org.id === body?.organization_id);
      if (!target) {
        await fulfillJson(route, 404, errorBody('ORGANIZATION_NOT_FOUND', '组织不存在'));
        return;
      }
      state.orgSwitchCalls += 1;
      state.activeOrganizationId = target.id;
      await fulfillJson(route, 200, {
        active_organization_id: target.id,
        organization: target,
        permissions: user.permissions,
        menu_permissions: user.menu_permissions
      });
      return;
    }

    if (path === '/api/v1/console/onboarding/status') {
      if (method === 'PATCH') dismissed = request.postDataJSON().dismissed;
      else if (method !== 'GET') return route.fulfill({ status: 405 });
      return fulfillJson(route, 200, onboardingStatus(dismissed));
    }

    if (method !== 'GET') {
      await fulfillJson(route, 200, {});
      return;
    }

    if (path.endsWith('/login-options')) {
      await fulfillJson(route, 200, { enabled: false, display_name: '' });
      return;
    }

    const getFixtures: Record<string, unknown> = {
      '/api/v1/auth/capabilities': { passkey_enabled: true },
      '/api/v1/auth/password/policy': { min_length: 8 },
      '/api/v1/auth/passkeys/': emptyList,
      '/api/v1/auth/apikeys': [],
      '/api/v1/auth/sessions': emptyPagedList,
      '/api/v1/auth/cas/settings': { enabled: false, server_url: '', display_name: '', callback_url: '' },
      '/api/v1/auth/saml/settings': { enabled: false, sso_url: '', display_name: '', acs_url: '', certificate_configured: false },
      '/api/v1/job-center/jobs/': emptyList,
      '/api/v1/job-center/executions/': emptyList,
      '/api/v1/job-center/playbooks/': emptyList,
      '/api/v1/job-center/variables/': emptyList,
      '/api/v1/tenancy/teams': emptyList,
      '/api/v1/tenancy/projects': emptyList,
      '/api/v1/accounts/': emptyList,
      '/api/v1/ssh-certificate-authorities/': emptyList,
      '/api/v1/ssh-certificate-authorities/trust-bundle': emptyList,
      '/api/v1/ssh-certificates/': emptyList,
      '/api/v1/assets/': url.searchParams.has('favorite') ? ASSET_FIXTURES.filter(a => a.is_favorite) : ASSET_FIXTURES,
      '/api/v1/admin/assets/': { items: ASSET_FIXTURES.map(a => ({ ...a, labels: [], node_id: null,
        platform: PLATFORM_FIXTURES.find(p => p.id === a.platform_id) })), total: ASSET_FIXTURES.length },
      '/api/v1/workflows/requests': emptyList,
      '/api/v1/workflows/grants/active': emptyList,
      '/api/v1/sessions/': emptyList,
      '/api/v1/role-bindings/': emptyList,
      '/api/v1/tenancy/organizations': emptyList,
      '/api/v1/assets/platforms': PLATFORM_FIXTURES,
      '/api/v1/asset-nodes/': {
        items: [{ id: 'node-root', tenant_id: 'default', parent_id: null, name: 'E2E 根节点', is_root: true, ancestor_ids: [] }]
      },
      '/api/v1/asset-nodes/ungrouped-assets': { items: [] },
      '/api/v1/zones/': emptyList,
      '/api/v1/zones/gateway-candidates/': [],
      '/api/v1/user-groups/': emptyList,
      '/api/v1/roles/': emptyList,
      '/api/v1/users/': { items: [], total: 0, limit: 200, offset: 0 },
      '/api/v1/admin/users/': { items: ADMIN_USER_ROWS, total: ADMIN_USER_ROWS.length, limit: 50, offset: 0 },
      '/api/v1/webhook-endpoints/': { items: CHANNEL_ROWS, total: CHANNEL_ROWS.length },
      '/api/v1/notification-subscriptions/': emptyList,
      '/api/v1/notification-templates/': emptyList,
      '/api/v1/notification-deliveries/report': {
        total: 0,
        limit: 20,
        offset: 0,
        status_counts: { pending: 0, delivered: 0, failed: 0, dead_letter: 0 },
        failed_count: 0,
        dead_letter_count: 0,
        attempts_distribution: { '0': 0, '1': 0, '2': 0, '3+': 0 },
        recent_failures: [],
        items: []
      },
      '/api/v1/in-app-messages/': emptyList,
      '/api/v1/auth/security-keys/': emptyList,
      '/api/v1/auth/oidc/settings': {
        enabled: false,
        display_name: '',
        issuer_url: '',
        client_id: '',
        client_secret_configured: false,
        scopes: 'openid profile email',
        callback_url: ''
      },
      '/api/v1/auth/oauth2/settings': {
        enabled: false,
        display_name: '',
        authorization_endpoint: '',
        token_endpoint: '',
        userinfo_endpoint: '',
        client_id: '',
        client_secret_configured: false,
        scopes: '',
        callback_url: ''
      },
      '/api/v1/auth/radius/settings': {
        enabled: false,
        host: '',
        port: 1812,
        timeout_seconds: 5,
        nas_identifier: '',
        secret_configured: false
      },
      '/api/v1/governance/preferences': { items: [] },
      '/api/v1/governance/settings': { items: [] },
      '/api/v1/governance/labels/': emptyList,
      '/api/v1/governance/leak-passwords': { items: [], total: 0, builtin_count: 0 },
      '/api/v1/governance/reports': emptyList,
      '/api/v1/workflows/ticket-flows': emptyList,
      '/api/v1/account-templates/': emptyList,
      '/api/v1/endpoints/': emptyList,
      '/api/v1/endpoint-rules/': emptyList,
      '/api/v1/connectors/': emptyList,
      '/api/v1/login-acls/': emptyList,
      '/api/v1/login-asset-acls/': emptyList,
      '/api/v1/connect-method-acls/': emptyList,
      '/api/v1/audits/reports/summary': {
        tenant_id: 'default',
        total: 0,
        high_or_critical_total: 0,
        by_severity: {},
        by_category: {},
        by_siem_delivery_status: {}
      },
      '/api/v1/audits/events': emptyPagedList,
      '/api/v1/audits/operate-logs': emptyPagedList,
      '/api/v1/audits/file-transfers': emptyPagedList,
      '/api/v1/audits/password-changes': emptyPagedList,
      '/api/v1/audits/job-logs': emptyPagedList,
      '/api/v1/audits/online-sessions': emptyList
    };

    if (path in getFixtures) {
      await fulfillJson(route, 200, getFixtures[path]);
      return;
    }
    if (path === '/api/v1/audits/activity-logs' || path === '/api/v1/audits/login-sessions') {
      await fulfillJson(route, 200, emptyPagedList);
      return;
    }
    // TreeAssetResponse（app/api/asset_tree_schemas.py）：id/name/address/node_id/location_label。
    if (/^\/api\/v1\/asset-nodes\/[^/]+\/assets$/.test(path)) {
      await fulfillJson(route, 200, {
        items: ASSET_FIXTURES.map((asset) => ({
          id: asset.id,
          name: asset.name,
          address: asset.address,
          node_id: 'node-root',
          location_label: 'E2E 根节点',
          zone_id: null
        }))
      });
      return;
    }
    if (path.startsWith('/api/v1/asset-permissions/')) {
      await fulfillJson(route, 200, { items: [] });
      return;
    }

    state.unknownPaths.push(`${method} ${path}`);
    await fulfillJson(route, 200, emptyList);
  });

  return state;
}

export async function loginThroughUi(page: Page, username = CREDENTIALS.username, password = CREDENTIALS.password) {
  await page.getByLabel('用户名 / 邮箱').fill(username);
  await page.getByLabel('密码', { exact: true }).fill(password);
  await page.getByRole('button', { name: '登录', exact: true }).click();
}

export async function expectNoTokenInWebStorage(page: Page) {
  const storage = await page.evaluate(() => {
    const dump = (storage: Storage) =>
      Array.from({ length: storage.length }, (_, index) => storage.key(index) as string);
    return { local: dump(window.localStorage), session: dump(window.sessionStorage) };
  });
  const tokenKeyPattern = /token|jwt|access|refresh|auth/i;
  const offenders = [...storage.local, ...storage.session].filter((key) => tokenKeyPattern.test(key));
  if (offenders.length > 0) {
    throw new Error(`Web Storage 存在令牌相关键: ${offenders.join(', ')}`);
  }
}
