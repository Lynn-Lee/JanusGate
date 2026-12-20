import { expect, test } from '@playwright/test';
import { ADMIN_USER, ORG_USER, installApiFixtures, loginThroughUi } from './fixtures';

// E-5d：组织切换器契约场景。顶栏切换器列出可访问组织，切换调用
// POST /tenancy/active-organization 后刷新 /auth/me 更新当前组织与权限上下文。

test.describe('组织切换（E-5d）', () => {
  test('切换激活组织调用切换接口并刷新 /auth/me 上下文', async ({ page }) => {
    const state = await installApiFixtures(page, ORG_USER);
    await page.goto('/login');
    await loginThroughUi(page);
    await expect(page).toHaveURL(/\/workspace\/home$/);

    const switcher = page.getByRole('combobox', { name: '切换当前组织' });
    await expect(switcher).toBeAttached();
    // antd Select 的可点击区域是 selector（combobox input 被其覆盖）；下拉首次展开后
    // 选项 DOM 常驻（含相同 title），断言须限定在切换器选中项，避免命中下拉选项。
    const switcherSelect = page.locator('.ant-select').filter({ has: switcher });
    const selectionItem = switcherSelect.locator('.ant-select-selection-item');
    const selector = switcherSelect.locator('.ant-select-selector');
    // 初始激活组织为 Alpha。
    await expect(selectionItem).toHaveAttribute('title', 'Alpha 组织');
    await expect(selectionItem).toBeVisible();
    expect(state.activeOrganizationId).toBe('org-alpha');

    await selector.click();
    await page.locator('.ant-select-item-option').filter({ hasText: 'Beta 组织' }).click();

    // 切换接口被调用且激活组织更新为 Beta。
    await expect.poll(() => state.orgSwitchCalls).toBe(1);
    await expect.poll(() => state.activeOrganizationId).toBe('org-beta');
    await expect(selectionItem).toHaveAttribute('title', 'Beta 组织');
    await expect(selectionItem).toBeVisible();

    // 切换后刷新 /auth/me（请求计数增加），当前组织上下文随之更新。
    const meCalls = state.requests.filter((r) => r.path === '/api/v1/auth/me').length;
    expect(meCalls).toBeGreaterThanOrEqual(2);
    const switchRequest = state.requests.find(
      (r) => r.method === 'POST' && r.path === '/api/v1/tenancy/active-organization'
    );
    expect(switchRequest).toBeTruthy();
  });

  test('无可访问组织的用户不渲染组织切换器', async ({ page }) => {
    await installApiFixtures(page, ADMIN_USER);
    await page.goto('/login');
    await loginThroughUi(page);
    await expect(page).toHaveURL(/\/workspace\/home$/);
    await expect(page.getByRole('combobox', { name: '切换当前组织' })).toHaveCount(0);
  });
});
