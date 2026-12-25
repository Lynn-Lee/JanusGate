import { expect, test, type Locator, type Page, type Route } from '@playwright/test';
import { ADMIN_USER, ADMIN_USER_ROWS, ASSET_FIXTURES, PLATFORM_FIXTURES, expectNoTokenInWebStorage, installApiFixtures } from './fixtures';

const host = { ...ASSET_FIXTURES[0], description: 'Edge', node_id: 'east', labels: [], platform: PLATFORM_FIXTURES[0], is_favorite: true };
const protocol = { id: 'ssh', name: 'SSH', default_port: 22, channel_wired: true, credential_types: ['password'] };
const grant = { id: 'grant-a', subject_id: '1', asset_id: '101', protocol: 'ssh', account_id: 'root',
  action: 'session.connect', status: 'active', expires_at: '2099-12-20T00:00:00Z' };

const list = (items: unknown[]) => ({ items, total: items.length });
const dialog = (page: Page) => page.getByRole('dialog');
async function confirmAudit(page: Page) {
  const modal = dialog(page).filter({ has: page.getByLabel('Reason') });
  await modal.getByLabel('Reason').fill('Role maintenance');
  await modal.getByRole('button', { name: 'Confirm' }).click();
  await expect(modal).toBeHidden();
}
async function save(page: Page, audited = false) {
  await dialog(page).getByRole('button', { name: 'Save', exact: true }).click();
  if (audited) await confirmAudit(page);
  await expect(dialog(page)).toBeHidden();
}

async function contrast(target: Locator) {
  return target.evaluate(element => {
    const over = (color: string, base: number[]) => {
      const channels = color.match(/[\d.]+/g)!.map(Number);
      const alpha = channels[3] ?? 1;
      return base.map((value, i) => channels[i] * alpha + value * (1 - alpha));
    };
    const luminance = (color: number[]) => {
      const [r, g, b] = color.map(c => c / 255)
        .map(c => c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
      return 0.2126 * r + 0.7152 * g + 0.0722 * b;
    };
    const background = (el: Element): number[] => over(getComputedStyle(el).backgroundColor,
      el.parentElement ? background(el.parentElement) : [255, 255, 255]);
    const surface = background(element);
    const bg = luminance(surface);
    const fg = luminance(over(getComputedStyle(element).color, surface));
    return (Math.max(fg, bg) + 0.05) / (Math.min(fg, bg) + 0.05);
  });
}

async function expectTableFits(table: Locator) {
  await expect.poll(() => table.locator('.ant-table-body, .ant-table-content').first().evaluate(box =>
    box.scrollWidth - box.clientWidth)).toBeLessThanOrEqual(1);
  await expect.poll(() => table.locator('thead th').evaluateAll(headers =>
    headers.every(cell => cell.scrollWidth <= cell.clientWidth + 1))).toBe(true);
  await expect.poll(() => table.locator('tbody tr[data-row-key]').first().evaluate(row => {
    const cells = [...row.children].map(cell => cell.getBoundingClientRect());
    return cells.every((cell, i) => !i || cell.left >= cells[i - 1].right - 1);
  })).toBe(true);
}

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

test('home and filtered assets open the connection drawer without storing a ticket', async ({ page }, info) => {
  await page.getByRole('button', { name: 'Theme' }).click();
  await page.getByText('Dark', { exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await page.route('**/assets/101/connectable-accounts', r => r.fulfill({ json: list([
    { account_id: 'root', username: 'root', protocol: 'ssh', verify_status: 'success' }
  ]) }));
  await page.route(/\/workflows\/grants\/active(?:\?include_recent_inactive=true)?$/, r =>
    r.fulfill({ json: list([{ ...grant, max_uses: 3, used_count: 1, remaining_uses: 2 }]) }));
  await page.route('**/sessions/connection-token', r => r.fulfill({ json: { connection_token: 'fixture-connection' } }));
  await page.route('**/sessions/', r => {
    expect(r.request().postDataJSON()).toEqual({ jit_grant_id: 'grant-a', asset_id: '101',
      account_id: 'root', protocol: 'ssh', connection_token: 'fixture-connection' });
    return r.fulfill({ json: { id: 'demo-session', connection_url: 'ssh://example.test' } });
  });
  await expect(page.locator('main h1')).toContainText('Operator');
  await page.getByRole('article').getByRole('button', { name: 'Connect', exact: true }).click();
  await expect(dialog(page).getByText('2 / 3 uses left')).toBeVisible();
  await expect(dialog(page).locator('#session-note')).toHaveCount(0);
  const selected = dialog(page).locator('.ant-radio-button-wrapper-checked').getByText('SSH');
  await expect.poll(() => contrast(selected)).toBeGreaterThanOrEqual(4.5);
  const checked = await contrast(selected);
  await dialog(page).getByRole('button', { name: 'Start Session' }).click();
  await expect(dialog(page).getByText('Session Ready')).toBeVisible();
  await expect(dialog(page).getByText('ssh://example.test')).toBeVisible();
  await expect(dialog(page).getByRole('button', { name: 'Open Web Terminal' })).toBeEnabled();
  const go = dialog(page).getByRole('button', { name: 'Go to My Sessions' });
  await go.hover();
  await go.evaluate(async el => { await Promise.all(el.getAnimations().map(a => a.finished)); });
  const hover = await contrast(go);
  expect(hover).toBeGreaterThanOrEqual(4.5);
  await info.attach('dark-contrast', { body: JSON.stringify({ checked, hover }), contentType: 'application/json' });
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

for (const theme of ['light', 'dark']) {
  for (const locale of ['zh-CN', 'en-US']) {
    test('grant badge contrast and request notices ' + theme + ' ' + locale, async ({ page }) => {
      const zh = locale === 'zh-CN';
      await page.getByRole('button', { name: 'Theme' }).click();
      await page.getByText(theme === 'dark' ? 'Dark' : 'Light', { exact: true }).click();
      if (zh) await page.getByRole('button', { name: 'Language' }).click();
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
      await expect(page.locator('html')).toHaveAttribute('lang', locale);
      await page.route('**/assets/101/connectable-accounts', r => r.fulfill({ json: list([
        { account_id: 'root', username: 'root', protocol: 'ssh', verify_status: 'success' }
      ]) }));
      for (const [label, limits, tone] of [
        [zh ? '单次授权' : 'Single-use', { max_uses: 1, remaining_uses: 1 }, 'info'],
        [zh ? '最后 1 次' : 'Last use', { max_uses: 3, remaining_uses: 1 }, 'warning'],
        [zh ? '已耗尽' : 'Exhausted', { status: 'used', max_uses: 3, remaining_uses: 0 }, 'danger'],
        [zh ? '已过期' : 'Expired', { status: 'expired', expires_at: '2025-01-01T00:00:00Z' }, 'neutral']
      ] as const) {
        await page.reload();
        await page.route('**/workflows/grants/active?include_recent_inactive=true', r =>
          r.fulfill({ json: list([{ ...grant, ...limits }]) }), { times: 1 });
        await page.getByRole('article').getByRole('button', { name: zh ? '连接' : 'Connect', exact: true }).click();
        const inactive = tone === 'danger' || tone === 'neutral';
        const card = dialog(page).locator(inactive ? '.jg-w2-grant-notice' : '.jg-w2-allowed');
        const badge = card.locator('.jg-status');
        await expect(badge).toHaveText(label);
        await expect(badge).toBeVisible();
        expect(await contrast(badge), label).toBeGreaterThanOrEqual(4.5);
        await expect(card).toHaveAttribute('data-tone', tone);
        if (inactive) {
          expect(await contrast(card), label + ' notice').toBeGreaterThanOrEqual(4.5);
          await expect(dialog(page).locator('.jg-w2-grant-notice + .jg-w2-request #access-reason')).toBeVisible();
        } else {
          await expect(card.locator('.jg-mono')).toHaveCSS('font-variant-numeric', /tabular-nums/);
          await expect(badge).toHaveAttribute('data-tone', tone);
        }
      }
    });
  }
}

test('mobile KPI failures keep text readable and combine alert retries', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: 'Language' }).click();
  const id = 'request-0123456789abcdef0123456789abcdef';
  let feeds = 0;
  let resume!: () => void;
  const loading = new Promise<void>(resolve => { resume = resolve; });
  await page.route(/\/api\/v1\/(audits\/|workflows\/requests|asset-nodes\/ungrouped-assets)/, async route => {
    if (route.request().url().includes('/events?') && ++feeds > 2) await loading;
    return route.fulfill({ status: 500, json: { message: 'Internal Server Error', request_id: id } });
  });
  await page.goto('/console/overview');
  const errors = page.locator('.jg-kpis .ant-alert');
  await expect(errors).toHaveCount(4);
  for (const alert of await errors.all()) {
    await expect(alert).toContainText(id);
    await expect(alert.getByRole('button', { name: /重\s*试/ })).toBeVisible();
    expect(await alert.locator('.ant-alert-content').evaluate(el => el.clientWidth)).toBeGreaterThan(180);
    expect(await alert.evaluate(el => el.clientHeight)).toBeLessThan(240);
  }
  const alerts = page.locator('main .ant-card').filter({ hasText: '最新高危审计告警' });
  await expect(alerts.getByRole('alert')).toHaveCount(1);
  await expect.poll(() => feeds).toBe(2);
  await alerts.getByRole('button', { name: /重\s*试/ }).click();
  await expect.poll(() => feeds).toBe(4);
  await expect(alerts.locator('.jg-skeleton-table')).toBeVisible();
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  resume();
  await expect(alerts.getByRole('alert')).toHaveCount(1);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
  await page.evaluate(() => window.scrollTo(0, 0));
  await page.screenshot({ fullPage: true, animations: 'disabled', path: info.outputPath('mobile-errors.png') });
});

test('visible session status, activity and localized review links', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole('button', { name: 'Language' }).click();
  const now = new Date().toISOString();
  await page.route('**/audits/online-sessions', r => r.fulfill({ json: list([{ ...grant,
    client_ip: '192.168.128.101', updated_at: now }]) }));
  await page.route('**/workflows/requests', r => r.fulfill({ json: list([{ ...grant, status: 'pending',
    requested_ttl_seconds: 7200, requester_id: '1', requester_username: 'operator', created_at: now, reason: '维护' }]) }));
  await page.goto('/console/overview');
  await expect(page.getByText('SSH · 120 分钟')).toBeVisible();
  await expect(page.getByRole('link', { name: '去审批' })).toHaveAttribute('href', '/console/approvals?requestId=' + grant.id);
  const table = page.locator('.jg-overview-columns .jg-table');
  await expect(table.getByText('进行中')).toBeVisible();
  await expectTableFits(table);
  await expect(table.locator('tbody time')).toBeVisible();
  await page.screenshot({ animations: 'disabled', path: info.outputPath('overview.png') });
  await page.goto('/workspace/home');
  await expect(page.locator('.jg-brief').getByRole('link', { name: '查看', exact: true })).toHaveAttribute('href', '/workspace/requests?requestId=' + grant.id);
});

test('asset tables expose metadata without overlapping actions at desktop and tablet sizes', async ({ page }, info) => {
  const tag = { id: 7, name: 'tier-1', asset_ids: [host.id] };
  const item = { ...host, name: 'k8s-payments-cluster', labels: [tag], zone_id: 1 };
  await page.route('**/api/v1/assets/?*', r => r.fulfill({ json: [item] }));
  await page.route('**/api/v1/admin/assets/**', r => r.fulfill({ json: r.request().url().endsWith('/101') ? item : list([item]) }));
  await page.route('**/governance/labels/', r => r.fulfill({ json: list([tag]) }));
  await page.route('**/zones/', r => r.fulfill({ json: list([{ id: 1, name: 'DMZ' }]) }));
  for (const area of ['workspace', 'console']) {
    await page.goto('/' + area + '/assets');
    const table = page.locator('main .jg-table');
    const row = table.getByRole('row', { name: /k8s-payments/ });
    for (const width of [1440, 1024]) {
      await page.setViewportSize({ width, height: 900 });
      await expect(row.getByText('tier-1')).toBeVisible();
      await expect(row.locator('.jg-status')).toBeVisible();
      if (area === 'console') await expect(row.getByText('DMZ')).toBeVisible();
      await expectTableFits(table);
      await page.screenshot({ animations: 'disabled', path: info.outputPath(area + width + '.png') });
    }
  }
  await expect(page.locator('main .ant-btn-primary')).toHaveCount(1);
  await page.setViewportSize({ width: 390, height: 844 });
  const row = page.getByRole('row', { name: /k8s-payments/ });
  await expect(row.getByRole('button', { name: 'Asset Details' })).toHaveCount(0);
  await expect(row.getByTestId('datatable-mobile-card')).toBeVisible();
  const edit = row.getByRole('button', { name: 'Edit' });
  expect((await edit.boundingBox())!.height).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(390);
  await page.screenshot({ animations: 'disabled', path: info.outputPath('mobile-assets.png') });
  await row.getByRole('button', { name: item.name }).click();
  await expect(dialog(page).getByText('Host', { exact: true })).toBeVisible();
  await expect(dialog(page).getByText('Not configured', { exact: true })).toBeVisible();
  await expect(dialog(page).getByText('SSH', { exact: true })).toBeVisible();
  await expect(dialog(page).getByText('Folder', { exact: true })).toBeVisible();
  await page.keyboard.press('Escape');
  await page.getByRole('button', { name: 'Language' }).click();
  await page.setViewportSize({ width: 1440, height: 900 });
  await expect(page.getByText('资产目录', { exact: true })).toBeVisible();
  await expect(page.getByRole('columnheader', { name: '所属目录' })).toBeVisible();
  await row.getByRole('button', { name: item.name }).click();
  await expect(dialog(page).getByText('主机', { exact: true })).toBeVisible();
  await expect(dialog(page).getByText('未配置', { exact: true })).toBeVisible();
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
  const reasons: (string | undefined)[] = [];
  await page.route('**/api/v1/admin/users/**', async (route: Route) => {
    const req = route.request();
    if (req.method() === 'GET') return route.fulfill({ json: list(username ? [{
      id: 13, username, display_name: display, auth_type: 'local', is_active: true, email: '', security_key_count: 0
    }] : []) });
    writes.push(req.method() + ' ' + new URL(req.url()).pathname);
    reasons.push(req.headers().reason);
    if (req.method() === 'DELETE') username = '';
    else if (req.postData()) {
      const data = req.postDataJSON();
      if (req.url().endsWith('/reset-password')) expect(Object.keys(data)).toEqual(['new_password']);
      if (data.display_name === 'User edited') expect(data).not.toHaveProperty('is_active');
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
  await page.getByRole('row', { name: /new-user/ }).getByRole('button', { name: 'Edit', exact: true }).click();
  await dialog(page).getByLabel('Display Name').fill('User edited');
  await save(page);
  await expect(page.getByText('User edited')).toBeVisible();
  await more.click();
  await page.getByRole('menuitem', { name: 'Reset Password' }).click();
  await dialog(page).getByLabel('New password').fill('Test-only-456!');
  await dialog(page).getByLabel('Reason').fill('   ');
  await dialog(page).getByRole('button', { name: 'Save', exact: true }).click();
  await expect(dialog(page).locator('.ant-form-item-explain-error').first()).toBeVisible();
  await dialog(page).getByLabel('Reason').fill(' 密码恢复 ');
  await save(page);
  for (const action of ['Reset MFA', 'Disable', 'Delete User']) {
    await remove(page, 'new-user', action);
    await expect(dialog(page)).toHaveCount(0);
  }
  expect(reasons).toEqual([undefined, undefined, encodeURIComponent('密码恢复'), 'Decommission', 'Decommission', 'Decommission']);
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
  for (const name of ['audit:read', 'Audit Logs']) {
    const box = dialog(page).getByRole('checkbox', { name, exact: true });
    await box.click();
    await expect(box).toBeChecked();
  }
  await save(page, true);
  const row = page.getByRole('row', { name: /Observer/ });
  await row.getByRole('button', { name: 'Edit' }).click();
  await dialog(page).getByLabel('Display Name').fill('Observer QA');
  await save(page, true);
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
  await confirmAudit(page);
  await expect(row.first().getByRole('button', { name: 'Delete' })).toBeDisabled();
  await expect(page.getByRole('row', { name: /test-member/ })).toContainText('Observer QA');
  const reason = page.getByText('Remove all role bindings before deleting this role');
  await row.first().getByRole('button', { name: 'Delete' }).hover({ force: true });
  await expect(reason).toBeVisible();
  await row.first().getByRole('button', { name: 'Edit' }).hover();
  await expect(reason).toBeHidden();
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

test('asset search retries in place with an opaque pager on mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  let requests = 0;
  await page.route('**/api/v1/asset-nodes/ungrouped-assets?*', route => ++requests === 1
    ? route.fulfill({ status: 500, json: { detail: 'boom' } })
    : route.fulfill({ json: { items: [host], total: 26 } }));
  await page.goto('/console/accounts');
  await page.getByRole('button', { name: 'Create Account' }).click();
  await dialog(page).locator('#asset_id').click();
  const popup = page.locator('.jg-asset-select-popup');
  await expect(popup).toContainText('Could not load assets');
  await popup.getByRole('button', { name: 'Retry' }).click();
  const footer = popup.locator('.jg-asset-select-footer');
  await expect(footer).toBeVisible();
  await expect(footer).toHaveCSS('background-color', /^rgb\(/);
  await expect(footer).toHaveCSS('border-top-style', 'solid');
  await expect.poll(() => footer.evaluate(el => {
    const rect = el.getBoundingClientRect();
    return rect.right <= innerWidth && el.contains(document.elementFromPoint(rect.left + 5, rect.bottom - 4));
  })).toBe(true);
});

test('account creation keeps local private key files in the browser until submit', async ({ page }, info) => {
  await page.route('**/accounts/vault-capabilities', r => r.fulfill({
    json: { vault_provider: 'local', supports_inline_secret: true }
  }));
  let writes = 0;
  await page.route('**/api/v1/accounts/', r => {
    if (r.request().method() === 'POST') writes++;
    return r.fulfill({ json: list([]) });
  });
  await page.goto('/console/accounts');
  await page.getByRole('button', { name: 'Create Account' }).click();
  await expect(dialog(page).locator('#password')).toHaveAttribute('autocomplete', 'new-password');
  await dialog(page).locator('.ant-select').filter({ has: page.locator('#credential_type') }).click();
  await page.locator('.ant-select-item-option').filter({ hasText: 'Private key' }).click();
  const picker = dialog(page).locator('input[type=file]');
  await expect(picker).toHaveCSS('display', 'none');
  await expect(picker).toBeHidden();
  const upload = dialog(page).getByRole('button', { name: 'Load from file' });
  const chooser = page.waitForEvent('filechooser');
  await upload.click();
  await (await chooser).setFiles({ name: 'large.pem', mimeType: 'text/plain', buffer: Buffer.alloc(65537) });
  await expect(dialog(page).getByText('Private key file must not exceed 64 KB')).toBeVisible();
  const keyboardChooser = page.waitForEvent('filechooser');
  await upload.press('Enter');
  await (await keyboardChooser).setFiles({ name: 'sample.pem', mimeType: 'text/plain',
    buffer: Buffer.from('-----BEGIN PRIVATE KEY-----\r\nYWJj\r\n-----END PRIVATE KEY-----') });
  await expect(dialog(page).getByText(/Valid private key detected/)).toBeVisible();
  await expect(dialog(page).locator('#passphrase')).toHaveAttribute('autocomplete', 'new-password');
  await dialog(page).getByText('External Vault reference ID').click();
  await expect(dialog(page).locator('#private_key')).toHaveCount(0);
  await expect(dialog(page).locator('#secret_id')).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => dialog(page).evaluate(el => {
    const rect = el.getBoundingClientRect();
    const body = el.querySelector('.ant-drawer-body')!;
    return rect.left >= 0 && rect.right <= innerWidth && body.scrollWidth <= body.clientWidth;
  })).toBe(true);
  await page.screenshot({ path: info.outputPath('account-390.png'), animations: 'disabled' });
  expect(writes).toBe(0);
});
