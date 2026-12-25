import { expect, test } from '@playwright/test';
import { installApiFixtures, loginThroughUi } from './fixtures';

// E-3a：路由级 code-splitting 在 CSP script-src 'self' 下按路由动态加载独立 chunk。
// 断言未访问路由的 chunk 不提前加载、访问后同源 200 加载并渲染目标页面。

test.describe('E-3a 路由按需加载', () => {
  test('按路由动态加载独立 chunk，同源 200 且无 CSP 拦截', async ({ page }) => {
    const jsResponses: { url: string; status: number }[] = [];
    const consoleErrors: string[] = [];
    page.on('response', (response) => {
      const url = response.url();
      if (url.includes('/assets/') && url.endsWith('.js')) {
        jsResponses.push({ url, status: response.status() });
      }
    });
    page.on('console', (message) => {
      if (message.type() === 'error') {
        consoleErrors.push(message.text());
      }
    });

    await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();

    // 登录后只加载了入口与资产路由 chunk，设置/审计 chunk 未提前加载。
    expect(jsResponses.some(({ url }) => url.includes('SettingsPage'))).toBe(false);
    expect(jsResponses.some(({ url }) => url.includes('AuditsPage'))).toBe(false);
    const loadedAfterAssets = new Set(jsResponses.map(({ url }) => url)).size;
    expect(loadedAfterAssets).toBeGreaterThan(1);

    await page.getByRole('radiogroup', { name: '切换空间' }).getByText('控制台', { exact: true }).click();
    await page.getByRole('menuitem', { name: '系统设置' }).click();
    await expect(page.getByRole('heading', { name: '系统设置' })).toBeVisible();
    expect(jsResponses.some(({ url }) => url.includes('SettingsPage'))).toBe(true);

    await page.getByRole('menuitem', { name: '审计日志' }).click();
    await expect(page.getByRole('heading', { name: '审计日志' })).toBeVisible();
    expect(jsResponses.some(({ url }) => url.includes('AuditsPage'))).toBe(true);

    // 全部 chunk 同源且 200；动态 chunk 数量多于首屏（按路由增量加载）。
    const unique = new Map(jsResponses.map(({ url, status }) => [url, status]));
    expect(unique.size).toBeGreaterThan(loadedAfterAssets);
    for (const [url, status] of unique) {
      expect(new URL(url).origin).toBe(new URL(page.url()).origin);
      expect(status).toBe(200);
    }
    expect(consoleErrors.filter((text) => text.includes('Content Security Policy'))).toEqual([]);
  });

  test('深链 /settings 经 cookie 恢复后按需加载设置 chunk 并渲染', async ({ page }) => {
    const jsResponses: string[] = [];
    page.on('response', (response) => {
      const url = response.url();
      if (url.includes('/assets/') && url.endsWith('.js')) {
        jsResponses.push(url);
      }
    });
    await installApiFixtures(page);
    await page.goto('/login?next=%2Fassets');
    await loginThroughUi(page);
    await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();

    await page.goto('/settings');
    await expect(page.getByRole('heading', { name: '系统设置' })).toBeVisible();
    expect(jsResponses.some((url) => url.includes('SettingsPage'))).toBe(true);
    expect(jsResponses.some((url) => url.includes('AssetsPage'))).toBe(true);
  });
});
