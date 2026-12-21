import { test, expect, type Page } from '@playwright/test';
import { ADMIN_USER, installApiFixtures } from './fixtures';

async function workspace(page: Page, locale = 'en-US', theme = 'light') {
  const state = await installApiFixtures(page, { ...ADMIN_USER, display_name: 'Admin' });
  state.loggedIn = true;
  await page.addInitScript(({ locale, theme }) => {
    localStorage.setItem('jg.locale', locale);
    localStorage.setItem('jg.theme', theme);
  }, { locale, theme });
}

test('audit page filters keep one server pager and apply again on the next page', async ({ page }) => {
  await workspace(page);
  await page.route('**/audits/events*', route => {
    const query = new URL(route.request().url()).searchParams;
    const offset = Number(query.get('offset'));
    const items = Array.from({ length: offset ? 1 : 50 }, (_, i) => ({
      id: String(offset + i), actor_username: 'actor-' + (offset + i), event_type: 'auth.login.failed',
      category: 'auth', action: 'login', metadata: {}, severity: 'info', created_at: '2026-12-19T18:10:42Z'
    }));
    if(query.get('q')==='actor-50')return route.fulfill({json:{items:[{...items[0],actor_username:'actor-50'}],total:1,offset:0,limit:50}});
    return route.fulfill({ json: { items, offset, limit: 50, total: 51 } });
  });
  await page.goto('/console/audits');
  const panel = page.getByRole('tabpanel', { name: 'All events' });
  await expect(panel.locator('tr[data-row-key]')).toHaveCount(50);
  await expect(panel.locator('.ant-pagination')).toHaveCount(1);
  await panel.getByTitle('2',{exact:true}).click();
  await expect(panel.getByText('actor-50')).toBeVisible();
  await panel.getByRole('searchbox').fill('actor-50');
  await expect(page).toHaveURL(/\?q=actor-50$/);
  await expect(panel.locator('.ant-pagination')).toHaveCount(0);
  await expect(panel.getByRole('searchbox')).toHaveValue('actor-50');
  await panel.getByRole('button', { name: 'View Details' }).click();
  await expect(page.getByText('Audit Details')).toBeVisible();
  await expect(page.locator('main')).not.toContainText(/\p{Script=Han}/u);
});

for (const [locale, theme] of [['en-US', 'dark'], ['zh-CN', 'light']]) {
  test(`session times, actions and replay headers fit in ${locale} ${theme}`, async ({ page }, testInfo) => {
    await workspace(page, locale, theme);
    const en = locale === 'en-US';
    const items = ['active', 'closed', 'terminated', 'failed'].map((status, i) => ({
      id: 'session-' + i, jit_grant_id: 'grant-12345678', asset_id: 'prod-bastion-01', account_id: 'administrator',
      protocol: 'postgresql', status, created_at: '2026-12-19T18:10:42Z', closed_at: i ? '2026-12-19T18:18:53Z' : null
    }));
    await page.route('**/api/v1/sessions/', route => route.fulfill({ json: { items, total: items.length } }));
    await page.route('**/graphical-replayable*', route => route.fulfill({ json: { items: {} } }));
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto('/workspace/sessions');
    const table = page.locator('.jg-table');
    const actions = table.locator('tr[data-row-key="session-0"] td:last-child');
    await expect(actions.getByRole('button', { name: en ? 'Create Share' : '创建共享' })).toBeVisible();
    await expect(table.getByRole('columnheader', { name: en ? 'Closed At' : '关闭时间' })).toBeInViewport({ ratio: 1 });
    await expect(table.locator('time').first()).toHaveText(/ \d\d:\d\d:42$/);
    await expect(table.locator('time').last()).toHaveText(/ \d\d:\d\d:53$/);
    await expect(table.getByRole('columnheader',{name:en?'Protocol':'协议'})).toBeVisible();
    expect(await table.locator('time').evaluateAll(times => times.every(time => {
      const cell = time.closest('td')!;
      return time.getBoundingClientRect().right <= cell.getBoundingClientRect().right + 1;
    }))).toBe(true);
    await expect(page.getByRole('button',{name:en?'Join Shared Session':'加入他人共享'})).toBeVisible();
    await expect(table.locator('.ant-table').first()).toHaveCSS('background-color',
      en ? 'rgb(18, 24, 36)' : 'rgb(255, 255, 255)');
    if (en) {
      await expect(page.locator('main')).not.toContainText(/\p{Script=Han}/u);
      await actions.getByRole('button',{name:'More actions'}).click();
      await expect(page.getByRole('menuitem',{name:'Close Session'})).toHaveCSS('color', 'rgb(248, 113, 113)');
      await expect(table.locator('.ant-pagination-item-active a')).toHaveCSS('color', 'rgb(96, 165, 250)');
      await page.keyboard.press('Escape');
    } else {
      await expect(actions.getByRole('button',{name:'查看详情'})).toBeVisible();
    }
    await page.screenshot({ path: testInfo.outputPath('desktop.png'), fullPage: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await expect(actions).not.toHaveCSS('position', 'sticky');
    await actions.scrollIntoViewIfNeeded();
    await expect(actions).toHaveCSS('white-space', 'nowrap');
    expect(await actions.getByRole('button').evaluateAll(buttons =>
      new Set(buttons.map(button => button.getBoundingClientRect().top)).size)).toBe(1);
    const output = page.getByRole('columnheader', { name: en ? 'Status' : '状态' });
    await output.scrollIntoViewIfNeeded();
    expect(await output.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: testInfo.outputPath('mobile.png'), fullPage: true });
  });
}

test('English asset tree, request form and job tables include localized guidance', async ({ page }) => {
  await workspace(page);
  await page.route('**/asset-nodes/', route => route.fulfill({ json: {
    items: [{ id: 'root', name: 'Root', parent_id: null, is_root: true, ancestor_ids: [] }]
  } }));
  await page.goto('/console/assets');
  const main = page.locator('main');
  await expect(main.getByRole('button', { name: 'Create Node' })).toBeVisible();
  await expect(main.getByText(/The root node/)).toBeVisible();
  await expect(main).not.toContainText(/\p{Script=Han}/u);
  await page.goto('/workspace/requests');
  await expect(main.getByText('No access requests')).toBeVisible();
  await main.getByRole('tab',{name:'Active Grants'}).click();
  await expect(main.getByText('No active grants')).toBeVisible();
  await main.getByRole('button',{name:'New Access Request'}).click();
  const drawer=page.getByRole('dialog');
  await expect(drawer.getByRole('combobox',{name:'Asset'})).toBeVisible();
  await expect(drawer.getByRole('button',{name:'Submit Request'})).toBeDisabled();
  await expect(drawer).not.toContainText(/\p{Script=Han}/u);
  await expect(main).not.toContainText(/\p{Script=Han}/u);
  await page.goto('/console/jobs');
  for (const [tab, title] of [['Playbooks', 'No playbooks'], ['Variables', 'No job variables'], ['Executions', 'No executions'], ['Jobs', 'No jobs']]) {
    await main.getByRole('tab', { name: tab, exact: true }).click();
    await expect(main.getByText(title, { exact: true })).toBeVisible();
  }
  await main.getByRole('button', { name: 'New Job' }).click();
  await expect(page.getByRole('dialog').getByRole('switch').first()).not.toBeChecked();
  await expect(main).not.toContainText(/\p{Script=Han}/u);
});

test('English 5xx errors keep the request ID and retry without leaking server copy', async ({ page }) => {
  await workspace(page);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route('**/api/v1/sessions/', route => route.fulfill({
    status: 503, json: { code: 'UPSTREAM_ERROR', message: '服务暂时不可用', request_id: 'req_01JGXK7Q9ZC3V8M2' }
  }), { times: 1 });
  await page.goto('/workspace/sessions');
  const alert = page.getByRole('alert');
  await expect(alert).toContainText('Service temporarily unavailable');
  await expect(alert).not.toContainText(/\p{Script=Han}/u);
  await expect(alert).toContainText('Request ID: req_01JGXK7Q9ZC3V8M2');
  await expect(alert.locator('.jg-request-id')).toHaveCSS('text-align', 'left');
  await page.getByRole('button', { name: 'Language' }).click();
  await expect(alert).toContainText('服务暂时不可用');
  await page.getByRole('button', { name: '语言' }).click();
  await expect(alert).toContainText('Service temporarily unavailable');
  await alert.getByRole('button', { name: 'Retry' }).click();
  await expect(page.getByText('No sessions yet')).toBeVisible();
});

test('English preferences and settings preserve the user menu density control', async ({ page }) => {
  await workspace(page);
  await page.goto('/workspace/profile?tab=keys');
  await expect(page.getByText('No security keys yet')).toBeVisible();
  await page.getByRole('button', { name: 'User menu' }).click();
  await page.getByRole('menuitem', { name: 'Compact' }).click();
  await expect(page.locator('html')).toHaveAttribute('data-density', 'compact');
  await page.goto('/console/settings');
  const main = page.locator('main');
  await expect(main.getByRole('navigation', { name: 'Settings sections' })).toBeVisible();
  await main.getByRole('menuitem', { name: 'Zones & Routing' }).click();
  await expect(main.getByText('Add Routing Rule')).toBeVisible();
  await main.getByRole('menuitem', { name: 'Notifications', exact: true }).click();
  await expect(main.getByRole('tab', { name: 'Notification Delivery Report' })).toBeVisible();
  await main.getByRole('tab', { name: 'Notification Templates' }).click();
  await expect(main.getByText(/Allowed variables are \{\{ event_type \}\}/)).toBeVisible();
  const templates = main.locator('.ant-card').filter({ hasText: 'No notification templates yet' });
  await templates.getByRole('button', { name: 'Create Template' }).first().click();
  const dialog = page.getByRole('dialog', { name: 'Create Notification Template' });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByLabel('Body Template')).toHaveValue('Event {{ event_type }} for resource {{ resource_name }} ({{ resource_id }}).');
});
