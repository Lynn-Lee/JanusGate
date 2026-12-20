import { expect, test } from '@playwright/test';
import { LIMITED_USER, NO_MENU_USER, installApiFixtures, loginThroughUi } from './fixtures';

// E-1（基线 Q-03/Q-05）：菜单权限收敛与路由守卫。导航隐藏不是 API 安全边界，
// 但前端必须按 /auth/me 的 menu_permissions 过滤菜单并守卫路由。

test.describe('菜单权限收敛与未授权路由', () => {
  test('受限用户只看到获授菜单，直连未授权路由被重定向到首个获授菜单', async ({ page }) => {
    await installApiFixtures(page, LIMITED_USER);
    await page.goto('/login');
    await loginThroughUi(page);
    await expect(page).toHaveURL(/\/workspace\/home$/);

    const menu = page.getByRole('menu');
    await expect(menu.getByRole('menuitem', { name: '我的资产' })).toBeVisible();
    await expect(menu.getByRole('menuitem', { name: '审计日志' })).toHaveCount(0);
    await expect(menu.getByRole('menuitem', { name: '系统设置' })).toHaveCount(0);
    await expect(menu.getByRole('menuitem', { name: '账号与凭据' })).toHaveCount(0);
    await expect(menu.getByRole('menuitem', { name: '多租户' })).toHaveCount(0);

    await menu.getByRole('menuitem', { name: '我的资产' }).click();
    await expect(page).toHaveURL(/\/workspace\/assets$/);
    await expect(page.getByText('选择当前可连接的资产。')).toBeVisible();

    // P2-1：资产行字段来自真实 AssetResponse 契约——名称/地址可见，平台列按
    // platform_id 映射 platforms 夹具的 name。若夹具漂移回 platform 字符串或缺
    // platform_id，平台列将渲染「平台 #undefined」，以下断言即失败。
    const bastionRow = page.getByRole('row', { name: /e2e-bastion-01/ });
    await expect(bastionRow).toBeVisible();
    await expect(bastionRow.getByText('10.0.0.11')).toBeVisible();
    await expect(bastionRow.getByText('Linux', { exact: true })).toBeVisible();
    const dbRow = page.getByRole('row', { name: /e2e-db-01/ });
    await expect(dbRow).toBeVisible();
    await expect(dbRow.getByText('PostgreSQL', { exact: true })).toBeVisible();

    await page.getByRole('radiogroup', { name: '切换空间' }).getByText('控制台', { exact: true }).click();
    await expect(menu.getByRole('menuitem', { name: '审计日志' })).toBeVisible();
    await expect(menu.getByRole('menuitem', { name: '资产管理' })).toHaveCount(0);
    await expect(menu.getByRole('menuitem', { name: '系统设置' })).toHaveCount(0);
    await page.goto('/settings');
    await expect(page).toHaveURL(/\/console\/overview$/);
    await page.goto('/tenancy');
    await expect(page).toHaveURL(/\/console\/overview$/);
  });

  test('无任何菜单权限的账号看到无权限态并可退出', async ({ page }) => {
    const state = await installApiFixtures(page, NO_MENU_USER);
    await page.goto('/login');
    await loginThroughUi(page);

    await expect(page.getByText('没有可访问的功能')).toBeVisible();
    await expect(
      page.getByText('当前账号没有被授予任何菜单权限，请联系管理员分配角色。')
    ).toBeVisible();
    await expect(page.getByRole('menuitem')).toHaveCount(2);
    await expect(page.getByRole('link', { name: '工作台首页' })).toBeVisible();
    await expect(page.getByRole('link', { name: '个人安全与偏好' })).toBeVisible();

    await page.getByRole('button', { name: '退出登录' }).click();
    await expect(page).toHaveURL(/\/login$/);
    expect(state.logoutCalls).toBe(1);
  });

  test('受限用户点击获授菜单正常切换视图', async ({ page }) => {
    await installApiFixtures(page, LIMITED_USER);
    await page.goto('/login');
    await loginThroughUi(page);
    await expect(page).toHaveURL(/\/workspace\/home$/);

    await page.getByRole('radiogroup', { name: '切换空间' }).getByText('控制台', { exact: true }).click();
    await page.getByRole('menuitem', { name: '审计日志' }).click();
    await expect(page).toHaveURL(/\/audits$/);
    await expect(page.getByRole('heading', { name: '审计日志' })).toBeVisible();
  });
});
