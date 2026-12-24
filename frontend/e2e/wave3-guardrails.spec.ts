import { expect, test, type Page } from '@playwright/test';
import { ADMIN_USER, ASSET_FIXTURES, PLATFORM_FIXTURES, installApiFixtures } from './fixtures';

const viewports = [{ width: 1440, height: 900 }, { width: 1024, height: 768 }, { width: 390, height: 844 }];
const routes = [
  '/workspace/home', '/workspace/assets', '/workspace/requests', '/workspace/sessions', '/workspace/profile',
  ...['password', 'mfa', 'keys', 'apikeys', 'sessions'].map(tab => '/workspace/profile?tab=' + tab),
  '/console/overview', '/console/assets', '/console/platforms', '/console/accounts', '/console/approvals',
  '/console/sessions', '/console/users', '/console/audits', '/console/audits/reports',
  '/console/jobs', '/console/jobs?tab=executions', '/console/jobs?tab=playbooks', '/console/jobs?tab=variables',
  '/console/tenancy', '/console/tenancy?tab=teams', '/console/tenancy?tab=projects',
  '/console/ssh-ca', '/console/ssh-ca?tab=trust-bundle', '/console/ssh-ca?tab=certificates',
  ...['general', 'sso', 'zones', 'acl', 'flows', 'templates', 'labels', 'notifications', 'sql-reports']
    .map(section => '/console/settings?section=' + section),
  '/sessions/s1', '/connect/s1', '/replay/1', '/404-check'
];

async function fixtures(page: Page, locale: string, theme: string) {
  const state = await installApiFixtures(page, { ...ADMIN_USER, display_name: 'Admin' });
  await page.addInitScript(({ locale, theme }) => {
    localStorage.setItem('jg.locale', locale);
    localStorage.setItem('jg.theme', theme);
  }, { locale, theme });
  if (locale === 'en-US') {
    await page.route(/\/api\/v1\/(admin\/users|asset-nodes|assets|admin\/assets)\/(\?.*)?$/, async route => {
      const path = new URL(route.request().url()).pathname;
      if (path.endsWith('/users/')) {
        return route.fulfill({ json: { items: [{ ...ADMIN_USER, display_name: 'Admin', auth_type: 'local', is_active: true }], total: 1 } });
      }
      if (path.endsWith('/asset-nodes/')) return route.fulfill({ json: { items: [
        { id: 'root', name: 'Root', is_root: true, parent_id: null, ancestor_ids: [] }
      ], total: 1 } });
      const items = ASSET_FIXTURES.map(a => ({ ...a, description: 'Fixture', labels: [], node_id: null,
        platform: PLATFORM_FIXTURES.find(p => p.id === a.platform_id) }));
      return route.fulfill({ json: path.includes('/admin/') ? { items, total: items.length } : items });
    });
  }
  const session = { id: 's1', asset_id: '101', asset_name: 'edge', protocol: 'ssh', subject_id: '1',
    account_id: 'ops', status: 'active', created_at: '2026-12-19T00:00:00Z', recording_ids: [1] };
  await page.route('**/api/v1/sessions/s1', route => route.fulfill({ json: session }));
  await page.route('**/sessions/s1/recordings', route => route.fulfill({ json: [] }));
  await page.route('**/sessions/s1/ws-ticket', route => route.fulfill({ json: { session_id: 's1', ws_ticket: 'test' } }));
  await page.routeWebSocket(/terminal\/ws/, socket => socket.onMessage(raw => {
    const frame = JSON.parse(String(raw));
    if (frame.type === 'ping') socket.send(JSON.stringify({ type: 'pong', ts: frame.ts }));
  }));
  await page.route('**/session-recordings/1', route =>
    route.fulfill({ json: { ...session, session_id: 's1', started_at: session.created_at } }));
  await page.route('**/session-recordings/1/commands', route => route.fulfill({ json: { items: [] } }));
  await page.route('**/session-recordings/1/cast', route =>
    route.fulfill({ contentType: 'application/x-asciicast', body: '{"version":2}\n[1,"o","ok"]\n' }));
  return state;
}

// Evaluate in the browser, compositing translucent layers before linearizing sRGB.
function inspectPage() {
  const failures = new Set<string>();
  const root = document.documentElement;
  if (root.scrollWidth > root.clientWidth) failures.add('overflow ' + root.scrollWidth);
  if (document.querySelector('.jg-stage') && root.scrollHeight > root.clientHeight) failures.add('double scroll');
  const parse = (value: string) => (value.match(/[\d.]+/g) ?? []).map(Number);
  const over = (color: number[], base: number[]) => {
    const alpha = color[3] ?? 1;
    return base.map((v, i) => v * (1 - alpha) + color[i] * alpha);
  };
  const luminance = (color: number[]) => color.reduce((sum, value, i) => {
    const v = value / 255;
    return sum + [0.2126, 0.7152, 0.0722][i] * (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4);
  }, 0);
  const backgrounds = new Map<Element, number[]>();
  const background = (el: Element): number[] => {
    const cached = backgrounds.get(el);
    if (cached) return cached;
    const parent = el.parentElement ? background(el.parentElement) : [255, 255, 255];
    const result = over(parse(getComputedStyle(el).backgroundColor), parent);
    backgrounds.set(el, result);
    return result;
  };
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node; node = walker.nextNode()) {
    const el = node.parentElement;
    const label = node.textContent?.trim();
    if (!label || !el || !el.checkVisibility({ checkOpacity: true, checkVisibilityCSS: true }) ||
        el.closest('script,style,.xterm-accessibility,.jg-visually-hidden,[hidden]')) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 1 || rect.height <= 1) continue;
    if (/^(nav|common|console|workspace|auth|errors|status|connect|replay)\.[\w.]+$/.test(label)) failures.add(label);
    const style = getComputedStyle(el);
    const bg = background(el);
    const fg = over(parse(style.color), bg);
    const a = luminance(fg);
    const b = luminance(bg);
    const ratio = (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
    const size = parseFloat(style.fontSize);
    const large = size >= 18 || (size >= 14 && Number(style.fontWeight) >= 700);
    const minimum = large && !el.closest('button,a,[role=tab],[role=menuitem]') ? 3 : 4.5;
    if (!Number.isFinite(ratio) || ratio < minimum) {
      failures.add(label.slice(0, 32) + ' ' + ratio.toFixed(2) + ' ' + style.color + ' on ' + bg.map(Math.round));
    }
  }
  for (const el of document.querySelectorAll<HTMLElement>('button,.ant-tabs-tab-btn,.ant-steps-item-title,th')) {
    if (el.clientWidth && el.scrollWidth > el.clientWidth + 1) failures.add('clipped ' + el.innerText.slice(0, 32));
  }
  return [...failures];
}

for (const viewport of viewports) {
  for (const theme of ['light', 'dark']) {
    for (const locale of ['zh-CN', 'en-US']) {
      test('G-06 G-07 ' + [viewport.width, theme, locale].join(' '), async ({ page }, info) => {
        test.setTimeout(150000);
        const errors: string[] = [];
        page.on('pageerror', error => errors.push(error.message));
        await page.setViewportSize(viewport);
        const state = await fixtures(page, locale, theme);
        for (const route of ['/login', ...routes]) {
          state.loggedIn = route !== '/login';
          await page.goto(route);
          const marker = route.startsWith('/connect') ? '.jg-terminal' : route.startsWith('/replay') ? '.jg-term-bar'
            : route === '/404-check' ? '.jg-status-code' : 'main h1';
          await expect(page.locator(marker).first(), route).toBeVisible();
          await expect(page.locator('html')).toHaveAttribute('data-theme', theme);
          await expect(page.locator('.ant-skeleton:visible,.ant-spin-spinning:visible')).toHaveCount(0);
          await page.evaluate(() => document.fonts.ready.then(() => true));
          const issues = await page.evaluate(inspectPage);
          if (locale === 'en-US') {
            const main = await page.locator('main').innerText();
            const unexpected = main.replaceAll('中文', '').match(/\p{Script=Han}+/gu);
            if (unexpected) issues.push('untranslated ' + unexpected.join(', '));
          }
          if (issues.length) errors.push(route + ' ' + issues.join(' / '));
          if (['/console/settings?section=general', '/console/jobs', '/workspace/profile'].includes(route)) {
            await page.screenshot({ path: info.outputPath(route.split(/[/?]/)[2] + '.png'), fullPage: true });
          }
        }
        expect(errors).toEqual([]);
      });
    }
  }
}

test('SAML IdP entity ID is editable on desktop and mobile', async ({ page }, info) => {
  const state = await fixtures(page, 'en-US', 'light');
  state.loggedIn = true;
  for (const viewport of viewports) {
    await page.setViewportSize(viewport);
    await page.goto('/console/settings?section=sso');
    await page.getByRole('tab', { name: 'SAML 2.0' }).click();
    const field = page.getByLabel('IdP Entity ID');
    await field.fill('https://id.example.test/realms/example');
    await expect(field).toHaveValue('https://id.example.test/realms/example');
    await expect(page.getByLabel('SSO URL')).toHaveValue('');
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth)).toBe(true);
    await page.screenshot({ path: info.outputPath('saml-' + viewport.width + '.png'), animations: 'disabled' });
  }
});

test('job periods fit before the fixed actions at 1440px', async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 900 });
  const state = await fixtures(page, 'zh-CN', 'light');
  state.loggedIn = true;
  const items = [24, 168].map(hours => ({
    id: hours, name: '生产集群应用和数据库服务器例行巡检', kind: hours === 24 ? 'playbook' : 'adhoc',
    check_mode: hours === 168, target_asset_ids: [101, 102, 103],
    runas_account_id: 8, enabled: true, interval_seconds: hours * 3600, next_run_at: '2026-12-21T00:00:00Z'
  }));
  await page.route('**/api/v1/assets/', route => route.fulfill({ json: [
    { id: 101, name: 'east-production-application-server-01' },
    { id: 102, name: 'east-production-application-server-02' }
  ] }));
  await page.route('**/api/v1/accounts/', route => route.fulfill({ json: {
    items: [{ id: 8, username: 'production-automation' }], total: 1
  } }));
  await page.route('**/job-center/jobs/', route => route.fulfill({ json: { items, total: items.length } }));
  await page.goto('/console/jobs');
  for (const locale of ['zh-CN', 'en-US']) {
    await expect(page.getByText('production-automation').first()).toBeVisible();
    if (locale === 'en-US') await page.getByRole('button', { name: '语言', exact: true }).click();
    for (const hours of [24, 168]) {
      const name = locale === 'zh-CN' ? `每 ${hours} 小时` : `Every ${hours} h`;
      const period = page.getByRole('cell', { name, exact: true });
      await expect(period).toBeVisible();
      expect(await period.evaluate(cell => {
        const text = document.createRange();
        text.selectNodeContents(cell);
        const actions = cell.closest('tr')!.lastElementChild!;
        return text.getClientRects().length === 1 && cell.scrollWidth <= cell.clientWidth
          && text.getBoundingClientRect().right <= cell.getBoundingClientRect().right
          && actions.previousElementSibling!.getBoundingClientRect().right <= actions.getBoundingClientRect().left + 1;
      })).toBe(true);
    }
    await page.screenshot({ path: info.outputPath(`job-periods-${locale}.png`) });
  }
});

test('G-08 drawers remain mounted through exit, then release focus', async ({ page }) => {
  const state = await fixtures(page, 'en-US', 'light');
  state.loggedIn = true;
  for (const [path, name] of [
    ['/console/accounts', 'Create Account'], ['/workspace/requests', 'New Access Request'],
    ['/console/jobs', 'New Job'], ['/console/settings?section=notifications', 'Create Channel']
  ]) {
    await page.goto(path);
    await page.getByRole('button', { name, exact: true }).first().click();
    const drawer = page.locator('.ant-drawer-open');
    await expect(drawer).toBeVisible();
    await drawer.locator('.ant-drawer-content-wrapper').evaluate(async el => {
      await Promise.all(el.getAnimations().map(animation => animation.finished));
    });
    // Inspect the same node at the transition to open=false, before destroyOnHidden.
    const survived = await drawer.evaluate(root => new Promise<boolean>(resolve => {
      const observer = new MutationObserver(() => {
        if (root.isConnected && root.classList.contains('ant-drawer-open')) return;
        observer.disconnect();
        resolve(root.isConnected && !!root.querySelector('.ant-drawer-content-wrapper'));
      });
      observer.observe(document.body, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
      root.querySelector<HTMLButtonElement>('.ant-drawer-close')!.click();
    }));
    expect(survived, path).toBe(true);
    await expect(page.getByRole('dialog')).toBeHidden();
  }
});

test('Wave 3 execution log, preferences, CA pagination and tenant creation', async ({ page }) => {
  const state = await fixtures(page, 'en-US', 'dark');
  state.loggedIn = true;
  const record = { id: 3, message_id: 'fixture-execution', job_id: 2, status: 'completed',
    queued_at: '2026-12-19T12:00:00Z', requested_by: '1', error_code: null };
  await page.route('**/job-center/executions/', route => route.fulfill({ json: { items: [record], total: 1 } }));
  await page.route('**/job-center/executions/3', route => route.fulfill({ json: {
    ...record, stdout: 'task completed', stderr: 'fixture warning', exit_code: 0, started_at: null, finished_at: null
  } }));
  await page.goto('/console/jobs?tab=executions');
  await page.getByRole('button', { name: 'View Details' }).click();
  await expect(page.getByRole('dialog')).toContainText('task completed');
  const download = page.waitForEvent('download');
  await page.getByRole('button', { name: 'Download log' }).click();
  expect((await download).suggestedFilename()).toBe('execution-3.log');
  await page.goto('/workspace/profile');
  await page.getByRole('combobox', { name: 'Display Timezone' }).fill('Shanghai');
  await page.locator('.ant-select-item-option-content').filter({ hasText: /^Asia\/Shanghai$/ }).first().click();
  await expect.poll(() => state.requests.some(r => r.method === 'PUT' && r.path.endsWith('/preferences'))).toBe(true);
  await page.route('**/ssh-certificates/?*', route => route.fulfill({ json: { total: 21, items: [{
    id: 1, serial: 'fixture-cert', principal: 'ops', account_id: 8, status: 'issued', requested_by: '1'
  }] } }));
  await page.goto('/console/ssh-ca?tab=certificates');
  const second = page.waitForRequest(req => req.url().includes('/ssh-certificates/?limit=20&offset=20'));
  await page.locator('.ant-pagination-item-2').click();
  await second;
  await page.goto('/console/tenancy');
  await page.getByRole('button', { name: 'New Organization' }).first().click();
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('ID', { exact: true }).fill('west');
  await dialog.getByLabel('Name', { exact: true }).fill('West');
  await dialog.getByRole('button', { name: 'Save' }).click();
  await expect(dialog).toBeHidden();
  expect(state.requests.some(r => r.method === 'POST' && r.path.endsWith('/organizations'))).toBe(true);
});


for (const theme of ['light', 'dark']) {
  test('G-07 hover, keyboard focus and active controls ' + theme, async ({ page }) => {
    const state = await fixtures(page, 'en-US', theme);
    state.loggedIn = true;
    for (const [route, label] of [
      ['/console/jobs', 'New Job'], ['/console/tenancy', 'New Organization'],
      ['/console/ssh-ca', 'Create SSH CA'], ['/console/settings?section=notifications', 'Create Channel'],
      ['/workspace/profile?tab=apikeys', 'Create API Key']
    ]) {
      await page.goto(route);
      const control = page.getByRole('button', { name: label, exact: true }).first();
      await expect(control).toBeVisible();
      await expect(page.locator('.ant-skeleton:visible')).toHaveCount(0);
      await control.focus();
      await expect(control).toBeFocused();
      expect(await page.evaluate(inspectPage), route + ' focus').toEqual([]);
      await control.hover();
      await control.evaluate(async el => { await Promise.all(el.getAnimations().map(motion => motion.finished)); });
      expect(await page.evaluate(inspectPage), route + ' hover').toEqual([]);
      await page.mouse.down();
      await control.evaluate(async el => { await Promise.all(el.getAnimations().map(motion => motion.finished)); });
      expect(await page.evaluate(inspectPage), route + ' active').toEqual([]);
      await page.mouse.up();
      await expect(page.getByRole('dialog').first()).toBeVisible();
      await expect(page.locator('.ant-skeleton:visible')).toHaveCount(0);
      expect(await page.evaluate(inspectPage), route + ' form').toEqual([]);
    }
  });
}
