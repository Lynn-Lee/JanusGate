import { expect, test } from '@playwright/test';
import { PLATFORM_FIXTURES, ASSET_FIXTURES } from './fixtures';
import { setWave6Preferences, wave6Fixtures } from './wave6-fixtures';

test.use({ viewport: { width: 1440, height: 900 } });

test('login shows the auto-detected tenant and ships no inline script', async ({ page }) => {
  await wave6Fixtures(page);
  const response = await page.goto('/login?tenant_id=blue');
  await expect(page.getByText('已自动识别租户：blue')).toBeVisible();
  expect(response!.headers()['content-security-policy']).toContain("script-src 'self'");
  expect(await response!.text()).not.toMatch(/<script(?![^>]*\bsrc=)[^>]*>/);
  await page.locator('#tenant').fill('red');
  await expect(page.getByText(/已自动识别租户/)).toHaveCount(0);
});

test('audit filters are removable chips with distinct empty states', async ({ page }) => {
  const state = await wave6Fixtures(page);
  state.loggedIn = true;
  await page.goto('/console/audits');
  await expect(page.getByText('暂无审计记录')).toBeVisible();
  for (const preset of ['1h', '24h', '7d', '30d']) await expect(page.getByTestId('audit-time-preset-' + preset)).toBeVisible();
  await page.getByTestId('audit-time-preset-7d').click();
  await expect(page).toHaveURL(/preset=7d/);
  await expect(page.getByTestId('audit-empty-filtered')).toContainText('当前筛选无匹配结果');
  await expect(page.getByTestId('audit-filter-chips')).toContainText('最近 7 天');
  await page.reload();
  await expect(page.getByTestId('audit-time-preset-7d')).toHaveAttribute('aria-pressed', 'true');
  await page.getByTestId('audit-filter-clear-all').click();
  await expect(page.getByTestId('audit-filter-chips')).toHaveCount(0);
  await expect(page).toHaveURL(/\/console\/audits$/);
});

test('replay deep link seeks, marks risk by shape and copies the timestamp', async ({ page, context }) => {
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);
  const state = await wave6Fixtures(page);
  state.loggedIn = true;
  await page.goto('/replay/1?t=19');
  await expect(page.getByRole('slider')).toHaveValue('19000');
  await expect(page.locator('.jg-timeline [aria-current="true"]')).toContainText('cat /missing');
  for (const [index, risk] of [[0, 'normal'], [1, 'high'], [2, 'critical']] as const) {
    const mark = page.getByTestId('replay-marker-' + index);
    await expect(mark).toHaveAttribute('data-risk', risk);
    const box = (await mark.boundingBox())!;
    expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(24);
  }
  const shapes = await page.locator('.jg-mark').evaluateAll(marks => marks.map(mark => {
    const style = getComputedStyle(mark, '::before');
    return [style.borderRadius, style.transform !== 'none', style.clipPath !== 'none', style.backgroundColor].join('|');
  }));
  expect(new Set(shapes).size).toBe(3);
  await page.getByTestId('replay-copy-deeplink-btn').click();
  await expect(page.getByText('已复制 00:19 时间点链接')).toBeVisible();
  expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(new URL('/replay/1?t=19', page.url()).href);
  const marker = page.getByTestId('replay-marker-2');
  const popover = page.getByTestId('replay-marker-popover');
  await marker.hover();
  await expect(popover).toBeVisible();
  await marker.click();
  await expect(popover).toBeVisible();
  await expect(popover).toContainText('00:41');
  await expect(popover).toContainText('已拦截');
  await popover.getByRole('button', { name: '跳转到此处' }).click();
  await expect(page.getByRole('slider')).toHaveValue('41000');
  await page.setViewportSize({ width: 390, height: 844 });
  const box = (await page.getByTestId('replay-marker-0').boundingBox())!;
  expect(Math.min(box.width, box.height)).toBeGreaterThanOrEqual(24);
  await page.goto('/replay/1?t=9999');
  await expect(page.getByRole('slider')).toHaveValue('60000');
});

test('moving an asset previews impact and submits once with a reason', async ({ page }) => {
  const state = await wave6Fixtures(page);
  state.loggedIn = true;
  await page.route('**/api/v1/asset-nodes/', r => r.fulfill({ json: { items: [
    { id: 'node-root', parent_id: null, name: '根', is_root: true, ancestor_ids: [] },
    { id: 'n-prod', parent_id: 'node-root', name: '生产节点', is_root: false, ancestor_ids: ['node-root'] }
  ] } }));
  const asset = { ...ASSET_FIXTURES[0], labels: [], node_id: null, platform: PLATFORM_FIXTURES[0] };
  await page.route('**/api/v1/admin/assets/?*', r => r.fulfill({ json: { items: [asset], total: 1 } }));
  await page.route('**/asset-nodes/n-prod/hang-impact?*', r => r.fulfill({ json: {
    lost: [{ subject_id: '7', asset_id: '101', asset_name: asset.name }] } }));
  const posts: { reason?: string; body: unknown }[] = [];
  await page.route('**/asset-nodes/n-prod/assets', r => {
    if (r.request().method() === 'POST') posts.push({ reason: r.request().headers().reason, body: r.request().postDataJSON() });
    return r.fulfill({ json: { items: [] } });
  });
  await page.goto('/console/assets');
  await page.getByRole('button', { name: '更多' }).first().click();
  await page.getByRole('menuitem', { name: '移动到…' }).click();
  const modal = page.getByTestId('asset-move-modal');
  const submit = modal.getByRole('button', { name: '确认移动' });
  await expect(submit).toBeDisabled();
  await modal.getByRole('combobox').click();
  await page.locator('.ant-select-item-option-content').filter({ hasText: '生产节点' }).click();
  await expect(page.getByTestId('asset-move-impact')).toContainText('7 将无法连接');
  await modal.getByLabel('操作理由').fill('资源调整');
  await submit.click();
  await expect(modal).toBeHidden();
  expect(posts).toEqual([{ reason: encodeURIComponent('资源调整'), body: { asset_id: 101 } }]);
});

for (const theme of ['light', 'dark']) {
  test(`watermark, section titles and drawer footer in ${theme}`, async ({ page }) => {
    const state = await wave6Fixtures(page);
    state.loggedIn = true;
    await setWave6Preferences(page, theme);
    await page.goto('/console/settings?section=general');
    await page.getByTestId('watermark-switch').click();
    await page.getByRole('button', { name: '保存系统配置' }).click();
    const dialog = page.getByRole('dialog');
    await expect(dialog).toContainText('停用终端与回放水印？');
    await expect(dialog).toContainText('合规取证与追溯能力');
    await expect(dialog.getByRole('button', { name: '停用水印' })).toBeDisabled();
    await dialog.getByRole('button', { name: '取消' }).click();
    await page.goto('/console/assets?action=create');
    const title = page.locator('.ant-drawer-open').getByTestId('section-title').first();
    await expect(title).toHaveCSS('font-size', '16px');
    await expect(page.locator('.ant-drawer-open .jg-w2-footer')).toHaveCSS('border-top-width', '1px');
  });
}
