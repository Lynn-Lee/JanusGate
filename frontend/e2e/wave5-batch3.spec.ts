import { expect, test, type Page } from '@playwright/test';
import { ADMIN_USER, ASSET_FIXTURES, installApiFixtures, loginThroughUi } from './fixtures';

test.use({ locale: 'en-US', viewport: { width: 1440, height: 900 } });

const session = { id: 's1', asset_id: '101', account_id: '9', asset_name: 'web-01', protocol: 'ssh', status: 'active',
  subject_id: '1', connector_id: 'c', connection_url: '', workflow_request_id: '', jit_grant_id: '', audit_event_ids: [],
  created_at: new Date().toISOString(), updated_at: new Date().toISOString() };
const list = (...items: unknown[]) => ({ items, total: items.length });

async function signIn(page: Page, watermark = true) {
  const state = await installApiFixtures(page, { ...ADMIN_USER, ...{ watermark_enabled: watermark } });
  state.loggedIn = true;
  await page.route('**/api/v1/sessions/s1', r => r.fulfill({ json: session }));
}

async function theme(page: Page, name: 'light' | 'dark') {
  await page.goto('/workspace/home');
  await page.getByRole('button', { name: 'Theme' }).click();
  await page.getByText(name === 'dark' ? 'Dark' : 'Light', { exact: true }).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme', name);
}

async function terminal(page: Page) {
  await page.route('**/sessions/s1/ws-ticket', r => r.fulfill({ json: { ws_ticket: 't', terminal_mode: 'raw_pty' } }));
  let send: (frame: object) => void = () => { throw Error('Socket not connected'); };
  await page.routeWebSocket(/terminal\/ws/, socket => {
    send = frame => socket.send(JSON.stringify(frame));
    socket.onMessage(data => {
      const text = String(data);
      if (!text.startsWith('{')) return;
      const frame = JSON.parse(text);
      if (frame.type === 'ping') send({ type: 'pong', ts: frame.ts });
    });
  });
  await page.goto('/connect/s1');
  await expect(page.locator('[data-rtt]')).toHaveText(/ms/);
  return { send: (frame: object) => send(frame) };
}

async function shareGateway(page: Page) {
  await page.route('**/shares/sh1/join', r => {
    expect(r.request().postDataJSON()).toEqual({ share_token: 'tok1' });
    return r.fulfill({ status: 201, json: { join_id: 'j1', share_id: 'sh1', session_id: 's1', participant_user_id: '1',
      status: 'active', joined_at: new Date().toISOString(), ws_ticket: 'once', permission: 'readonly',
      owner_username: 'lee' } });
  });
  await page.routeWebSocket(/joins\/j1\/ws/, socket => {
    socket.onMessage(() => {
      socket.send(JSON.stringify({ type: 'session.observation.ready' }));
      socket.send(Buffer.from('live-output'));
    });
  });
}

/** 每个返回链接中心点的最上层元素必须是链接本身，即未被任何遮罩覆盖。 */
async function expectReachableExits(page: Page) {
  await expect(page.getByRole('dialog')).toHaveCount(0);
  const links = page.getByTestId('session-close-fallback').getByRole('link');
  await expect(links).toHaveCount(4);
  for (const link of await links.all()) {
    await expect(link).toBeVisible();
    expect(await link.evaluate(node => {
      const box = node.getBoundingClientRect();
      return node.contains(document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2));
    })).toBe(true);
  }
}

test.describe('unauthenticated invitee', () => {
  test.use({ locale: 'zh-CN' });

  test('keeps the token fragment through sign-in and joins the shared terminal', async ({ page }) => {
    await installApiFixtures(page, { ...ADMIN_USER, ...{ watermark_enabled: true } });
    await page.route('**/api/v1/sessions/s1', r => r.fulfill({ json: session }));
    await shareGateway(page);
    const link = '/connect/s1?mode=share&shareId=sh1#token=tok1';
    await page.goto(link);
    await expect(page).toHaveURL(/\/login\?next=/);
    // 令牌不进 URL，只暂存在 sessionStorage，取回即删。
    expect(page.url()).not.toContain('tok1');
    expect(new URL(page.url()).searchParams.get('next')).toBe(link.split('#')[0]);
    expect(await page.evaluate(() => sessionStorage.getItem('jg.share.pendingToken'))).toContain('tok1');
    await loginThroughUi(page);
    await expect(page.getByTestId('share-observe-banner')).toContainText('lee');
    await expect(page.locator('.jg-terminal .xterm')).toBeVisible();
    await expect(page.locator('.jg-terminal .xterm-accessibility')).toContainText('live-output');
    const url = new URL(page.url());
    expect(url.pathname + url.search + url.hash).toBe('/connect/s1?mode=share&shareId=sh1');
    expect(await page.evaluate(() => sessionStorage.getItem('jg.share.pendingToken'))).toBeNull();
  });
});

for (const mode of ['light', 'dark'] as const) {
  test.describe(mode, () => {
    test.beforeEach(async ({ page }) => {
      await signIn(page);
      await theme(page, mode);
    });

    test('share dialog puts the token in the fragment and lists collaborators', async ({ page, context }) => {
      await context.grantPermissions(['clipboard-read', 'clipboard-write']);
      await page.route('**/api/v1/users/?*', r => r.fulfill({ json: { items: [
        { id: 2, username: 'lee', display_name: '', auth_type: 'local' }], total: 1, limit: 200, offset: 0 } }));
      await page.route('**/session-sharing/sessions/s1/shares', r => r.fulfill({ json: r.request().method() === 'GET'
        ? list() : { share_id: 'sh1', session_id: 's1', participant_user_id: '2', status: 'active', share_token: 'tok1',
          permission: 'readonly', expires_at: new Date(Date.now() + 900000).toISOString(),
          created_at: new Date().toISOString() } }));
      const socket = await terminal(page);
      await page.getByTestId('terminal-share-btn').click();
      const modal = page.getByTestId('terminal-share-modal');
      await modal.getByRole('combobox').click();
      await page.getByTitle('lee').click();
      await modal.getByText('15 min').click();
      const request = page.waitForRequest(r => r.method() === 'POST' && r.url().endsWith('/shares'));
      await page.getByTestId('share-submit').click();
      expect((await request).postDataJSON()).toEqual({ participant_user_id: 2, expires_in_seconds: 900, permission: 'readonly' });
      const link = await page.getByTestId('share-link').inputValue();
      expect(link).toContain('#token=tok1');
      expect(link).not.toContain('?token=');
      await page.getByTestId('copy-share-link').click();
      await expect(modal.getByText('Link copied')).toBeVisible();
      await page.keyboard.press('Escape');

      socket.send({ type: 'participants', items: ['lee', 'kim'].map((username, i) => ({
        participant_id: 'p' + i, user_id: String(i + 2), username, role: 'readonly', share_id: 'sh' + i,
        joined_at: new Date().toISOString() })) });
      const badge = page.getByTestId('terminal-collaborators-badge');
      await expect(badge).toHaveText('2');
      await expect(badge).toHaveCSS('display', 'flex');
      await badge.click();
      await expect(page.getByText('kim')).toBeVisible();
      await expect(page.getByRole('button', { name: 'Revoke' }).first()).toBeVisible();
    });

    test('invitee erases the token and watches a live terminal', async ({ page }) => {
      await shareGateway(page);
      await page.goto('/connect/s1?mode=share&shareId=sh1#token=tok1');
      await expect(page.getByTestId('share-observe-banner')).toContainText('lee');
      expect(await page.evaluate(() => location.hash)).toBe('');
      await expect(page.locator('.jg-terminal .xterm')).toBeVisible();
      await expect(page.locator('.jg-preview')).toHaveCount(0);
      await expect(page.getByTestId('terminal-watermark')).toHaveCount(1);
    });

    test('watermark survives tampering; fullscreen toggles; blocked close shows a way back', async ({ page }) => {
      await page.route('**/sessions/s1/close', r => r.fulfill({ json: {} }));
      await terminal(page);
      const watermark = page.getByTestId('terminal-watermark');
      await expect(watermark).toHaveAttribute('data-watermark', /e2e-admin · s1 · \d{4}/);
      await expect(watermark).toHaveCSS('pointer-events', 'none');
      await expect(watermark).toHaveCSS('background-image', /data:image\/png/);
      await watermark.evaluate(node => node.remove());
      await expect(watermark).toHaveCount(1);
      await watermark.evaluate(node => { (node as HTMLElement).style.display = 'none'; });
      await expect(watermark).toBeVisible();

      const fullscreen = page.getByTestId('terminal-fullscreen-btn');
      await expect(fullscreen).toHaveAttribute('aria-pressed', 'false');
      await fullscreen.click();
      await expect(fullscreen).toHaveAttribute('aria-pressed', 'true');
      await fullscreen.click();
      await expect(fullscreen).toHaveAttribute('aria-pressed', 'false');

      await page.evaluate(() => { window.close = () => {}; });
      await page.getByRole('button', { name: 'Disconnect' }).click();
      await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click();
      const fallback = page.getByTestId('session-close-fallback');
      await expect(fallback.getByRole('link', { name: 'Back to Workspace' })).toBeVisible();
      await expect(fallback.getByRole('link')).toHaveCount(4);
      await expectReachableExits(page);
      await fallback.getByRole('link', { name: 'Back to Workspace' }).click();
      await expect(page).toHaveURL(/\/workspace\/home$/);
    });

    test('graphical observe fallback and disabled clipboard', async ({ page }) => {
      let clipboard = 'disabled';
      await page.route('**/api/v1/sessions/s1', r => r.fulfill({ json: { ...session, protocol: 'rdp', clipboard_policy: clipboard } }));
      await page.route('**/sessions/s1/ws-ticket', r => r.fulfill({ json: { ws_ticket: 't', lease_id: 'l1' } }));
      await page.routeWebSocket(/graphical\/l1\/ws/, () => {});
      await page.goto('/connect/s1?mode=observe');
      await expect(page.getByTestId('graphical-observe-fallback').getByRole('link', { name: 'Session Detail' })).toBeVisible();
      await expect(page.getByTestId('terminal-watermark')).toHaveCount(1);
      await page.goto('/connect/s1');
      await expect(page.getByTestId('graphical-clipboard-btn')).toBeDisabled();
      clipboard = 'copy_only';
      await page.reload();
      await page.getByTestId('graphical-clipboard-btn').click();
      await expect(page.getByRole('button', { name: /Send to/i })).toBeDisabled();
    });

    test('graphical disconnect leaves every fallback exit clickable', async ({ page }) => {
      await page.route('**/api/v1/sessions/s1', r => r.fulfill({ json: { ...session, protocol: 'rdp' } }));
      await page.route('**/sessions/s1/ws-ticket', r => r.fulfill({ json: { ws_ticket: 't', lease_id: 'l1' } }));
      await page.routeWebSocket(/graphical\/l1\/ws/, () => {});
      await page.goto('/connect/s1?mode=observe');
      await expect(page.getByTestId('graphical-observe-fallback')).toBeVisible();
      await page.evaluate(() => { window.close = () => {}; });
      // 旁观遮罩覆盖工具栏中心区域，键盘激活即可触达断开按钮。
      await page.getByRole('button', { name: 'Disconnect' }).press('Enter');
      await page.getByRole('dialog').getByRole('button', { name: 'Confirm' }).click();
      await expectReachableExits(page);
      await page.getByTestId('session-close-fallback').getByRole('link', { name: 'Back to Workspace' }).click();
      await expect(page).toHaveURL(/\/workspace\/home$/);
    });

    test('windows domain account is validated and submitted', async ({ page }) => {
      await page.route('**/accounts/vault-capabilities', r => r.fulfill({ json: { vault_provider: 'local', supports_inline_secret: true } }));
      await page.goto('/console/accounts');
      await page.getByRole('button', { name: /Create|New|Add/ }).first().click();
      const drawer = page.getByRole('dialog');
      await expect(page.getByTestId('account-domain-input')).toHaveCount(0);
      await drawer.getByRole('combobox', { name: 'Protocol' }).focus();
      await page.keyboard.press('ArrowDown');
      await page.getByTitle('RDP').click();
      await drawer.getByLabel('Username').fill('CORP\\ops');
      await page.getByTestId('account-domain-input').fill('OTHER');
      await expect(drawer.getByText('conflicts with the AD domain field')).toBeVisible();
      await page.getByTestId('account-domain-input').fill('CORP');
      await expect(page.getByTestId('account-domain-preview')).toContainText('domain CORP · user ops');
    });

    test('fingerprint mismatch and clipboard policy controls', async ({ page }) => {
      const asset = { ...ASSET_FIXTURES[0], clipboard_policy: 'bidirectional', rdp_tls_mode: 'strict' };
      await page.route('**/api/v1/admin/assets/?*', r => r.fulfill({ json: { items: [{ ...asset, labels: [], node_id: null,
        platform: { id: 1, name: 'Windows', category: 'host', asset_type: 'host', protocols: '["ssh","rdp"]', is_active: true } }],
        total: 1, limit: 20, offset: 0 } }));
      await page.route('**/api/v1/admin/assets/101', r => r.fulfill({ json: { ...asset, labels: [], node_id: null, platform: null } }));
      await page.route('**/api/v1/assets/platforms', r => r.fulfill({ json: [
        { id: 1, name: 'Windows', category: 'host', asset_type: 'host', protocols: '["ssh","rdp"]', is_active: true }] }));
      await page.route('**/assets/101/fingerprint', r => r.fulfill({ json: { status: 'changed',
        fingerprint: 'SHA256:oldoldold', presented_fingerprint: 'SHA256:newnewnew' } }));
      await page.goto('/console/assets');
      await page.getByRole('button', { name: 'Edit', exact: true }).click();
      const panel = page.getByTestId('asset-fingerprint-panel');
      await expect(panel.getByTestId('asset-fingerprint-alert')).toContainText('SHA256:oldoldold');
      await expect(panel.getByTestId('asset-fingerprint-alert')).toContainText('SHA256:newnewnew');
      await expect(page.getByTestId('asset-fingerprint-probe-btn')).toBeVisible();
      await page.getByTestId('rdp-tls-segmented').getByText('Skip verification').click();
      await expect(page.getByText('man-in-the-middle attacks')).toBeVisible();
      await page.getByTestId('clipboard-policy-segmented').getByText('Disabled').click();
      await expect(page.getByTestId('clipboard-policy-segmented')).toBeVisible();
    });
  });
}

test('tenant switch off removes the watermark', async ({ page }) => {
  await signIn(page, false);
  await terminal(page);
  await expect(page.getByTestId('terminal-watermark')).toHaveCount(0);
});
