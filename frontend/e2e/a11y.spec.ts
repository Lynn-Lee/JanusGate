import { expect, test } from '@playwright/test';
import { installApiFixtures, loginThroughUi } from './fixtures';

// E-3b：基础无障碍 smoke——landmark、skip link 键盘可达、核心页面无未命名
// button、Settings 分区导航键盘可用且按权限显隐、登录错误 role="alert"。
// 不引入 axe 等新依赖，用 Playwright accessible role 断言。

const CORE_ROUTES = ['/workspace/home', '/console/overview', '/console/users', '/console/platforms', '/assets', '/accounts', '/sessions', '/workflow', '/tenancy', '/ssh-ca', '/audits', '/jobs', '/settings'];

// 可访问名称近似计算：aria-label > 文本 > 后代带 aria-label 的图标 > title >
// aria-labelledby / label[for] 关联（antd Form 的 Switch 等经 label 取名）。
function unnamedButtonsScript() {
  return Array.from(document.querySelectorAll('button'))
    .filter((button) => {
      const style = window.getComputedStyle(button);
      if (style.display === 'none' || style.visibility === 'hidden') return false;
      const labelledBy = button.getAttribute('aria-labelledby');
      const labelFor = button.id ? document.querySelector(`label[for="${button.id}"]`) : null;
      const name =
        button.getAttribute('aria-label') ||
        (button.textContent || '').trim() ||
        button.querySelector('[aria-label]')?.getAttribute('aria-label') ||
        button.getAttribute('title') ||
        (labelledBy ? document.getElementById(labelledBy)?.textContent : '') ||
        labelFor?.textContent ||
        '';
      return !name.trim();
    })
    .map((button) => button.outerHTML.slice(0, 160));
}

test.describe('无障碍基线 smoke（E-3b）', () => {
  test('登录后存在主导航与 main landmark，skip link 键盘聚焦可见并跳转', async ({ page }) => {
    await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await expect(page).toHaveURL(/\/assets$/);

    await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
    const main = page.getByRole('main');
    await expect(main).toBeVisible();
    await expect(main).toHaveAttribute('id', 'jg-main-content');

    // 当前菜单链接 aria-current="page"。
    await expect(page.getByRole('link', { name: '我的资产', exact: true })).toHaveAttribute('aria-current', 'page');

    // 从页面顶部 Tab 第一下聚焦 skip link，且聚焦时可见。
    await page.keyboard.press('Tab');
    const skip = page.getByRole('link', { name: '跳到主要内容' });
    await expect(skip).toBeFocused();
    await expect(skip).toBeVisible();

    await page.keyboard.press('Enter');
    await expect(main).toBeFocused();
  });

  test('核心页面没有未命名 button', async ({ page }) => {
    await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await expect(page).toHaveURL(/\/assets$/);

    for (const route of CORE_ROUTES) {
      await page.goto(route);
      await expect(page.getByRole('navigation', { name: '主导航' })).toBeVisible();
      await expect(page.getByRole('heading').first()).toBeVisible();
      const unnamed = await page.evaluate(unnamedButtonsScript);
      expect(unnamed, `${route} 存在未命名 button`).toEqual([]);
    }
  });

  test('Settings 分区导航键盘可用且 aria-controls 指向真实分区', async ({ page }) => {
    await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await page.goto('/settings');

    const nav = page.getByRole('navigation', { name: '设置分区导航' });
    await expect(nav).toBeVisible();
    const buttons = nav.getByRole('menuitem');
    await expect(buttons).toHaveCount(9);
    await expect(buttons.first()).toHaveAttribute('aria-current', 'page');

    // 每个 aria-controls 指向真实分区容器。
    const controls = await buttons.evaluateAll((items) => items.map((item) => item.getAttribute('aria-controls')));
    for (const id of controls) {
      expect(id).toBeTruthy();
      await expect(page.locator(`#${id}`)).toHaveCount(1);
    }

    // 键盘：方向键在分区间移动焦点，Enter 激活，aria-current 跟随。
    await buttons.first().focus();
    await page.keyboard.press('ArrowDown');
    await expect(buttons.nth(1)).toBeFocused();
    await page.keyboard.press('Enter');
    await expect(buttons.nth(1)).toHaveAttribute('aria-current', 'page');
    await expect(buttons.first()).not.toHaveAttribute('aria-current', 'page');
  });

  test('受限用户 Settings 分区导航只保留获授分区', async ({ page }) => {
    const limited = {
      id: 2,
      username: 'e2e-limited',
      display_name: 'E2E 受限用户',
      email: 'limited@example.test',
      is_superuser: false,
      totp_enabled: false,
      permissions: ['assets:read'],
      menu_permissions: ['assets', 'settings']
    };
    await installApiFixtures(page, limited);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await page.goto('/settings');

    const nav = page.getByRole('navigation', { name: '设置分区导航' });
    await expect(nav.getByRole('menuitem')).toHaveCount(2);
    await expect(nav.getByRole('menuitem', { name: '管理员维护' })).toHaveCount(0);
    await expect(nav.getByRole('menuitem', { name: '用户组管理' })).toHaveCount(0);
    await expect(nav.getByRole('menuitem', { name: '网域与 ACL' })).toHaveCount(0);
    await expect(nav.getByRole('menuitem', { name: '单点登录' })).toHaveCount(0);
  });

  test('登录错误经 role="alert" 播报', async ({ page }) => {
    await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page, 'e2e-admin', 'wrong-password');
    const alert = page.getByRole('alert');
    await expect(alert).toBeVisible();
    await expect(alert).toContainText('用户名或密码错误');
  });
});
test('响应式导航、主题、密度及语言偏好', async ({ page }, testInfo) => {
  await installApiFixtures(page);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto('/login?next=%2Fassets');
  await expect(page.getByRole('heading', { name: '登录 JanusGate' })).toBeVisible();
  await expect(page.locator('.jg-login-card')).toHaveCSS('width', '420px');
  await expect(page.locator('.jg-login-brand small')).toHaveCSS('color', 'rgb(71, 85, 105)');
  await page.screenshot({ path: testInfo.outputPath('login.png') });
  await page.setViewportSize({ width: 360, height: 740 });
  await expect(page.locator('.jg-login-brand')).toBeHidden();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(360);
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole('button', { name: '主题' }).click();
  await page.getByText('深色', { exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await loginThroughUi(page);
  await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();
  await expect(page.locator('.jg-sidebar')).toHaveCSS('width', '240px');
  await expect(page.locator('.jg-topbar')).toHaveCSS('height', '56px');
  await page.getByRole('button', { name: '折叠侧边栏' }).click();
  await expect(page.locator('.jg-sidebar')).toHaveCSS('width', '64px');
  await expect(page.locator('.jg-sidebar > button')).toHaveCSS('width', '63px');
  const row = page.getByRole('row', { name: /e2e-bastion-01/ });
  await expect(row).toHaveCSS('height', '44px');
  await expect(page.getByRole('banner').getByRole('button', { name: /界面密度/ })).toHaveCount(0);
  await page.locator('.jg-table-tools').getByRole('button', { name: /界面密度/ }).click();
  await expect(row).toHaveCSS('height', '36px');
  await page.screenshot({ path: testInfo.outputPath('compact-assets.png') });
  await page.getByRole('button', { name: '语言' }).click();
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('lang', 'en-US');
  await expect(page.locator('html')).toHaveAttribute('data-density', 'compact');
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(page.locator('.jg-sidebar')).toHaveCSS('width', '64px');
  await page.setViewportSize({ width: 900, height: 768 });
  await expect(page.getByRole('button', { name: 'Expand sidebar' })).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: 'Open navigation' }).click();
  await page.getByRole('radiogroup', { name: 'Switch space' }).getByText('Console', { exact: true }).click();
  await expect(page).toHaveURL(/\/console\/assets/);
  await expect(page.getByRole('heading', { name: 'Assets' })).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await page.getByRole('button', { name: 'Open navigation' }).click();
  await page.getByRole('link', { name: 'Audit Logs' }).click();
  await expect(page.getByRole('heading', { name: 'Audit Logs' })).toBeVisible();
  await expect(page.getByRole('dialog')).toHaveCount(0);
  await page.screenshot({ path: testInfo.outputPath('mobile-audit.png'), fullPage: true });
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
});
