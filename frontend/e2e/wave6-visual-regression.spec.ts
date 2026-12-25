import { expect, test, type Page } from '@playwright/test';
import { wave6Fixtures } from './wave6-fixtures';

// W6-G17。布局/主题断言在所有平台执行；像素比对的基线与平台相关（darwin/linux 字体渲染不同），
// 仅在 JG_VISUAL_SNAPSHOTS=1 时启用。
const snapshots = process.env.JG_VISUAL_SNAPSHOTS === '1';
const routes: [name: string, path: string, marker: string][] = [
  ['login', '/login', '.jg-login-card h1'],
  ['home', '/workspace/home', 'main h1'],
  ['overview', '/console/overview', 'main h1'],
  ['assets', '/console/assets', 'main h1'],
  ['workflow', '/workspace/requests', 'main h1'],
  ['sessions', '/workspace/sessions', 'main h1'],
  ['audits', '/console/audits', 'main h1'],
  ['terminal', '/connect/s1', '.jg-terminal .xterm'],
  ['replay', '/replay/1', '.jg-mark']
];

async function preferences(page: Page, locale: string, theme: string) {
  await page.addInitScript(({ locale, theme }) => {
    localStorage.setItem('jg.locale', locale);
    localStorage.setItem('jg.theme', theme);
  }, { locale, theme });
}

const overflow = (page: Page) =>
  page.evaluate(() => Math.max(0, document.documentElement.scrollWidth - document.documentElement.clientWidth));

/** 终端顶栏固定 44px（回放栏 48px），且所有可见子项在同一行。 */
async function expectSingleRowBar(page: Page, height: string) {
  const bar = page.locator('.jg-term-bar');
  await expect(bar).toHaveCSS('height', height);
  expect(await bar.evaluate(el => {
    const centers = [...el.children].map(child => child.getBoundingClientRect())
      .filter(box => box.width && box.height).map(box => box.top + box.height / 2);
    return Math.max(...centers) - Math.min(...centers);
  })).toBeLessThanOrEqual(2);
}

for (const viewport of [{ width: 1440, height: 900 }, { width: 390, height: 844 }]) {
  for (const theme of ['light', 'dark']) {
    for (const locale of ['zh-CN', 'en-US']) {
      test(`W6-G17 ${viewport.width} ${theme} ${locale}`, async ({ page }) => {
        test.setTimeout(120000);
        const errors: string[] = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.setViewportSize(viewport);
        // 水印与相对时间固定，像素基线才可复现。
        await page.clock.setFixedTime(new Date('2026-12-25T00:00:00Z'));
        const state = await wave6Fixtures(page);
        await preferences(page, locale, theme);
        for (const [name, path, marker] of routes) {
          state.loggedIn = name !== 'login';
          await page.goto(path);
          await expect(page.locator(marker).first(), path).toBeVisible();
          await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
          await expect(page.locator('.ant-skeleton:visible,.ant-spin-spinning:visible')).toHaveCount(0);
          await page.evaluate(() => document.fonts.ready.then(() => true));
          expect(await overflow(page), path + ' docOverflow').toBe(0);
          if (name === 'terminal') await expectSingleRowBar(page, '44px');
          if (name === 'replay') await expectSingleRowBar(page, '48px');
          if (name === 'replay') {
            if (viewport.width < 1024) await page.getByRole('button', {
              name: locale === 'zh-CN' ? '事件时间轴' : 'Event Timeline', exact: true }).click();
            else await expect(page.getByTestId('section-title')).toHaveCSS('font-size', '14px');
          }
          if (snapshots) {
            await expect(page).toHaveScreenshot(`${name}-${viewport.width}-${theme}-${locale}.png`,
              { maxDiffPixelRatio: 0.002, animations: 'disabled' });
          }
        }
        expect(errors).toEqual([]);
      });
    }
  }
}

for (const theme of ['light', 'dark']) {
  test(`theme-init applies ${theme} before the app bundle runs`, async ({ page }) => {
    await preferences(page, 'zh-CN', theme);
    // 拦掉应用脚本：此时 data-theme 只能来自 <head> 里的 theme-init.js。
    await page.route('**/assets/*.js', route => route.abort());
    await page.emulateMedia({ colorScheme: theme === 'dark' ? 'light' : 'dark' });
    await page.goto('/login', { waitUntil: 'domcontentloaded' });
    expect(await page.evaluate(() => document.documentElement.dataset.theme)).toBe(theme);
    await expect(page.locator('#root')).toBeEmpty();
  });
}

test('wide screens center the content column', async ({ page }) => {
  await page.setViewportSize({ width: 1920, height: 1080 });
  const state = await wave6Fixtures(page);
  state.loggedIn = true;
  for (const path of ['/workspace/home', '/console/overview', '/console/assets', '/console/audits']) {
    await page.goto(path);
    await expect(page.locator('main h1')).toBeVisible();
    const gap = await page.locator('.jg-content').evaluate(el => {
      const box = el.getBoundingClientRect(), frame = el.parentElement!.getBoundingClientRect();
      return { left: box.left - frame.left, right: frame.right - box.right, width: box.width };
    });
    expect(gap.width, path).toBe(1600);
    expect(Math.abs(gap.left - gap.right), path).toBeLessThanOrEqual(1);
    expect(await overflow(page)).toBe(0);
  }
});
