import { expect, test, type Locator, type Page } from '@playwright/test';
import { ADMIN_USER, ASSET_FIXTURES, installApiFixtures } from './fixtures';

test.use({ locale: 'en-US', viewport: { width: 1440, height: 900 } });
const host = { ...ASSET_FIXTURES[0], is_favorite: true, connect_protocols: ['ssh'], default_account_id: '9', access_mode: 'permanent' };
const session = { id: 's1', asset_id: '101', account_id: '9', asset_name: 'web-01', protocol: 'ssh', status: 'active',
  subject_id: '1', created_at: new Date().toISOString(), updated_at: new Date().toISOString() };
const ticket = { id: 'req-1', requester_id: '2', requester_name: 'Lee', asset_id: '101', asset_name: 'prod-db-01',
  asset_address: 'db.test', protocol: 'ssh', reason: 'Maintenance', action: 'session.connect', status: 'pending',
  account_id: '9', target_account_name: 'ops', requested_ttl_seconds: 1800, created_at: session.created_at, metadata: {} };
const list = (...items: unknown[]) => ({ items, total: items.length });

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


async function aa(locator: Locator) {
  await expect(locator).toBeVisible();
  await expect.poll(() => contrast(locator)).toBeGreaterThanOrEqual(4.5);
}

test.beforeEach(async ({ page }) => {
  const state = await installApiFixtures(page, { ...ADMIN_USER, display_name: 'Lee' });
  state.loggedIn = true;
  await page.route('**/api/v1/assets/?*', r => r.fulfill({ json: list(host) }));
  await page.route('**/assets/101/connectable-accounts', r => r.fulfill({ json: list({ username: 'ops', protocol: 'ssh', account_id: '9', access_mode: 'permanent' }) }));
  await page.route(/\/workflows\/grants\/active/, r => r.fulfill({ json: list() }));
  await page.route('**/workflows/requests', r => r.fulfill({ json: list(ticket) }));
  await page.route('**/sessions/', r => r.fulfill({ json: r.request().method() === 'GET' ? list(session) : session }));
  await page.route('**/sessions/s1', r => r.fulfill({ json: session }));
});

async function terminal(page: Page, seconds: number, protocol = 'ssh') {
  await page.route('**/sessions/s1', r => r.fulfill({ json: { ...session, protocol,
    grant_expires_at: seconds ? new Date(Date.now() + seconds * 1000).toISOString() : null } }));
  await page.route('**/sessions/s1/ws-ticket', r => r.fulfill({ json: {
    ws_ticket: 'test-ticket', expires_at: new Date(Date.now() + 30000).toISOString()
  } }));
  let send: (frame: object) => void = () => { throw Error('Socket not connected'); };
  const messages: string[] = [];
  await page.routeWebSocket(/terminal\/ws/, socket => {
    send = frame => socket.send(JSON.stringify(frame));
    socket.onMessage(data => {
      messages.push(String(data));
      const frame = JSON.parse(String(data));
      if (frame.type === 'ping') send({ type: 'pong', ts: frame.ts });
    });
  });
  await page.goto('/connect/s1');
  await expect(page.locator('[data-rtt]')).toHaveText(/ms/);
  return { send, messages };
}

for (const theme of ['light','dark']) {
  test.describe(theme, () => {
    test.beforeEach(async ({ page }) => {
      await page.goto('/workspace/home');
      await page.getByRole('button', { name: 'Theme' }).click();
      await page.getByText(theme === 'dark' ? 'Dark' : 'Light', { exact: true }).click();
      await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
    });
    test('permanent, remembered choice and approval fallback', async ({ page }) => {
      let denied = false;
      await page.route('**/sessions/connection-token', r => {
        expect(r.request().postDataJSON()).not.toHaveProperty('jit_grant_id');
        return denied ? r.fulfill({ status: 403, json: { code: 'APPROVAL_REQUIRED', request_id: 'failed-42' } }) :
          r.fulfill({ json: { connection_token: 'one-use' } });
      });
      await page.goto('/workspace/home');
      const direct = page.getByTestId('asset-card-direct-connect-101');
      await aa(direct);
      const popup = page.waitForEvent('popup');
      await direct.click();
      const tab = await popup;
      await expect(tab).toHaveURL(/\/connect\/s1/);
      await tab.close();
      await expect(page.getByRole('dialog')).toHaveCount(0);
      const settings = page.getByRole('button', { name: 'Connection settings' });
      await settings.click();
      const mode = page.getByTestId('connect-drawer-grant-mode');
      await expect(mode).toHaveAttribute('data-mode', 'permanent');
      await aa(mode.locator('.jg-permanent'));
      await expect(page.locator('#session-note')).toHaveCount(0);
      const auto = page.getByTestId('connect-drawer-auto-open');
      await expect(auto).toBeChecked();
      await auto.uncheck();
      await page.reload();
      await settings.click();
      await expect(auto).not.toBeChecked();
      await page.keyboard.press('Escape');
      denied = true;
      await direct.click();
      await expect(page.getByTestId('connect-drawer-jit-form')).toBeVisible();
      await expect(mode).toHaveAttribute('data-mode', 'jit');
      await expect(page.getByRole('dialog')).toContainText('failed-42');
    });

    test('readable approval, focus and confirmed rejection', async ({ page }) => {
      let pending = true;
      await page.route('**/workflows/requests', r => r.fulfill({ json: pending ? list(ticket) : list() }));
      await page.route('**/requests/req-1/reject', r => {
        expect(r.request().postDataJSON().decision_reason).toBe('outside window');
        pending = false;
        return r.fulfill({ json: { ...ticket, status: 'rejected' } });
      });
      await page.route('**/api/v1/assets/?*', r => r.fulfill({ status: 403, json: {} }));
      await page.goto('/console/approvals?requestId=req-1');
      await expect(page.getByRole('dialog', { name: 'Request Details' })).toContainText('prod-db-01');
      await page.keyboard.press('Escape');
      await expect(page).toHaveURL(/\/console\/approvals$/);
      const businessColumns = page.locator('.jg-workflows thead th:not(.ant-table-selection-column)');
      await expect(page.locator('.jg-workflows thead .ant-table-selection-column')).toHaveCount(1);
      await expect(businessColumns).toHaveCount(7);
      await expect(page.locator('.jg-workflows tbody')).toContainText('prod-db-01');
      const approve = page.getByTestId('workflow-row-approve-req-1');
      const reject = page.getByTestId('workflow-row-reject-req-1');
      for (const width of [1440, 1024, 390]) {
        await page.setViewportSize({ width, height: 900 });
        // 列裁剪与卡片切换会重新挂载单元格，等布局稳定再取节点
        await expect(businessColumns).toHaveCount(width >= 1280 ? 7 : width >= 768 ? 6 : 0);
        await expect(page.getByTestId('datatable-mobile-card')).toHaveCount(width < 768 ? 1 : 0);
        await aa(approve);
        await aa(reject);
        await expect.poll(() => page.locator('.jg-workflows .ant-table-body, .jg-workflows .ant-table-content').first().evaluate(el => el.scrollWidth - el.clientWidth)).toBeLessThanOrEqual(1);
        await expect(reject).toBeInViewport();
        await page.screenshot({ path: test.info().outputPath('approval-' + width + '.png'), animations: 'disabled' });
      }
      await reject.click();
      const dialog = page.getByRole('dialog');
      const submit = dialog.getByRole('button', { name: 'Reject' });
      await expect(submit).toBeDisabled();
      await dialog.getByLabel('Review comments').fill('outside window');
      await submit.click();
      await expect(reject).toHaveCount(0);
    });

    test('inbox deep link and read states', async ({ page }) => {
      const read = new Set<number>();
      await page.route(/\/in-app-messages\//, r => {
        const url = new URL(r.request().url());
        if (url.pathname.endsWith('/read-all')) [1,2,3].forEach(n => read.add(n));
        if (url.pathname.endsWith('/1/read')) read.add(1);
        const items = [1,2,3].map(id => ({ id, title: 'Review', event_type: 'workflow.request.approved',
          created_at: ticket.created_at, is_read: read.has(id), deep_link: '/workspace/requests?requestId=req-1' }));
        return r.fulfill({ json: { unread_count: 3 - read.size, items: items.filter(i => !url.searchParams.has('unread_only') || !i.is_read) } });
      });
      await page.goto('/workspace/home');
      const bell = page.getByTestId('topbar-notification-bell');
      const badge = page.getByTestId('notification-unread-badge');
      await expect(badge).toContainText('3');
      await bell.click();
      const panel = page.getByTestId('notification-popover');
      await expect(panel).toBeVisible();
      await aa(page.getByTestId('notification-item-1').locator('strong'));
      await page.getByTestId('notification-item-1').click();
      await expect(page).toHaveURL(/workspace\/requests\?requestId=req-1/);
      await expect(page.getByRole('dialog', { name: 'Request Details' })).toContainText('prod-db-01');
      await expect.poll(() => read.has(1)).toBe(true);
      await page.keyboard.press('Escape');
      await expect(badge).toContainText('2');
      await bell.click();
      await panel.getByRole('switch').click();
      await expect(page.getByTestId('notification-item-1')).toBeHidden();
      await panel.getByRole('switch').click();
      await page.getByTestId('notification-read-all').click();
      await expect(page.getByTestId('notification-item-2')).toHaveAttribute('data-read', 'true');
      await expect.poll(() => read.size).toBe(3);
      await expect(badge.locator('sup')).toBeHidden();
    });

    test('warning, keepalive, critical and expiration', async ({ page }) => {
      const ws = await terminal(page, 240);
      const pill = page.getByTestId('grant-countdown-pill');
      await expect(pill).toHaveAttribute('data-level','warning');
      await aa(pill);
      await expect(page.getByRole('link', { name: 'Request renewal' })).toHaveAttribute('href', /create=1&assetId=101&accountId=9&protocol=ssh/);
      ws.send({ type: 'idle_warning', remaining_seconds: 90 });
      await aa(page.getByTestId('idle-timeout-banner'));
      await page.getByTestId('idle-keepalive-btn').click();
      await expect.poll(() => ws.messages.includes('{"type":"keepalive"}')).toBe(true);
      await expect(page.getByTestId('idle-timeout-banner')).toBeHidden();
      ws.send({ type: 'grant_extended', grant_expires_at: new Date(Date.now() + 45000).toISOString() });
      await expect(pill).toHaveAttribute('data-level','critical');
      await aa(pill);
      ws.send({ type: 'terminated', reason: 'GRANT_EXPIRED' });
      await expect(page.getByTestId('terminal-terminated-banner')).toContainText('Grant expired');
      await aa(page.getByTestId('terminal-terminated-banner'));
    });
  });
}

test('SFTP browsing, upload limit, confirmation and readonly', async ({ page }) => {
  const files = new Set(['docs','old.txt']);
  let uploads = 0, readonly = false;
  await page.route(/\/sftp\//, r => {
    const url = new URL(r.request().url());
    const path = url.searchParams.get('path')!;
    if (url.pathname.endsWith('/entry')) {
      expect(r.request().method()).toBe('DELETE');
      expect(r.request().postDataJSON().reason).toBe('cleanup');
      files.delete('old.txt');
    } else if (url.pathname.endsWith('/upload')) {
      uploads++;
      files.add('new.txt');
    } else return r.fulfill({ json: { path, readonly, max_upload_bytes: 8, entries: path === '/' ?
      [...files].map(name => ({ name, path: '/' + name, is_dir: name === 'docs', size: 2, mode: 'rw-------' })) : [] } });
    return r.fulfill({ json: {} });
  });
  await terminal(page, 0);
  await expect(page.getByTestId('grant-countdown-pill')).toHaveCount(0);
  await page.getByTestId('terminal-sftp-btn').click();
  const drawer = page.getByTestId('sftp-drawer');
  await expect(drawer).toBeVisible();
  await page.getByTestId('sftp-entry-docs').click();
  const crumbs = page.getByTestId('sftp-breadcrumb');
  await expect(crumbs).toContainText('docs');
  await crumbs.getByRole('button', { name: '/' }).click();
  const input = page.getByTestId('sftp-upload-input');
  await expect(input).toBeEnabled();
  await input.setInputFiles({ name: 'new.txt', mimeType: 'text/plain', buffer: Buffer.from('ok') });
  const queue = page.getByTestId('sftp-transfer-queue');
  await expect(queue).toContainText('Completed');
  await expect(page.getByTestId('sftp-entry-new.txt')).toBeVisible();
  await input.setInputFiles({ name: 'large.txt', mimeType: 'text/plain', buffer: Buffer.alloc(9) });
  await expect(queue).toContainText('exceeds');
  expect(uploads).toBe(1);
  await page.getByTestId('sftp-delete-old.txt').click();
  const confirm = page.getByRole('dialog').filter({ has: page.getByLabel('Reason') });
  await confirm.getByLabel('Reason').fill('cleanup');
  await confirm.getByRole('button', { name: 'Delete' }).click();
  await expect(page.getByTestId('sftp-entry-old.txt')).toHaveCount(0);
  readonly = true;
  await drawer.getByRole('button', { name: 'Refresh' }).click();
  await expect(drawer).toContainText('Read only');
  await expect(input).toBeDisabled();
  await expect(page.getByTestId('sftp-delete-new.txt')).toBeDisabled();
});

test('space memory, home links and filters', async ({ page }) => {
  await page.route('**/workflows/requests', r => r.fulfill({ json: list({ ...ticket, requester_id: '1' }) }));
  await page.goto('/console/sessions?tab=history&protocol=ssh');
  const spaces = page.getByTestId('space-switcher').filter({ visible: true });
  await spaces.getByText('Workspace', { exact:true }).click();
  await expect(page).toHaveURL(/workspace\/sessions/);
  await page.getByRole('searchbox').or(page.locator('.jg-table-tools input.ant-input')).first().fill('web');
  await expect(page).toHaveURL(/q=web/);
  await page.reload();
  await expect(page.locator('.jg-table-tools input.ant-input').first()).toHaveValue('web');
  await spaces.getByText('Console', { exact:true }).click();
  await expect(page).toHaveURL(/console\/sessions\?tab=history&protocol=ssh/);
  await expect(page.getByRole('link', { name: 'Access grants' })).toHaveAttribute('href','/console/grants');
  await page.goto('/workspace/home');
  await page.getByTestId('home-recent-session-s1').click();
  await expect(page).toHaveURL(/sessions\/s1\?space=workspace/);
  await page.goBack();
  await page.getByTestId('home-pending-request-req-1').click();
  await expect(page.getByRole('dialog', { name: 'Request Details' })).toContainText('prod-db-01');
});

test('notification errors are retryable and preserve the page', async ({ page }) => {
  let available = false;
  await page.route(/\/in-app-messages\//, r => available ? r.fulfill({ json: { ...list(), unread_count: 0 } })
    : r.fulfill({ status: 503, json: { request_id: 'notification-503' } }));
  await page.goto('/workspace/home');
  await page.getByTestId('topbar-notification-bell').click();
  const panel = page.getByTestId('notification-popover');
  await expect(panel).toContainText('notification-503');
  available = true;
  await panel.getByRole('button', { name: 'Retry' }).click();
  await expect(panel).toContainText('No notifications');
  await page.keyboard.press('Escape');
  await expect(page.getByTestId('topbar-notification-bell')).toBeFocused();
});

test('Kubernetes has no SFTP control and normal expiry ignores the ticket', async ({ page }) => {
  await terminal(page, 1800, 'k8s');
  await expect(page.getByTestId('terminal-sftp-btn')).toHaveCount(0);
  await expect(page.getByTestId('grant-countdown-pill')).toHaveAttribute('data-level', 'normal');
});

test('observers cannot open the SFTP drawer', async ({ page }) => {
  await page.route('**/session-sharing/sessions/s1/admin-observe', r => r.fulfill({ json: { ws_ticket: 'observer' } }));
  await page.routeWebSocket(/terminal\/ws/, () => {});
  await page.goto('/connect/s1?mode=observe');
  await expect(page.getByTestId('terminal-sftp-btn')).toBeDisabled();
  await expect(page.getByTestId('sftp-drawer')).not.toBeVisible();
});

