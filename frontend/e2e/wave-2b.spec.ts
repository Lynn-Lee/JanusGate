import { test, expect, type Page } from '@playwright/test';
import { ADMIN_USER, installApiFixtures } from './fixtures';

test.use({ locale: 'en-US' });
const session = {
  id: 's1',
  asset_id: '101',
  asset_name: 'prod-01',
  protocol: 'ssh',
  subject_id: '1',
  account_id: 'ops',
  status: 'active',
  created_at: '2026-12-19T00:00:00Z',
  recording_ids: [1]
};
async function fit(page: Page) {
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(page.viewportSize()!.width);
  await expect(page.locator('main')).not.toContainText(/\p{Script=Han}/u);
}
test.beforeEach(async ({ page }) => {
  const state = await installApiFixtures(page, { ...ADMIN_USER, display_name: 'Admin' });
  state.loggedIn = true;

  await page.route('**/api/v1/sessions/s1', (r) => r.fulfill({ json: session }));
});

test('terminal uses a ticket, measures RTT and guards paste', async ({ page }) => {
  await page.route('**/sessions/s1/ws-ticket', (r) => r.fulfill({ json: { session_id: 's1', ws_ticket: 'opaque-one' } }));
  const input: string[] = [];
  await page.routeWebSocket(/terminal\/ws/, (socket) => {
    expect(new URL(socket.url()).searchParams.get('ticket')).toBe('opaque-one');
    socket.onMessage((raw) => {
      const frame = JSON.parse(String(raw));
      if (frame.type === 'ping') socket.send(JSON.stringify({ type: 'pong', ts: frame.ts }));
      if (frame.type === 'input') input.push(frame.data);
    });
  });
  await page.goto('/connect/s1');
  await expect(page.locator('[data-rtt]')).toHaveText(/ms/);
  await expect(page.locator('.jg-term-bar')).toHaveCSS('height', '44px');
  await expect(page.locator('.jg-shell')).toHaveCount(0);
  await page.locator('.jg-terminal').evaluate((el) => {
    const clipboardData = new DataTransfer();
    clipboardData.setData('text/plain', 'first\nsecond');
    el.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
  });
  await expect(page.getByRole('dialog')).toBeVisible();
  expect(input).toHaveLength(0);
  await page.getByRole('button', { name: 'Paste as Single Line' }).click();
  await expect.poll(() => input).toContain('first second');
  await page.getByRole('button', { name: 'Search terminal output' }).click();
  await page.keyboard.press('Escape');
  await expect(page.locator('.xterm-helper-textarea')).toBeFocused();
  await page.setViewportSize({ width: 390, height: 844 });
  await fit(page);
  await page.screenshot({ path: test.info().outputPath('terminal-mobile.png') });
  expect(page.url()).not.toContain('opaque');
});

test('replay follows a command and switches to a bottom timeline', async ({ page }) => {
  await page.route('**/session-recordings/1', (r) =>
    r.fulfill({ json: { ...session, session_id: 's1', started_at: session.created_at } })
  );
  await page.route('**/session-recordings/1/commands', (r) =>
    r.fulfill({ json: { items: [{ command: 'whoami', occurred_at: '2026-12-19T00:00:03Z' }] } })
  );
  await page.route('**/session-recordings/1/cast', (r) =>
    r.fulfill({ contentType: 'application/x-asciicast', body: '{"version":2}\n[3,"o","whoami"]\n[8,"o","ops"]\n' })
  );
  await page.goto('/replay/1');
  await page.getByRole('button', { name: /whoami/ }).click();
  await expect(page.locator('.xterm-rows')).toContainText('whoami');
  await page.screenshot({ path: test.info().outputPath('replay.png') });
  await expect(page.getByRole('slider')).toHaveValue('3000');
  await page.getByLabel('Playback speed').selectOption('2');
  await page.getByLabel('Skip Idle').check();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: 'Event Timeline' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await fit(page);
});

test('my requests retains the draft when submit fails', async ({ page }) => {
  let creates = 0,
    submits = 0;
  await page.route('**/workflows/requests', (r) => {
    if (r.request().method() === 'GET') return r.fulfill({ json: { items: [], total: 0 } });
    creates++;
    return r.fulfill({ json: { id: 'req' } });
  });
  await page.route('**/assets/101/connectable-accounts', (r) => r.fulfill({ json: { items: [] } }));
  await page.route('**/requests/req/submit', (r) => r.fulfill({ status: ++submits === 1 ? 503 : 200, json: {} }));
  await page.goto('/workspace/requests');
  await page.getByRole('button', { name: 'New Access Request' }).click();
  const dialog = page.getByRole('dialog');
  await dialog.getByRole('combobox').click();
  await page
    .getByText(/e2e-bastion-01/)
    .last()
    .click();
  await dialog.locator('textarea').fill('Quarterly review');
  await dialog.getByRole('button', { name: 'Submit Request' }).click();
  await dialog.getByRole('button', { name: 'Retry' }).click();
  await expect(dialog).not.toBeVisible();
  expect([creates, submits]).toEqual([1, 2]);
});

test('audit log loads only the selected tab and opens real report metrics', async ({ page }) => {
  await page.route('**/audits/reports/trends*', (r) =>
    r.fulfill({
      json: {
        daily: [{ date: '2026-12-19', total: 15, high_critical: 3 }],
        top_assets: [],
        top_actors: [{ id: 'operator-42', total: 3 }]
      }
    })
  );
  const hits: string[] = [];
  page.on('request', (req) => {
    if (req.url().includes('/api/v1/audits/')) hits.push(new URL(req.url()).pathname);
  });
  await page.goto('/console/audits');
  await expect(page.getByText('No matching audit events')).toBeVisible();
  expect(hits).toEqual(['/api/v1/audits/events']);
  await page.getByRole('button', { name: 'Compliance Reports' }).click();
  await expect(page.getByText(/operator-42/)).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await fit(page);
});

test('wizard reviews the subject and scope before a single batch write', async ({ page }) => {
  await page.route('**/asset-nodes/', (r) =>
    r.fulfill({
      json: {
        items: [
          { id: 'root', is_root: true, name: 'Root', parent_id: null, ancestor_ids: [] },
          { id: 'team', name: 'Team', parent_id: 'root', ancestor_ids: ['root'] }
        ]
      }
    })
  );
  await page.route('**/users/?limit=200*', (r) => r.fulfill({ json: { items: [{ id: 3, username: 'alex' }], total: 1 } }));
  await page.route('**/asset-nodes/team/permissions', (r) => r.fulfill({ json: { items: [] } }));
  await page.route('**/asset-permissions/batch', (r) => r.fulfill({ json: { created: 1, skipped: 0 } }));
  await page.goto('/console/assets?node=team');
  await page.getByRole('tab', { name: 'Who Can Connect' }).click();
  await page.getByRole('button', { name: 'Add', exact: true }).click();
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByRole('button', { name: 'Next' })).toBeDisabled();
  await dialog.getByRole('combobox').click();
  await page.getByText('alex', { exact: true }).last().click();
  await page.keyboard.press('Escape');
  for (let i = 0; i < 3; i++) await dialog.getByRole('button', { name: 'Next' }).click();
  await expect(dialog).toContainText('1 permission record');
  const sent = page.waitForRequest('**/asset-permissions/batch');
  await dialog.getByRole('button', { name: 'Grant access' }).click();
  expect((await sent).postDataJSON().items).toMatchObject([
    { subject_id: '3', resource_id: 'team', resource_type: 'node', action: 'connect' }
  ]);
  await expect(dialog).not.toBeVisible();
});

for (const width of [1440, 1024, 390])
  test('business pages fit ' + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    await page.emulateMedia({ colorScheme: width !== 1024 ? 'dark' : 'light' });
    for (const path of [
      '/workspace/sessions',
      '/console/sessions',
      '/console/approvals',
      '/console/accounts',
      '/console/audits'
    ]) {
      await page.goto(path);
      await expect(page.locator('main h1')).toBeVisible();
      await fit(page);
    }
  });

test('graphical gateway negotiates binary parameters, clipboard and key combos', async ({ page }) => {
  await page.route('**/sessions/g1', (r) =>
    r.fulfill({ json: { ...session, id: 'g1', protocol: 'rdp', status: 'issued' } })
  );
  await page.route('**/sessions/g1/ws-ticket', (r) => r.fulfill({ json: { lease_id: 'lease', ws_ticket: 'once' } }));
  const frames: string[] = [];
  await page.routeWebSocket(/graphical\/lease\/ws/, (socket) => {
    socket.onMessage((data) => {
      const text = data.toString();
      frames.push(text);
      if (text.startsWith('6.select')) socket.send(Buffer.from('4.args,8.hostname,8.password;'));
      if (text === '7.connect;') socket.send(Buffer.from('5.ready,3.uid;4.size,1.0,3.800,3.600;4.sync,1.1;'));
    });
  });
  await page.goto('/connect/g1');
  await expect(page.getByText('REC')).toBeVisible();
  expect(frames[0]).toBe('6.select,3.rdp;');
  expect(frames).toContain('7.connect;');
  await page.getByRole('button', { name: 'Send Key Combo' }).click();
  await page.getByText('Ctrl+Alt+Del').click();
  await expect.poll(() => frames.filter((f) => f.startsWith('3.key')).length).toBeGreaterThanOrEqual(6);
  await page.getByRole('button', { name: 'Remote Clipboard' }).click();
  await page.locator('textarea').fill('test');
  await page.getByRole('button', { name: 'Send to Remote' }).click();
  await expect.poll(() => frames.some((f) => f.startsWith('9.clipboard'))).toBe(true);
  expect(page.url()).not.toContain('once');
});
