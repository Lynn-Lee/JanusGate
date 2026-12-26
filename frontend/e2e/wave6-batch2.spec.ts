import { expect, test, type Page } from '@playwright/test';
import { ASSET_FIXTURES } from './fixtures';
import { setWave6Preferences, wave6Fixtures } from './wave6-fixtures';

const sessions = Array.from({ length: 8 }, (_, i) => ({
  id: 's' + (i + 1), asset_name: 'edge-' + (i + 1), asset_id: String(101 + i), account_id: 'ops',
  subject_id: '1', protocol: 'ssh', status: 'active', created_at: '2026-12-19T00:00:00Z',
  grant_expires_at: new Date(Date.now() + 600_000).toISOString()
}));

test.beforeEach(async ({ page }) => {
  const state = await wave6Fixtures(page);
  state.loggedIn = true;
  await setWave6Preferences(page, 'light', 'en-US');
  await page.setViewportSize({ width: 1440, height: 900 });
});

const onboarding = '/api/v1/console/onboarding/status';

test('server checklist saves dismissal and reset with PATCH', async ({ page }) => {
  await page.goto('/console/overview');
  const card = page.getByTestId('onboarding-checklist-card');
  await expect(card).toContainText('1 / 4');
  await expect(card.getByRole('checkbox')).toHaveCount(0);
  for (const dismissed of [true, false]) {
    const response = page.waitForResponse(r => new URL(r.url()).pathname === onboarding && r.request().method() === 'PATCH');
    if (dismissed) {
      await page.getByTestId('onboarding-dismiss-btn').click();
      await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click();
    } else {
      await page.getByRole('button', { name: 'Reset onboarding guide' }).click();
    }
    const saved = await response;
    expect(saved.request().postDataJSON()).toEqual({ dismissed });
    expect(await saved.json()).toMatchObject({ dismissed, has_permission_or_acl: false });
    if (dismissed) {
      await expect(card).toHaveCount(0);
      await page.goto('/workspace/profile');
    } else {
      await expect(page.locator('.ant-message')).toContainText('Onboarding guide reset');
      await page.goto('/console/overview');
      await expect(card).toContainText('1 / 4');
    }
  }
});

test('checklist probes, deep links, collapse, dismiss and reset', async ({ page }) => {
  await page.route('**' + onboarding, route => route.fulfill({ status: 404, json: {} }));
  await page.route('**/admin/assets/?limit=1', route => route.fulfill({ json: { total: 0, items: [] } }));
  await page.route('**/v1/assets/?active=true&limit=1', route => route.fulfill({ json: [] }));
  await page.goto('/workspace/home');
  await page.locator('a[href="/console/overview#onboarding"]').click();
  const card = page.getByTestId('onboarding-checklist-card');
  await expect(card).toContainText('0 / 4');
  await card.screenshot({ path: test.info().outputPath('guide.png') });
  await page.getByTestId('onboarding-step-asset').click();
  await expect(page).toHaveURL(/console\/assets\?action=create/);
  await page.goto('/console/overview');
  await page.getByRole('checkbox', { name: 'Configured' }).check();
  await page.getByTestId('onboarding-toggle-collapse').click();
  await page.reload();
  await expect(card).toContainText('1 / 4');
  await expect(page.getByTestId('onboarding-step-grant')).toHaveCount(0);
  await page.getByTestId('onboarding-dismiss-btn').click();
  await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click();
  await expect(card).toHaveCount(0);
  await page.reload();
  await expect(page.locator('.jg-kpis')).toBeVisible();
  await expect(card).toHaveCount(0);
  await page.goto('/workspace/profile');
  await page.getByRole('button', { name: 'Reset onboarding guide' }).click();
  await expect(page.locator('.ant-message')).toContainText('Onboarding guide reset');
  await page.goto('/console/overview');
  await expect(card).toContainText('0 / 4');
});

test('mobile guide and bulk confirmation require an explicit DELETE for ten assets', async ({ page }) => {
  const items = Array.from({ length: 10 }, (_, i) => ({ ...ASSET_FIXTURES[0], labels: [], node_id: null, platform: null, id: i + 1, name: 'asset-' + i }));
  await page.route('**/admin/assets/**', r => r.fulfill({ json: { items, total: items.length } }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/console/overview');
  await expect(page.getByTestId('onboarding-step-asset')).toHaveAttribute('data-done', 'true');
  await page.screenshot({ path: test.info().outputPath('guide-mobile.png') });
  await page.goto('/console/assets');
  await page.locator('tbody tr[data-row-key] input[type=checkbox]').first().check();
  await expect(page.getByTestId('batch-action-bar')).toBeVisible();
  const first = page.locator('tr[data-row-key="1"]');
  const name = (await first.locator('.jg-entity').boundingBox())!;
  expect((await first.locator('.jg-mono').boundingBox())!.y).toBeGreaterThanOrEqual(name.y + name.height);
  await page.screenshot({ path: test.info().outputPath('batch-mobile.png') });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.getByRole('checkbox', { name: 'Select all' }).check();
  await page.getByTestId('batch-action-delete').click();
  const dialog = page.getByRole('dialog');
  await dialog.locator('textarea').fill('retire');
  const submit = dialog.getByRole('button', { name: 'Confirm' });
  await expect(submit).toBeDisabled();
  await dialog.locator('input').fill('DELETE');
  await expect(submit).toBeEnabled();
  await submit.focus();
  await page.keyboard.press('Control+k');
  await expect(page.getByTestId('command-palette-input')).toHaveCount(0);
});

async function confirmBatch(page: Page, action: string) {
  for (const index of [0, 1]) await page.locator('tbody tr[data-row-key] input[type=checkbox]').nth(index).check();
  await expect(page.getByTestId('batch-action-bar')).toContainText('2 selected');
  if (action === 'approve') {
    await page.getByTestId('batch-action-bar').getByText('1800', { exact: true }).click();
    await page.locator('.ant-select-item-option-content').filter({ hasText: /^3600$/ }).click();
  }
  if (action === 'move') {
    await expect(page.getByTestId('batch-action-move')).toBeDisabled();
    await page.getByTestId('batch-action-bar').getByRole('combobox').click();
    await page.locator('.ant-select-item-option-content').filter({ hasText: 'Production' }).click();
  }
  await page.getByTestId('batch-action-' + action).click();
  const dialog = page.getByRole('dialog');
  const submit = dialog.getByRole('button', { name: 'Confirm' });
  await expect(submit).toBeDisabled();
  await dialog.locator('textarea').fill(' audit reason ');
  await submit.click();
}

test('bulk move and connection tests reuse audited per-asset calls', async ({ page }) => {
  await page.route('**/v1/asset-nodes/', r => r.fulfill({ json: { items: [
    { id: 'root', name: 'Root', is_root: true, parent_id: null, ancestor_ids: [] },
    { id: 'prod', name: 'Production', is_root: false, parent_id: 'root', ancestor_ids: ['root'] }
  ] } }));
  const moves: number[] = [];
  const tests: string[] = [];
  await page.route('**/asset-nodes/prod/assets', r => {
    expect(decodeURIComponent(r.request().headers().reason)).toBe('audit reason');
    moves.push(r.request().postDataJSON().asset_id);
    return r.fulfill({ status: 204 });
  });
  await page.route('**/assets/test-connection?asset_id=*', r => {
    expect(decodeURIComponent(r.request().headers().reason)).toBe('audit reason');
    tests.push(new URL(r.request().url()).searchParams.get('asset_id')!);
    return r.fulfill({ json: { reachable: true } });
  });
  await page.goto('/console/assets');
  await confirmBatch(page, 'test');
  await expect(page.getByTestId('batch-action-bar')).toHaveCount(0);
  expect(tests.sort()).toEqual(['101', '102']);
  await confirmBatch(page, 'move');
  await expect(page.getByTestId('batch-action-bar')).toHaveCount(0);
  expect(moves.sort()).toEqual([101, 102]);
});

test('inventory keeps addresses and folders on one line and reports individual delete failures', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.route('**/admin/assets/batch-delete', r => r.fulfill({ json: {
    total: 2, succeeded_count: 1, failed_count: 1, results: [
      { id: 101, ok: true, status: 'deleted', error: null },
      { id: 102, ok: false, status: 'failed', error: 'ASSET_IN_USE' }
    ]
  } }));
  await page.goto('/console/assets');
  const row = page.locator('tr[data-row-key="101"]');
  await expect(row.locator('.jg-mono')).toHaveCSS('white-space', 'nowrap');
  const port = row.getByText(':22', { exact: true });
  await expect(port).toBeVisible();
  const cell = (await row.locator('.jg-mono').boundingBox())!;
  const suffix = (await port.boundingBox())!;
  expect(suffix.x + suffix.width).toBeLessThanOrEqual(cell.x + cell.width);
  await expect(row.getByText('Ungrouped')).toHaveCSS('white-space', 'nowrap');
  await page.screenshot({ path: test.info().outputPath('inventory-1280.png') });
  await confirmBatch(page, 'delete');
  await expect(page.locator('.jg-batch-results')).toContainText('102 · ASSET_IN_USE');
  await expect(page.getByTestId('batch-action-bar')).toContainText('1 selected');
  await expect(page.locator('tr[data-row-key="102"] input[type=checkbox]')).toBeChecked();
});

test('batch delete sends the reason to each fallback and retains only failures', async ({ page }) => {
  const headers: string[] = [];
  await page.route('**/admin/assets/batch-delete', r => r.fulfill({ status: 404, json: {} }));
  await page.route(/\/api\/v1\/assets\/10[12]$/, r => {
    headers.push(decodeURIComponent(r.request().headers().reason));
    return r.request().url().endsWith('102') ?
      r.fulfill({ status: 409, json: { message: 'busy', request_id: 'failure-id' } }) : r.fulfill({ status: 204 });
  });
  await page.goto('/console/assets');
  await confirmBatch(page, 'delete');
  await expect(page.locator('.jg-batch-results')).toContainText('failure-id');
  expect(headers).toEqual(['audit reason', 'audit reason']);
  await expect(page.getByTestId('batch-action-bar')).toContainText('1 selected');
  await expect(page.locator('tbody tr[data-row-key] input:checked')).toHaveCount(1);
});

test('session selection spans local pages, respects the cap and prunes filtered rows', async ({ page }) => {
  const items = Array.from({ length: 101 }, (_, i) => ({ ...sessions[0], id: 's' + i, asset_name: 'server-' + i }));
  await page.route('**/audits/online-sessions', r => r.fulfill({ json: { items, total: items.length } }));
  await page.goto('/console/sessions?size=100');
  const all = page.getByRole('checkbox', { name: 'Select all' });
  const bar = page.getByTestId('batch-action-bar');
  await all.check();
  await expect(bar).toContainText('100 selected');
  await expect(page.getByTestId('batch-action-terminate')).toBeEnabled();
  await page.locator('.ant-pagination-item-2').click();
  await all.check();
  await expect(bar).toContainText('101 selected');
  await expect(bar.getByRole('alert')).toContainText('100');
  await expect(page.getByTestId('batch-action-terminate')).toBeDisabled();
  const search = page.locator('.jg-table-tools input.ant-input');
  await search.fill('server-100');
  await expect(bar).toContainText('1 selected');
  await search.clear();
  await expect(page.locator('tbody tr[data-row-key]')).toHaveCount(100);
  await expect(bar).toContainText('1 selected');
  await page.getByRole('tab').last().click();
  await expect(bar).toHaveCount(0);
  await page.getByRole('tab').first().click();
  await expect(page.locator('tbody tr[data-row-key]')).toHaveCount(100);
  await expect(bar).toHaveCount(0);
});

for (const action of ['terminate', 'approve', 'reject']) {
  test('audited ' + action + ' uses the batch endpoint', async ({ page }) => {
    const monitor = action === 'terminate';
    const items = sessions.slice(0, 2).map(row => monitor ? row : { ...row, status: 'pending', can_decide: true,
      requester_id: '2', requester_username: 'ops', action: 'session.connect', requested_ttl_seconds: 600, reason: 'test' });
    await page.route(monitor ? '**/audits/online-sessions' : '**/workflows/requests',
      r => r.fulfill({ json: { items, total: 2 } }));
    const endpoint = monitor ? '/admin/sessions/batch-close' : '/workflows/requests/batch-decision';
    const status = monitor ? 'closed' : action === 'approve' ? 'approved' : 'rejected';
    await page.route('**' + endpoint, r => r.fulfill({ json: { total: 2, succeeded_count: 2, failed_count: 0,
      results: items.map(({ id }) => ({ id, ok: true, status, error: null })) } }));
    await page.goto(monitor ? '/console/sessions' : '/console/approvals');
    const request = page.waitForRequest('**' + endpoint);
    await confirmBatch(page, action);
    expect((await request).postDataJSON()).toEqual({ ids: ['s1', 's2'], reason: 'audit reason',
      ...(monitor ? {} : { decision: action }), ...(action === 'approve' ? { grant_ttl_seconds: 3600 } : {}) });
    await expect(page.getByTestId('batch-action-bar')).toHaveCount(0);
  });
}

test('palette shortcuts, debounce, keyboard and mobile trigger', async ({ page }) => {
  const queries: string[] = [];
  await page.route('**/assets/?q=*&limit=8', route => {
    queries.push(new URL(route.request().url()).searchParams.get('q')!);
    return route.fulfill({ json: [{ name: 'prod-01', address: 'db', port: 22, id: 1 }] });
  });
  await page.goto('/workspace/home');
  const trigger = page.getByTestId('topbar-command-trigger');
  await expect(trigger).toContainText(/Ctrl K|⌘K/);
  await page.keyboard.press('Control+k');
  const input = page.getByTestId('command-palette-input');
  await expect(input).toBeFocused();
  await expect(page.locator('.ant-modal[role="dialog"]')).toHaveAccessibleName('Search assets and commands');
  await input.pressSequentially('prod');
  await expect(page.getByRole('option', { name: /prod-01/ })).toBeVisible();
  expect(queries).toEqual(['prod']);
  await input.press('ArrowDown');
  await input.press('Enter');
  await expect(page).toHaveURL(/workspace\/assets\?q=prod-01/);
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(trigger).toHaveCSS('height', '44px');
  await expect(trigger).toHaveCSS('width', '44px');
  await trigger.click();
  await expect(input).toBeFocused();
  await page.screenshot({ path: test.info().outputPath('palette.png') });
  await input.press('Escape');
  await expect(input).toBeHidden();
  await expect(trigger).toBeFocused();
});

test('new terminal connection uses the asset drawer and stays in the workspace', async ({ page }) => {
  await page.route('**/assets/101', r => r.fulfill({ json: { ...ASSET_FIXTURES[0], access_mode: 'permanent' } }));
  await page.route('**/assets/101/connectable-accounts', r => r.fulfill({ json: {
    items: [{ username: 'root', protocol: 'ssh', account_id: 'ops', access_mode: 'permanent' }]
  } }));
  await page.route('**/sessions/connection-token', r => r.fulfill({ json: { connection_token: 'fixture' } }));
  await page.route('**/sessions/', r => r.fulfill({ json: r.request().method() === 'POST' ? sessions[1] : { items: [] } }));
  await page.route('**/sessions/s2', r => r.fulfill({ json: sessions[1] }));
  await page.route('**/sessions/s2/ws-ticket', r => r.fulfill({ json: { ws_ticket: 'fixture' } }));
  await page.goto('/connect/s1');
  await page.getByTestId('terminal-tab-add').click();
  await page.getByRole('dialog').getByRole('combobox').click();
  await page.locator('.ant-select-item-option-content').filter({ hasText: 'e2e-bastion-01' }).click();
  await page.getByRole('button', { name: 'Start Session' }).click();
  await expect(page.getByTestId('terminal-tab-s2')).toHaveAttribute('aria-selected', 'true');
  await expect(page.getByTestId('terminal-sftp-btn')).toBeEnabled();
  expect(page.context().pages()).toHaveLength(1);
  await page.getByRole('button', { name: 'Close tab edge-2' }).click();
  await expect(page.getByTestId('terminal-tab-bar')).toBeHidden();
  await expect(page.locator('.jg-term-bar')).toContainText('edge');
});

test('failed split tab shows a centered error indicator and closes cleanly', async ({ page }) => {
  await page.route('**/api/v1/sessions/', r => r.fulfill({ json: { items: sessions } }));
  await page.route('**/sessions/s2/ws-ticket', r => r.fulfill({ status: 403, json: {} }));
  await page.goto('/connect/s1');
  await page.getByTestId('terminal-split-toggle').click();
  await page.getByTestId('terminal-tab-add').click();
  await page.getByRole('button', { name: /edge-2/ }).click();
  const dot = page.getByTestId('terminal-tab-s2').locator('.jg-tab-dot[data-state=unauthorized]');
  await expect(dot).toHaveCSS('width', '12px');
  await expect(dot).toHaveCSS('height', '12px');
  await expect(dot).toHaveCSS('place-items', 'center');
  await page.getByRole('button', { name: 'Close tab edge-2' }).click();
  await expect(page.getByTestId('terminal-pane-1')).toHaveCount(0);
  await expect(page.getByTestId('terminal-pane-0')).toHaveAttribute('data-active', 'true');
});

test('terminal preserves sockets, focused toolbar and split layout across resize', async ({ page }) => {
  let tickets = 0;
  await page.routeWebSocket(/terminal\/ws/, socket => socket.onMessage(raw => {
    if (String(raw).includes('"type":"auth"')) socket.send(JSON.stringify({ type: 'idle_warning', remaining_seconds: 100 }));
  }));
  await page.route('**/api/v1/sessions/s1', r => r.fulfill({ json: sessions[0] }));
  await page.route('**/api/v1/sessions/', r => r.fulfill({ json: { items: sessions } }));
  await page.route('**/sessions/*/ws-ticket', r => {
    tickets++;
    return r.fulfill({ json: { ws_ticket: 'fixture', terminal_mode: 'raw_pty' } });
  });
  await page.goto('/connect/s1');
  const bar = page.locator('.jg-term-bar');
  const tabs = page.getByTestId('terminal-tab-bar');
  const add = page.getByTestId('terminal-tab-add');
  const toggle = page.getByTestId('terminal-split-toggle');
  await expect(bar).toHaveCSS('height', '44px');
  await expect(tabs).toHaveCount(0);
  await add.click();
  await page.getByRole('button', { name: /edge-2/ }).click();
  await expect(tabs).toHaveCSS('height', '36px');
  await expect(bar).toContainText('edge-2');
  await page.getByTestId('terminal-tab-s1').click();
  await expect(bar).toContainText('edge-1');
  await toggle.click();
  const right = page.getByTestId('terminal-pane-1');
  const left = page.getByTestId('terminal-pane-0');
  expect((await right.boundingBox())!.x).toBeGreaterThan((await left.boundingBox())!.x);
  const divider = page.getByRole('separator');
  const box = (await divider.boundingBox())!;
  await page.mouse.move(box.x + 2, box.y + 100);
  await page.mouse.down();
  await page.mouse.move(100, box.y + 100);
  await page.mouse.up();
  expect((await left.boundingBox())!.width).toBeCloseTo(360, -1);
  const alert = page.getByTestId('idle-timeout-banner');
  await expect(alert).toContainText(/Idle timeout in \d+s/);
  expect(await alert.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  await right.locator('.jg-terminal').click();
  await expect(right).toHaveAttribute('data-active', 'true');
  await expect(bar).toContainText('edge-2');
  await toggle.click();
  expect((await right.boundingBox())!.y).toBeGreaterThan((await left.boundingBox())!.y);
  await expect.poll(() => tickets).toBe(2);
  for (const width of [1440, 390]) {
    await page.setViewportSize({ width, height: 844 });
    await expect(bar).toHaveCSS('height', '44px');
    await expect(page.getByTestId('grant-countdown-pill')).toHaveCSS('height', '22px');
    expect(await bar.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight)).toBe(true);
    await expect(alert).toBeVisible();
    expect(await alert.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
  }
  await expect(toggle).toBeHidden();
  await expect(right).toHaveCount(0);
  await expect(page.locator('.jg-terminal:visible')).toHaveCount(1);
  await expect(page.locator('.jg-terminal')).toHaveCount(2);
  await page.screenshot({ path: test.info().outputPath('terminal-mobile.png') });
  await page.getByTestId('terminal-tab-s1').click();
  await expect(bar).toContainText('edge-1');
  expect(tickets).toBe(2);
});
