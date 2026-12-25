import { expect, test } from '@playwright/test';
import { installApiFixtures, loginThroughUi } from './fixtures';

// E-1（基线 Q-03/C-7）：生产构建在镜像 nginx 的安全头/CSP 下正常加载。
// preview 响应头与 frontend/security-headers.conf 一致（见 vite.config.ts）。

test.describe('C-7 安全头/CSP 下的静态资源加载', () => {
  test('文档响应携带安全头与 CSP，页面无致命控制台错误', async ({ page }) => {
    const consoleErrors: { text: string; url: string }[] = [];
    const pageErrors: string[] = [];
    page.on('console', (message) => {
      if (message.type() === 'error') {
        consoleErrors.push({ text: message.text(), url: message.location()?.url ?? '' });
      }
    });
    page.on('pageerror', (error) => pageErrors.push(String(error)));

    await installApiFixtures(page);
    const response = await page.goto('/login?next=%2Fassets');
    expect(response?.status()).toBe(200);
    const headers = response!.headers();
    expect(headers['x-content-type-options']).toBe('nosniff');
    expect(headers['x-frame-options']).toBe('DENY');
    expect(headers['referrer-policy']).toBe('strict-origin-when-cross-origin');
    const csp = headers['content-security-policy'];
    expect(csp).toContain("default-src 'self'");
    expect(csp).toContain("script-src 'self'");
    expect(csp).toContain("object-src 'none'");
    expect(csp).toContain("frame-ancestors 'none'");

    // 登录页在 CSP 下完整渲染（antd 内联样式被 style-src unsafe-inline 放行）。
    await expect(page.getByRole('heading', { name: '登录 JanusGate' })).toBeVisible();
    const backgroundColor = await page.evaluate(() => {
      const card = document.querySelector('.jg-login-card');
      return card ? getComputedStyle(card).backgroundColor : '';
    });
    expect(backgroundColor).not.toBe('');

    await loginThroughUi(page);
    await expect(page.getByRole('heading', { name: '我的资产' })).toBeVisible();

    // 脚本/CSS 等静态资源全部加载，且无 CSP 拦截或致命 JS 错误。
    // 未登录时初始 cookie 刷新按契约返回 401，属于预期 API 应答而非静态资源故障。
    expect(pageErrors).toEqual([]);
    const fatal = consoleErrors.filter(({ text, url }) => {
      const expectedApiStatus =
        text.includes('Failed to load resource') && (url.includes('/api/') || url.includes('/health'));
      const favicon = text.includes('favicon');
      return !expectedApiStatus && !favicon;
    });
    expect(fatal).toEqual([]);
    expect(consoleErrors.some(({ text }) => text.includes('Content Security Policy'))).toBe(false);
  });

  test('构建产物脚本与样式同源加载成功', async ({ page }) => {
    await installApiFixtures(page);
    const assetFailures: string[] = [];
    page.on('response', (response) => {
      const url = response.url();
      if (url.includes('/assets/') && response.status() >= 400) {
        assetFailures.push(`${response.status()} ${url}`);
      }
    });

    await page.goto('/login?next=%2Fassets');
    await expect(page.getByRole('heading', { name: '登录 JanusGate' })).toBeVisible();
    expect(assetFailures).toEqual([]);

    const scripts = await page.evaluate(() =>
      Array.from(document.querySelectorAll('script[src]')).map((node) => (node as HTMLScriptElement).src)
    );
    expect(scripts.length).toBeGreaterThan(0);
    for (const src of scripts) {
      expect(new URL(src).origin).toBe(new URL(page.url()).origin);
    }
  });
});
