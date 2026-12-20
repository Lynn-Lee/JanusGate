import { expect, test, type Page, type Route } from '@playwright/test';
import { ADMIN_USER, ADMIN_USER_ROWS, ASSET_FIXTURES, PLATFORM_FIXTURES, expectNoTokenInWebStorage, installApiFixtures } from './fixtures';

const host = { ...ASSET_FIXTURES[0], description: 'Edge', node_id: 'east', labels: [], platform: PLATFORM_FIXTURES[0], is_favorite: true };
const protocol = { id: 'ssh', name: 'SSH', default_port: 22, channel_wired: true, credential_types: ['password'] };
const grant = { id: 'grant-a', subject_id: '1', asset_id: '101', protocol: 'ssh', account_id: 'root',
  action: 'session.connect', status: 'active', expires_at: '2099-12-20T00:00:00Z' };

const list = (items: unknown[]) => ({ items, total: items.length });
const dialog = (page: Page) => page.getByRole('dialog');
const save = async (page: Page) => dialog(page).getByRole('button', { name: 'Save', exact: true }).click();

async function remove(page: Page, row: string, label: string) {
  await page.getByRole('row', { name: new RegExp(row) }).getByRole('button', { name: 'More actions' }).click();
  await page.getByRole('menuitem', { name: label, exact: true }).click();
  const modal = dialog(page);
  const submit = modal.getByRole('button', { name: 'Confirm' });
  await expect(submit).toBeDisabled();
  await modal.getByLabel('Reason').fill('Decommission');
  await modal.getByLabel('Type ' + row + ' to confirm').fill(row);
  await submit.click();
}

test.beforeEach(async ({ page }) => {
  const state = await installApiFixtures(page, { ...ADMIN_USER, display_name: 'Operator' });
  state.loggedIn = true;
  await page.route('**/api/v1/assets/?*', r => r.fulfill({ json: [host] }));
  await page.route('**/api/v1/asset-nodes/', r => r.fulfill({ json: list([
    { id: 'root', name: 'Root', is_root: true, ancestor_ids: [], parent_id: null },
    { id: 'east', name: 'East', is_root: false, ancestor_ids: ['root'], parent_id: 'root' }
  ]) }));
  await page.route('**/api/v1/asset-nodes/ungrouped-assets', r => r.fulfill({ json: list([host]) }));
  await page.route('**/api/v1/protocols/by-asset-type/host', r => r.fulfill({ json: list([protocol]) }));
  await page.goto('/home');
  await expect(page).toHaveURL(/\/workspace\/home$/);
  await page.getByRole('button', { name: '语言' }).click();
  await expect(page.locator('html')).toHaveAttribute('lang', 'en-US');
});

test('home and filtered assets open the connection drawer without storing a ticket', async ({ page }) => {
  await page.route('**/assets/101/connectable-accounts', r => r.fulfill({ json: list([
    { account_id: 'root', username: 'root', protocol: 'ssh', verify_status: 'success' }
  ]) }));
  await page.route('**/workflows/grants/active', r => r.fulfill({ json: list([grant]) }));
  await page.route('**/sessions/connection-token', r => r.fulfill({ json: { connection_token: 'fixture-connection' } }));
  await page.route('**/sessions/', r => {
    expect(r.request().postDataJSON()).toEqual({ jit_grant_id: 'grant-a', asset_id: '101',
      account_id: 'root', protocol: 'ssh', connection_token: 'fixture-connection' });
    return r.fulfill({ json: { id: 'demo-session', connection_url: 'ssh://example.test' } });
  });
  await expect(page.locator('main h1')).toContainText('Operator');
  await page.getByRole('article').getByRole('button', { name: 'Connect', exact: true }).click();
  await dialog(page).getByLabel('Session Note').fill('local only');
  await dialog(page).getByRole('button', { name: 'Start Session' }).click();
  await expect(dialog(page).getByText('Session Ready')).toBeVisible();
  await expect(dialog(page).getByText('ssh://example.test')).toBeVisible();
  await expect(dialog(page).getByRole('button', { name: 'Open Web Terminal' })).toBeDisabled();
  await expectNoTokenInWebStorage(page);
  await page.keyboard.press('Escape');
  await page.goto('/assets?node=east&protocol=ssh&favorite=1#list');
  await expect(page).toHaveURL(/workspace\/assets\?node=east&protocol=ssh&favorite=1#list/);
  await expect(page.locator('.jg-asset-connect-tree')).toHaveCSS('width', '260px');
  await page.getByRole('row', { name: /e2e-bastion/ }).getByRole('button', { name: 'Connect' }).click();
  await expect(dialog(page)).not.toContainText(/\p{Script=Han}/u);
  await page.keyboard.press('Escape');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: /Folders/ }).click();
  await expect(dialog(page).getByText('East')).toBeVisible();
});

test('overview isolates failures and preserves the other KPIs during refresh', async ({ page }) => {
  await page.route('**/audits/login-sessions*', r => r.fulfill({ status: 503, json: { request_id: 'login-503' } }));
  let count = 0;
  let resume: (() => void) | undefined;
  await page.route('**/audits/online-sessions', async r => {
    if (++count === 2) await new Promise<void>(resolve => { resume = resolve; });
    await r.fulfill({ json: { items: [], total: 40 + count } });
  });
  await page.goto('/console/overview');
  await expect(page.getByText('Unavailable')).toBeVisible();
  const kpi = page.locator('.jg-kpi').filter({ hasText: 'Active PAM Sessions' });
  await expect(kpi).toContainText('41');
  await page.getByRole('button', { name: /Refresh$/ }).click();
  await expect.poll(() => count).toBe(2);
  await expect(kpi).toContainText('41');
  resume?.();
  await expect(kpi).toContainText('42');
  await page.goto('/dashboard');
  await expect(page).toHaveURL(/console\/overview$/);
});

test('inventory create, full admin detail, edit and remove', async ({ page }) => {
  let row = host;
  const writes: string[] = [];
  await page.route('**/api/v1/admin/assets/**', route => route.fulfill({ json: route.request().url().endsWith('/101') ? row : list([row]) }));
  await page.route(/\/api\/v1\/assets\/(101)?$/, async route => {
    const req = route.request();
    writes.push(req.method());
    if (req.method() !== 'DELETE') row = { ...row, ...req.postDataJSON() };
    await route.fulfill({ json: row });
  });
  await page.goto('/console/assets?action=create');
  await dialog(page).getByLabel('Asset name').fill('New-host');
  await dialog(page).getByLabel('Address').fill('edge.example');
  await dialog(page).getByLabel('Platform', { exact: true }).click({ force: true });
  await page.locator('.ant-select-item-option').getByText('Linux').click();
  await save(page);
  const asset = page.getByRole('row', { name: /New-host/ });
  await asset.getByRole('button', { name: 'Asset Details' }).click();
  await expect(dialog(page).getByText('Network Zone')).toBeVisible();
  await dialog(page).getByRole('button', { name: 'Edit', exact: true }).click();
  await dialog(page).getByLabel('Asset name').fill('Renamed-host');
  await save(page);
  await remove(page, 'Renamed-host', 'Delete Asset');
  await expect.poll(() => writes).toEqual(['POST', 'PATCH', 'DELETE']);
});

test('platform protocols and in-use rejection preserve the current template', async ({ page }) => {
  let row = PLATFORM_FIXTURES[0];
  await page.route('**/api/v1/assets/platforms*', async route => {
    const req = route.request();
    if (req.method() === 'GET') return route.fulfill({ json: [row] });
    row = { ...row, ...req.postDataJSON() };
    return route.fulfill({ json: row });
  });
  await page.route('**/api/v1/assets/platforms/1', route => {
    if (route.request().method() === 'DELETE') return route.fulfill({ status: 400, json: { detail: 'PLATFORM_IN_USE', request_id: 'in-use-42' } });
    row = { ...row, ...route.request().postDataJSON() };
    return route.fulfill({ json: row });
  });
  await page.goto('/platforms');
  await page.getByRole('main').getByRole('button', { name: /New Platform/ }).first().click();
  await dialog(page).getByLabel('Name', { exact: true }).fill('Edge-template');
  await dialog(page).getByRole('checkbox', { name: /SSH/ }).check();
  await save(page);
  await page.getByRole('row', { name: /Edge-template/ }).getByRole('button', { name: 'Edit' }).click();
  await dialog(page).getByLabel('Name', { exact: true }).fill('Edge-linux');
  await save(page);
  await remove(page, 'Edge-linux', 'Delete');
  await expect(dialog(page)).toContainText('still in use');
  await expect(dialog(page)).toContainText('in-use-42');
  expect(row.protocols).toBe('["ssh"]');
});

test('local users create, edit, password and MFA reset, lifecycle and delete', async ({ page }) => {
  let username = '';
  let display = '';
  const writes: string[] = [];
  await page.route('**/api/v1/admin/users/**', async (route: Route) => {
    const req = route.request();
    if (req.method() === 'GET') return route.fulfill({ json: list(username ? [{
      id: 13, username, display_name: display, auth_type: 'local', is_active: true, email: '', security_key_count: 0
    }] : []) });
    writes.push(req.method() + ' ' + new URL(req.url()).pathname);
    if (req.method() === 'DELETE') username = '';
    else if (req.postData()) {
      const data = req.postDataJSON();
      username = data.username ?? username;
      display = data.display_name ?? display;
    }
    return route.fulfill({ json: {} });
  });
  await page.goto('/users');
  await page.getByRole('button', { name: /New User/ }).first().click();
  await dialog(page).getByLabel('Username').fill('new-user');
  await dialog(page).getByLabel('Password', { exact: true }).fill('Test-only-123!');
  await save(page);
  const more = page.getByRole('row', { name: /new-user/ }).getByRole('button', { name: 'More actions' });
  await more.click();
  await page.getByRole('menuitem', { name: 'Edit', exact: true }).click();
  await dialog(page).getByLabel('Display Name').fill('User edited');
  await save(page);
  await expect(page.getByText('User edited')).toBeVisible();
  await more.click();
  await page.getByRole('menuitem', { name: 'Reset Password' }).click();
  await dialog(page).getByLabel('New password').fill('Test-only-456!');
  await save(page);
  for (const action of ['Reset MFA', 'Disable', 'Delete User']) {
    await remove(page, 'new-user', action);
    await expect(dialog(page)).toHaveCount(0);
  }
  expect(writes).toEqual(['POST /api/v1/admin/users/', 'PATCH /api/v1/admin/users/13',
    'POST /api/v1/admin/users/13/reset-password', 'POST /api/v1/admin/users/13/mfa/reset',
    'PATCH /api/v1/admin/users/13', 'DELETE /api/v1/admin/users/13']);
});

test('custom roles enforce binding removal before deletion', async ({ page }) => {
  const roles: Record<string, unknown>[] = [];
  const bindings: Record<string, unknown>[] = [];
  await page.route('**/api/v1/roles/**', async route => {
    const req = route.request();
    if (req.method() === 'POST') roles.push({ ...req.postDataJSON(), id: 'role-new', is_builtin: false });
    if (req.method() === 'PATCH') Object.assign(roles[0], req.postDataJSON());
    if (req.method() === 'DELETE') roles.pop();
    await route.fulfill({ json: list(roles) });
  });
  await page.route('**/api/v1/role-bindings/**', async route => {
    const req = route.request();
    if (req.method() === 'POST') bindings.push({ ...req.postDataJSON(), id: 'binding-new' });
    if (req.method() === 'DELETE') bindings.pop();
    return route.fulfill({ json: list(bindings) });
  });
  await page.route('**/api/v1/users/?*', route => route.fulfill({ json: list([{ id: 21, username: 'test-member' }]) }));
  await page.goto('/console/users?tab=roles');
  await page.getByRole('button', { name: 'New Role' }).first().click();
  await dialog(page).getByLabel('Role name').fill('observer');
  await dialog(page).getByLabel('Display Name').fill('Observer');
  for (const name of ['audit:read', 'audits']) {
    const box = dialog(page).getByRole('checkbox', { name, exact: true });
    await box.click();
    await expect(box).toBeChecked();
  }
  await save(page);
  const row = page.getByRole('row', { name: /Observer/ });
  await row.getByRole('button', { name: 'Edit' }).click();
  await dialog(page).getByLabel('Display Name').fill('Observer QA');
  await save(page);
  await expect(row).toContainText('Observer QA');
  expect(roles[0]).toMatchObject({ name: 'observer', permissions: ['audit:read'], menu_permissions: ['audits'] });
  const form = page.locator('main form');
  await form.getByRole('combobox', { name: /User/ }).press('ArrowDown');
  await page.locator('.ant-select-item-option').getByText('test-member').click();
  await expect(form.locator('.ant-select-selection-item', { hasText: 'test-member' })).toBeVisible();
  const picker = form.locator('.ant-select').filter({ has: page.getByRole('combobox', { name: /Role/ }) });
  await picker.locator('.ant-select-selector').click();
  await page.locator('.ant-select-item-option:visible').getByText('Observer QA').click();
  await form.getByRole('button', { name: 'Assign Role' }).click();
  await expect(row.first().getByRole('button', { name: 'Delete' })).toBeDisabled();
  expect(bindings[0]).toMatchObject({ subject_type: 'user', subject_id: '21', role_id: 'role-new', scope_type: 'system' });
  await page.getByRole('button', { name: 'Remove Binding' }).click();
  await dialog(page).getByLabel('Reason').fill('Test complete');
  await dialog(page).getByRole('button', { name: 'Confirm' }).click();
  await row.first().getByRole('button', { name: 'Delete' }).click();
  await dialog(page).getByLabel('Reason').fill('Test complete');
  await dialog(page).getByLabel('Type observer to confirm').fill('observer');
  await dialog(page).getByRole('button', { name: 'Confirm' }).click();
  await expect(row).toHaveCount(0);
  expect(bindings).toHaveLength(0);
  expect(roles).toHaveLength(0);
});

test('six Wave 2A pages fit desktop, tablet and mobile in English', async ({ page }, info) => {
  await page.route('**/api/v1/admin/users/**', r => r.fulfill({ json: list(ADMIN_USER_ROWS.map(u => ({
    ...u, display_name: u.username
  }))) }));
  await page.setViewportSize({ width: 1280, height: 880 });
  await page.getByRole('button', { name: 'Theme' }).click();
  await page.getByText('Dark', { exact: true }).click();
  for (const path of ['/workspace/home', '/workspace/assets', '/console/overview', '/console/assets', '/console/platforms',
    '/console/users?tab=users', '/console/users?tab=groups', '/console/users?tab=roles']) {
    await page.goto(path);
    await expect(page.locator('main h1')).toBeVisible();
    await expect(page.locator('main .ant-skeleton')).toHaveCount(0);
    await expect(page.locator('main')).not.toContainText(/\p{Script=Han}/u);
    for (const width of [1280, 1024, 390]) {
      await page.setViewportSize({ width, height: 880 });
      await expect.poll(() => page.evaluate(() => document.documentElement.scrollWidth)).toBe(width);
      if (width !== 1024) await page.screenshot({ animations: 'disabled',
        path: info.outputPath(path.replace(/\W/g, '-') + '-' + width + '.png') });
    }
  }
});
