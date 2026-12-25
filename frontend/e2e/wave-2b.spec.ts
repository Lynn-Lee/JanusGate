import { test, expect, type Locator, type Page } from '@playwright/test';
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
  const errors: Error[] = [];
  page.on('pageerror', (error) => errors.push(error));
  await page.route('**/sessions/s1/ws-ticket', (r) => r.fulfill({ json: { session_id: 's1', ws_ticket: 'opaque-one' } }));
  const input: string[] = [];
  await page.routeWebSocket(/terminal\/ws/, (socket) => {
    expect(new URL(socket.url()).search).toBe('');
    let first = true;
    socket.onMessage((raw) => {
      if (first) {
        expect(JSON.parse(raw.toString())).toEqual({ type: 'auth', ticket: 'opaque-one' });
        first = false;
        return;
      }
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
  const rows = page.locator('.xterm-rows > div');
  const initialRows = await rows.count();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect.poll(() => rows.count()).toBeGreaterThan(initialRows);
  await fit(page);
  await page.screenshot({ path: test.info().outputPath('terminal-mobile.png') });
  expect(page.url()).not.toContain('opaque');
  expect(errors).toEqual([]);
});

test('replay follows a command and switches to a bottom timeline', async ({ page }) => {
  const errors: Error[] = [];
  page.on('pageerror', (error) => errors.push(error));
  await page.route('**/session-recordings/1', (r) =>
    r.fulfill({ json: { ...session, asset_name: null, session_id: 's1', started_at: session.created_at } })
  );
  await page.route('**/session-recordings/1/commands', (r) =>
    r.fulfill({ json: { items: [{ command: 'whoami', occurred_at: '2026-12-19T00:00:03Z' }] } })
  );
  await page.route('**/session-recordings/1/cast', (r) =>
    r.fulfill({ contentType: 'application/x-asciicast', body: '{"version":2}\n[3,"o","whoami"]\n[8,"o","ops"]\n' })
  );
  await page.goto('/replay/1');
  await page.getByRole('button', { name: '00:03 whoami', exact: true }).click();
  await expect(page.locator('.xterm-rows')).toContainText('whoami');
  expect(errors).toEqual([]);
  await expect(page.locator('.jg-term-name')).toHaveText('prod-01 · ops');
  await page.screenshot({ path: test.info().outputPath('replay.png') });
  await expect(page.getByRole('slider')).toHaveValue('3000');
  await page.locator('.jg-playbar').getByText('1×', { exact: true }).click();
  await page.locator('.ant-select-dropdown').getByText('2×', { exact: true }).click();
  await expect(page.locator('.jg-playbar .ant-select-selection-item')).toHaveText('2×');
  await page.getByRole('switch', { name: 'Skip Idle' }).click();
  await expect(page.getByRole('switch', { name: 'Skip Idle' })).toBeChecked();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole('button', { name: 'Event Timeline' }).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await expect(page.getByRole('dialog').getByText('Event Timeline')).toHaveCount(1);
  await expect(page.getByRole('dialog').getByRole('searchbox')).toBeInViewport({ ratio: 1 });
  await page.screenshot({ path: test.info().outputPath('replay-mobile.png'), animations: 'disabled' });
  await fit(page);
  expect(errors).toEqual([]);
});

test('light theme keeps the offline panel on the terminal palette', async ({ page }) => {
  await page.route('**/sessions/s1/ws-ticket', (r) => r.fulfill({ status: 403, json: {} }));
  await page.goto('/connect/s1');
  const panel = page.locator('.jg-center-panel');
  await expect(panel).toContainText('Authorization expired or denied');
  await expect(panel).toHaveCSS('background-color', 'rgb(17, 22, 34)');
  await expect(panel).toHaveCSS('color', 'rgb(241, 245, 249)');
});

async function enableDarkTheme(page: Page) {
  await page.getByRole('button', { name: 'Theme' }).click();
  await page.getByText('Dark', { exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark');
  await expect(page.getByText('Dark', { exact: true })).toBeHidden();
}

async function checkContrast(locator: Locator, background: number[]) {
  const luminance = (rgb: number[]) => {
    const [r, g, b] = rgb.map((v) => v / 255).map((v) => v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  };
  await expect(locator).toBeVisible();
  const b = luminance(background);
  await expect.poll(async () => {
    const text = await locator.evaluate((el) => getComputedStyle(el).color);
    const a = luminance(text.match(/\d+/g)!.map(Number));
    return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
  }).toBeGreaterThanOrEqual(4.5);
}

test('session details separate commands from events and meet AA contrast', async ({ page }) => {
  await page.route('**/sessions/s1/recordings', (r) => r.fulfill({ json: [] }));
  await page.route('**/session-recordings/1/commands', (r) => r.fulfill({ json: { items: [] } }));
  await page.goto('/sessions/s1?space=console');
  await expect(page.getByRole('heading', { name: 'Command History' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Related Security Events' })).toBeVisible();
  const crumbs = page.locator('.jg-page-header .ant-breadcrumb');
  await checkContrast(crumbs.locator('a'), [246, 248, 250]);
  await checkContrast(crumbs.locator('.ant-breadcrumb-separator'), [246, 248, 250]);
  await enableDarkTheme(page);
  await checkContrast(page.locator('.jg-page-header .ant-btn-dangerous'), [18, 24, 36]);
  await page.screenshot({ path: test.info().outputPath('session-dark.png'), animations: 'disabled', fullPage: true });
});

test('asset name and address have separate space on the sessions table', async ({ page }) => {
  const asset_name = 'prod-database-01';
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.route('**/api/v1/sessions/', (r) =>
    r.fulfill({ json: { items: [{ ...session, asset_name, asset_address: '10.20.1.11' }], total: 1 } })
  );
  await page.goto('/workspace/sessions');
  const name = page.getByText(asset_name, { exact: true });
  await expect(name).toBeVisible();
  expect(await name.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await expect(page.getByText('10.20.1.11')).toBeVisible();
  const closedAt = await page.getByRole('columnheader', { name: 'Closed At' }).boundingBox();
  const actions = await page.getByRole('columnheader', { name: 'Actions' }).boundingBox();
  expect(closedAt!.x + closedAt!.width).toBeLessThanOrEqual(actions!.x + 1);
  await expect(page.getByRole('button', { name: 'More actions' })).toBeInViewport({ ratio: 1 });
  await page.screenshot({ path: test.info().outputPath('session-assets.png') });
});

test('audit and account drawers tolerate missing optional fields', async ({ page }) => {
  const errors: Error[] = [];
  page.on('pageerror', (error) => errors.push(error));
  await page.route('**/audits/events', (r) => r.fulfill({
    json: { items: [{ id: 'event-1', event_type: 'session.open', metadata: null }], total: 1 }
  }));
  await page.route('**/accounts/', (r) => r.fulfill({
    json: { items: [{ id: 9, username: 'legacy-user', asset_id: 101 }], total: 1 }
  }));
  await page.goto('/console/audits');
  await page.getByRole('button', { name: 'View Details' }).click();
  await expect(page.getByRole('dialog')).toContainText('event-1');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/console/accounts');
  await page.getByRole('button', { name: 'legacy-user' }).click();
  await expect(page.getByRole('dialog')).toContainText('— · —');
  expect(errors).toEqual([]);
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
  await page.route('**/audits/reports/summary', (r) => r.fulfill({
    json: { total: 465, high_or_critical_total: 98, by_severity: { high: 98, low: 367 }, by_category: { session: 465 } }
  }));
  await page.route('**/audits/reports/trends*', (r) =>
    r.fulfill({
      json: {
        daily: Array.from({ length: 30 }, (_, i) => ({
          date: '2026-11-' + String(i + 1).padStart(2, '0'), total: i + 1, high_critical: Math.floor(i / 4)
        })),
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
  await expect(page.getByText('No audit records yet')).toBeVisible();
  expect(hits).toEqual(['/api/v1/audits/events']);
  await enableDarkTheme(page);
  await page.getByRole('button', { name: 'Compliance Reports' }).click();
  await expect(page.getByText(/operator-42/)).toBeVisible();
  await expect(page.locator('.jg-trend > *')).toHaveCount(30);
  await expect(page.getByRole('progressbar', { name: 'operator-42' })).toBeVisible();
  await expect(page.getByRole('progressbar', { name: 'high' }).locator('.ant-progress-inner'))
    .toHaveCSS('background-color', 'rgb(36, 48, 69)');
  await page.locator('.jg-trend > *').last().hover();
  await expect(page.getByRole('tooltip')).toContainText('2026-11-30');
  await page.screenshot({ path: test.info().outputPath('reports-dark.png') });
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
  const title = dialog.getByText('Protocol & Schedule', { exact: true });
  await expect(title).toBeVisible();
  expect(await title.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true);
  await page.screenshot({ path: test.info().outputPath('wizard.png'), animations: 'disabled' });
  await dialog.getByRole('combobox').click();
  await page.getByText('alex', { exact: true }).last().click();
  await page.keyboard.press('Escape');
  for (let i = 0; i < 3; i++) await dialog.getByRole('button', { name: 'Next' }).click();
  await expect(dialog).toContainText('1 permission record');
  const sent = page.waitForRequest('**/asset-permissions/batch');
  await dialog.getByRole('button', { name: 'Grant access' }).click();
  const confirm = dialog.filter({ has: page.getByLabel('Reason') });
  await expect(confirm.getByRole('button', { name: 'Confirm' })).toBeDisabled();
  await confirm.getByLabel('Reason').fill('授权复核');
  await confirm.getByRole('button', { name: 'Confirm' }).click();
  expect(decodeURIComponent((await sent).headers().reason)).toBe('授权复核');
  expect((await sent).postDataJSON().items).toMatchObject([
    { subject_id: '3', resource_id: 'team', resource_type: 'node', action: 'connect' }
  ]);
  await expect(dialog).toHaveCount(0);
});

for (const width of [1440, 1024, 390])
  test('business pages fit ' + width, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    for (const path of [
      '/workspace/sessions',
      '/console/sessions',
      '/console/approvals',
      '/console/accounts',
      '/console/audits'
    ]) {
      await page.goto(path);
      await expect(page.locator('main h1')).toBeVisible();
      if (width !== 1024 && path === '/workspace/sessions') await enableDarkTheme(page);
      await fit(page);
    }
  });

test('graphical gateway negotiates binary parameters, clipboard and key combos', async ({ page }) => {
  await page.route('**/sessions/g1', (r) =>
    r.fulfill({ json: { ...session, id: 'g1', protocol: 'rdp', status: 'issued' } })
  );
  let tickets = 0;
  await page.route('**/sessions/g1/ws-ticket', (r) => r.fulfill({ json: { lease_id: 'lease', ws_ticket: 'once' + ++tickets } }));
  const frames: string[] = [];
  let disconnect: () => void;
  await page.routeWebSocket(/graphical\/lease\/ws/, (socket) => {
    expect(new URL(socket.url()).search).toBe('');
    let first = true;
    disconnect = () => void socket.close({ code: 1011 });
    socket.onMessage((data) => {
      if (first) {
        expect(JSON.parse(data.toString())).toEqual({ type: 'auth', ticket: 'once' + tickets });
        first = false;
        return;
      }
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
  disconnect!();
  await page.getByRole('alert').getByRole('button', { name: 'Reconnect' }).click();
  await expect.poll(() => frames.filter((f) => f === '7.connect;')).toHaveLength(2);
  await expect(page.getByText('REC')).toBeVisible();
  expect(tickets).toBe(2);
  frames.length = 0;
  await page.locator('.jg-graphical > div').focus();
  await page.keyboard.press('a');
  await expect.poll(() => frames.filter((f) => f.startsWith('3.key'))).toHaveLength(2);
  expect(page.url()).not.toContain('once');
});

test('graphical retry reauthorizes a consumed lease and stops after administrator termination', async ({ page }) => {
  const target = { asset_id: '101', account_id: 'ops', protocol: 'rdp', jit_grant_id: 'grant-1' };
  await page.route(/\/sessions\/g[12]$/, (r) =>
    r.fulfill({ json: { ...session, ...target, id: r.request().url().split('/').pop(), status: 'issued' } })
  );
  await page.route('**/sessions/g1/ws-ticket', (r) => r.fulfill({ status: 409, json: { detail: 'GRAPHICAL_LEASE_UNAVAILABLE' } }));
  await page.route('**/sessions/graphical-token', (r) => {
    expect(r.request().postDataJSON()).toEqual(target);
    return r.fulfill({ json: { session_id: 'g2' } });
  });
  await page.route('**/sessions/g2/ws-ticket', (r) => r.fulfill({ json: { lease_id: 'next', ws_ticket: 'fresh' } }));
  await page.routeWebSocket(/graphical\/next\/ws/, (socket) => {
    socket.onMessage(() => void socket.close({ code: 4410 }));
  });
  await page.goto('/connect/g1');
  await page.getByRole('alert').getByRole('button', { name: 'Reconnect' }).click();
  await expect(page).toHaveURL(/\/connect\/g2$/);
  await expect(page.getByRole('alert')).toContainText('Session terminated by an administrator');
  await expect(page.getByRole('button', { name: 'Reconnect' })).toHaveCount(0);
});

test('casts resize the recorded grid and replay alternate screens on seek', async ({ page }) => {
  await page.route('**/session-recordings/2', r => r.fulfill({ json: {
    ...session, session_id: session.id, started_at: session.created_at
  } }));
  await page.route('**/session-recordings/2/commands', r => r.fulfill({ json: { items: [] } }));
  await page.route('**/session-recordings/2/cast', r => r.fulfill({ body: [
    { version: 2, width: 100, height: 26 }, [0, 'o', 'initial'],
    [1, 'r', '112x37'], [1, 'o', '\x1b[?1049h\x1b[H\x1b[2Jeditor'],
    [2, 'o', '\x1b[?1049l'], [3, 'o', 'end']
  ].map(x => JSON.stringify(x)).join('\n'), contentType: 'application/x-asciicast' }));
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto('/replay/2?t=1.2');
  const rows = page.locator('.xterm-rows');
  await expect(rows.locator('> div')).toHaveCount(37);
  await expect(rows).toContainText('editor');
  await expect(rows).not.toContainText('initial');
  await page.getByRole('slider').press('Home');
  await expect(rows.locator('> div')).toHaveCount(26);
  await expect(rows).toContainText('initial');
  await expect(rows).not.toContainText('editor');
});

test('raw PTY forwards keystrokes before Enter and renders split UTF-8 output', async ({ page }) => {
  await page.route('**/sessions/s1/ws-ticket', route => route.fulfill({
    json: { ws_ticket: 'qa', terminal_mode: 'raw_pty' }
  }));
  const input: number[] = [];
  await page.routeWebSocket(/terminal\/ws/, socket => socket.onMessage(data => {
    if (typeof data !== 'string') {
      input.push(...data);
    } else if (JSON.parse(data).type === 'ping') {
      const output = Buffer.from('\x1b[2J中文');
      socket.send(output.subarray(0, 5));
      socket.send(output.subarray(5));
    }
  }));
  await page.goto('/connect/s1');
  await expect(page.locator('.jg-term-mode')).toHaveAttribute('data-mode', 'raw_pty');
  await expect(page.locator('.xterm-rows')).toContainText('中文');
  await page.locator('.xterm-helper-textarea').focus();
  await page.keyboard.type('abc');
  await page.keyboard.press('Tab');
  await page.keyboard.press('Control+c');
  await expect.poll(() => input).toEqual([97, 98, 99, 9, 3]);
});
