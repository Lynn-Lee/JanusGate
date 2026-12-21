import { expect, test } from '@playwright/test';
import { ADMIN_USER_ROWS, CHANNEL_ROWS, installApiFixtures, loginThroughUi } from './fixtures';

// E-1（基线 Q-03）：管理设置页关键视图（用户列表 + 通知渠道），
// 断言真实渲染数据与关键请求契约，夹具来自后端列表契约 {items,total,...}。

test.describe('管理设置页关键视图', () => {
  test('超级管理员可见用户列表与通知渠道，数据来自管理接口契约', async ({ page }) => {
    const state = await installApiFixtures(page);
    await page.goto('/login');
    await loginThroughUi(page);
    await expect(page).toHaveURL(/\/workspace\/home$/);

    await page.getByRole('radiogroup', { name: '切换空间' }).getByText('控制台', { exact: true }).click();
    await page.getByRole('menuitem', { name: '系统设置' }).click();
    await expect(page).toHaveURL(/\/settings$/);
    await expect(page.getByRole('heading', { name: '系统设置' })).toBeVisible();

    await expect(page.getByText('0.1.0-e2e')).toBeVisible();
    expect(state.requests.some(r => r.path === '/api/v1/webhook-endpoints/')).toBe(false);
    await page.getByRole('link', { name: '前往用户与角色管理' }).click();
    // 用户列表面板：渲染夹具中的两行管理用户数据。
    for (const row of ADMIN_USER_ROWS) {
      await expect(page.getByRole('row', { name: new RegExp(row.username) })).toBeVisible();
    }
    await expect(page.getByRole('row', { name: /e2e-ldap-user/ }).getByText('LDAP', { exact: true })).toBeVisible();
    await expect(page.getByRole('row', { name: /e2e-admin/ }).getByText('本地', { exact: true })).toBeVisible();

    await page.goto('/console/settings?section=notifications');
    // 通知渠道面板：渲染夹具渠道行。
    await expect(page.getByRole('row', { name: new RegExp(CHANNEL_ROWS[0].name) })).toBeVisible();
    await expect(page.getByText('通用 WebHook')).toBeVisible();

    // 关键请求契约：管理用户列表与渠道列表均被真实调用且携带 Bearer。
    const adminUsersRequest = state.requests.find((request) => request.path === '/api/v1/admin/users/');
    expect(adminUsersRequest?.authorization).toMatch(/^Bearer ey/);
    const channelsRequest = state.requests.find((request) => request.path === '/api/v1/webhook-endpoints/');
    expect(channelsRequest?.authorization).toMatch(/^Bearer ey/);


    // 夹具外的未知 API 路径不应出现（契约覆盖完整性自检）。
    expect(state.unknownPaths).toEqual([]);
  });

  test('受限用户看不到管理面板且管理接口不被调用', async ({ page }) => {
    const limited = {
      id: 2,
      username: 'e2e-limited',
      display_name: 'E2E 受限用户',
      email: 'limited@example.test',
      is_superuser: false,
      totp_enabled: false,
      permissions: ['assets:read', 'acl:read'],
      menu_permissions: ['assets', 'settings']
    };
    const state = await installApiFixtures(page, limited);
    await page.goto('/login');
    await loginThroughUi(page);
    await page.goto('/settings');
    await expect(page.getByRole('heading', { name: '系统设置' })).toBeVisible();

    // 无 admin/rbac 权限：用户/用户组面板不渲染，管理接口不被调用。
    await expect(page.getByText('系统运行状态')).toBeVisible();
    expect(state.requests.some((request) => request.path === '/api/v1/admin/users/')).toBe(false);
    expect(state.requests.some((request) => request.path === '/api/v1/user-groups/')).toBe(false);
  });
});
