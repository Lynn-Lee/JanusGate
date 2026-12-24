import { expect, test } from '@playwright/test';
import {
  ADMIN_USER,
  CREDENTIALS,
  expectNoTokenInWebStorage,
  installApiFixtures,
  loginThroughUi
} from './fixtures';

// E-1（基线 Q-03）：登录旅程与 C-7 内存令牌模型。access 只在内存，
// refresh 走 HttpOnly cookie；不得用 localStorage 注入令牌绕过登录。

test.describe('口令登录与内存令牌模型', () => {
  test('未登录访问受保护路由重定向到登录页', async ({ page }) => {
    const state = await installApiFixtures(page);
    await page.goto('/assets');
    await expect(page).toHaveURL(/\/login\?next=%2Fassets$/);
    await expect(page.getByRole('heading', { name: '登录 JanusGate' })).toBeVisible();
    // 初始化只做一次 cookie 刷新尝试，失败后不携带任何令牌。
    expect(state.refreshCalls).toBe(1);
    await expectNoTokenInWebStorage(page);
  });

  test('口令登录成功进入资产页，access 仅在内存且请求携带 Bearer', async ({ page }) => {
    const state = await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);

    await expect(page).toHaveURL(/\/assets$/);
    await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();
    await expect(page.getByText('E2E 管理员')).toBeVisible();

    // 登录契约：POST login 提交凭据，me 请求携带内存 access token。
    expect(state.loginCalls).toBe(1);
    const meRequest = state.requests.find((request) => request.path === '/api/v1/auth/me');
    expect(meRequest?.authorization).toMatch(/^Bearer ey/);

    // refresh cookie 为 HttpOnly，JS 不可读；Web Storage 无任何令牌键。
    const cookies = await page.context().cookies();
    const refreshCookie = cookies.find((cookie) => cookie.name === 'janusgate_refresh');
    expect(refreshCookie?.httpOnly).toBe(true);
    expect(refreshCookie?.sameSite).toBe('Strict');
    expect(refreshCookie?.path).toBe('/api/v1/auth');
    const jsCookie = await page.evaluate(() => document.cookie);
    expect(jsCookie).not.toContain('janusgate_refresh');
    await expectNoTokenInWebStorage(page);
  });

  test('错误口令显示后端契约错误且不建立会话', async ({ page }) => {
    const state = await installApiFixtures(page);
    await page.goto('/login');
    await loginThroughUi(page, CREDENTIALS.username, 'wrong-password');

    await expect(page.getByText('用户名或密码错误')).toBeVisible();
    await expect(page).toHaveURL(/\/login$/);
    expect(state.loggedIn).toBe(false);
    const cookies = await page.context().cookies();
    expect(cookies.find((cookie) => cookie.name === 'janusgate_refresh')).toBeUndefined();
    await expectNoTokenInWebStorage(page);
  });

  test('刷新页面经 HttpOnly cookie 恢复会话，不依赖 Web Storage', async ({ page }) => {
    const state = await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();

    await page.reload();
    await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();
    expect(state.refreshCalls).toBeGreaterThanOrEqual(2);
    await expectNoTokenInWebStorage(page);
  });

  test('登出吊销会话并清 cookie，回到登录页后受保护路由再次重定向', async ({ page }) => {
    const state = await installApiFixtures(page, ADMIN_USER);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();

    await page.getByRole('button', { name: '用户菜单' }).click();
    await page.getByRole('menuitem', { name: '退出登录' }).click();
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('heading', { name: '登录 JanusGate' })).toBeVisible();

    // 登出契约：携带 Bearer 调 logout，响应清 refresh cookie。
    expect(state.logoutCalls).toBe(1);
    const logoutRequest = state.requests.find((request) => request.path === '/api/v1/auth/logout');
    expect(logoutRequest?.method).toBe('POST');
    expect(logoutRequest?.authorization).toMatch(/^Bearer ey/);
    const cookies = await page.context().cookies();
    expect(cookies.find((cookie) => cookie.name === 'janusgate_refresh')).toBeUndefined();
    await expectNoTokenInWebStorage(page);

    await page.goto('/settings');
    await expect(page).toHaveURL(/\/login\?next=%2Fsettings$/);
  });
});


test('租户参数和手工切换同时约束登录选项、SSO 和口令', async ({ page }) => {
  await installApiFixtures(page);
  await page.route('**/auth/oidc/login-options?*', route => {
    const tenant = new URL(route.request().url()).searchParams.get('tenant_id');
    return route.fulfill({ json: { enabled: true, display_name: tenant + ' SSO' } });
  });
  await page.route('**/auth/oidc/start?*', route => route.fulfill({ contentType: 'text/plain', body: 'SSO' }));
  await page.goto('/login?tenant=blue');
  const input = page.getByLabel('租户 ID（可选）');
  await expect(input).toHaveValue('blue');
  await expect(page.getByRole('button', { name: /blue SSO/ })).toBeVisible();
  await input.fill('green');
  await page.getByRole('button', { name: /green SSO/ }).click();
  await expect(page).toHaveURL(/oidc\/start\?.*tenant_id=green/);
  await page.goto('/login?tenant_id=blue&next=%2Fassets');
  const request = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/auth/login'));
  await loginThroughUi(page);
  expect((await request).postDataJSON().tenant_id).toBe('blue');
  await expect(page).toHaveURL(/\/assets$/);
});


test('登录子域解析和 URL 参数优先级', async ({ page, baseURL }) => {
  await installApiFixtures(page);
  const login = new URL('/login', baseURL);
  login.hostname = 'blue.localhost';
  await page.goto(login.href);
  const input = page.getByLabel('租户 ID（可选）');
  await expect(input).toHaveValue('blue');
  login.searchParams.set('tenant', 'green');
  await page.goto(login.href);
  await expect(input).toHaveValue('green');
});
