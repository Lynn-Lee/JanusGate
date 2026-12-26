import { expect, test } from '@playwright/test';
import type { AssetDiagnosticReport, GraphicalPlaybackSession, SessionCommandEvent, Team } from '../src/pages/types';
import { ASSET_FIXTURES } from './fixtures';
import { setWave6Preferences, wave6Fixtures } from './wave6-fixtures';

test.beforeEach(async ({ page }) => {
  const state = await wave6Fixtures(page);
  state.loggedIn = true;
  await setWave6Preferences(page, 'light', 'en-US');
  await page.setViewportSize({ width: 1440, height: 900 });
});

const checked = '2026-12-19T00:00:00Z';
const skipped = { status: 'skipped', duration_ms: 0, detail: '为防范 SSRF，控制面跳过对私网或回环地址的直接探测',
  fix_hint: '请通过网关或连接器执行账号校验，验证实际连通性' } as const;
const report: AssetDiagnosticReport = {
  asset_id: 101, status: 'ok', checked_at: checked, total_duration_ms: 12.4,
  steps: [
    { step: 'network', ...skipped },
    { step: 'dns', status: 'ok', duration_ms: 0.1, detail: '地址是 IP，无需解析', fix_hint: null },
    { step: 'port', ...skipped },
    { step: 'auth', status: 'ok', duration_ms: 2, detail: '已有账号通过凭据校验', fix_hint: null },
    { step: 'permission', status: 'ok', duration_ms: 4, detail: '当前用户有连接授权', fix_hint: null }
  ]
};

test('private probes stay informational, and retry shows remediation for an actual failure', async ({ page }) => {
  let fail = false;
  await page.route('**/api/v1/assets/101/diagnose', route => {
    expect(route.request().method()).toBe('POST');
    expect(route.request().postData()).toBeNull();
    return route.fulfill({ json: fail ? { ...report, status: 'fail', steps: report.steps.map(s =>
      s.step === 'auth' ? { ...s, status: 'fail', detail: '账号凭据校验失败', fix_hint: '更新凭据后重新校验' } : s) } : report });
  });
  await page.goto('/console/assets');
  await page.locator('tr[data-row-key="101"]').getByRole('button', { name: 'More actions' }).click();
  await page.getByRole('menuitem', { name: 'Test Connection' }).click();
  await expect(page).toHaveURL(/action=diagnose&assetId=101/);
  await page.reload();
  const drawer = page.getByRole('dialog', { name: /Connection Diagnostics/ });
  await expect(drawer.locator('.ant-alert')).toHaveCount(6);
  await expect(drawer.locator('.ant-alert-success').first()).toContainText('Passed');
  const info = drawer.locator('.ant-alert-info');
  await expect(info).toHaveCount(2);
  for (const step of await info.all()) {
    await expect(step).toContainText('Skipped');
    await expect(step).toContainText(skipped.detail);
    await expect(step).toContainText(skipped.fix_hint);
  }
  await expect(drawer.locator('.ant-alert-error')).toHaveCount(0);
  fail = true;
  await drawer.getByRole('button', { name: 'Run again' }).click();
  await expect(drawer.locator('.ant-alert-error').last()).toContainText('更新凭据后重新校验');
  await expect(drawer.locator('.ant-alert-error').first()).toContainText('Failed');
});

test('the details tab starts diagnosis on demand and preserves a server warning on mobile', async ({ page }) => {
  await page.route('**/admin/assets/101', route => route.fulfill({ json: {
    ...ASSET_FIXTURES[0], node_id: null, platform: null, labels: [], access_mode: 'jit_required', default_account_id: null,
    clipboard_policy: 'bidirectional', rdp_tls_mode: 'strict', rdp_cert_fingerprint: ''
  } }));
  let count = 0;
  await page.route('**/assets/101/diagnose', route => {
    count++;
    return route.fulfill({ json: { ...report, status: 'warn', steps: report.steps.map(step =>
      step.step === 'auth' ? { ...step, status: 'warn', detail: '账号尚未校验', fix_hint: '在账号页执行校验' } : step) } });
  });
  await page.goto('/console/assets?action=detail&assetId=101');
  const tab = page.getByRole('tab', { name: 'Connection Diagnostics' });
  await expect(tab).toBeVisible();
  expect(count).toBe(0);
  await tab.click();
  await page.setViewportSize({ width: 390, height: 844 });
  const panel = page.locator('.jg-diagnostics');
  await expect(panel.locator('.ant-alert-warning')).toHaveCount(2);
  await expect(panel.locator('.ant-alert-info')).toHaveCount(2);
  await expect(panel.locator('.ant-alert-error')).toHaveCount(0);
  expect(await panel.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true);
  expect(count).toBe(1);
});

test('team slug validation, changed fields only, audited disable and enable', async ({ page }) => {
  let team: Team = { id: 'ops', name: 'Operations', tenant_id: 'default', organization_id: 'west', status: 'active', quotas: null };
  await page.route('**/tenancy/teams', route => route.fulfill({ json: { items: [team], total: 1 } }));
  await page.route('**/tenancy/check-slug?*', route => {
    expect(route.request().method()).toBe('GET');
    expect(Object.fromEntries(new URL(route.request().url()).searchParams)).toEqual({ scope: 'team', slug: 'ops' });
    return route.fulfill({ json: { scope: 'team', slug: 'ops', normalized_slug: 'ops', available: false, reason: 'TAKEN' } });
  });
  const patches: unknown[] = [];
  await page.route('**/tenancy/teams/ops', route => {
    expect(route.request().method()).toBe('PATCH');
    const body = route.request().postDataJSON();
    patches.push(body);
    team = { ...team, name: body.name ?? team.name, status: body.status ?? team.status };
    return route.fulfill({ json: team });
  });
  await page.goto('/console/tenancy?tab=teams');
  await page.getByRole('button', { name: 'New Team' }).first().click();
  const drawer = page.getByRole('dialog');
  await drawer.getByLabel('ID', { exact: true }).fill('ops');
  await expect(drawer).toContainText('This ID is taken');
  await drawer.getByRole('button', { name: 'Cancel' }).click();
  const row = page.locator('tr[data-row-key="ops"]');
  await row.getByRole('button', { name: 'Edit' }).click();
  await expect(drawer.getByLabel('Domain')).toHaveCount(0);
  await drawer.getByLabel('Name', { exact: true }).fill('New team');
  await drawer.getByRole('button', { name: 'Save' }).click();
  await expect(row).toContainText('New team');
  await row.getByRole('button', { name: 'Disable' }).click();
  const confirm = drawer.getByRole('button', { name: 'Confirm' });
  await expect(confirm).toBeDisabled();
  await drawer.locator('textarea').fill('  retired  ');
  await confirm.click();
  await row.getByRole('button', { name: 'Enable' }).click();
  await expect(row.getByRole('button', { name: 'Disable' })).toBeVisible();
  expect(patches).toEqual([{ name: 'New team' }, { status: 'disabled', audit_reason: 'retired' }, { status: 'active' }]);
});

test('all typed audit views share URL filters and clear them server-side', async ({ page }) => {
  const filter = { q: 'deploy', actor: 'ops', severity: 'high', result: 'rate_limited',
    start_time: checked, end_time: '2026-12-20T00:00:00Z' };
  const query = new URLSearchParams(filter);
  query.delete('actor');
  await page.goto('/console/audits?tab=operate&category=job&' + query);
  for (const [tab, path] of [['Operation Logs', 'operate-logs'], ['Activity Logs', 'activity-logs'],
    ['File Transfers', 'file-transfers'], ['Password Changes', 'password-changes'], ['Job Logs', 'job-logs'], ['All events', 'events']]) {
    const request = page.waitForRequest(r => new URL(r.url()).pathname === '/api/v1/audits/' + path &&
      new URL(r.url()).searchParams.get('actor') === 'ops');
    if (path === 'operate-logs') await page.getByPlaceholder('Actor', { exact: true }).fill('ops');
    else await page.getByRole('tab', { name: tab, exact: true }).click();
    const sent = await request;
    expect(sent.method()).toBe('GET');
    expect(Object.fromEntries(new URL(sent.url()).searchParams)).toEqual({
      ...filter, ...(path === 'events' ? {} : { limit: '50', offset: '0' })
    });
    await expect(page.getByTestId('audit-filter-chips')).toContainText('ops');
    await expect(page).toHaveURL(/actor=ops/);
  }
  await page.getByRole('tab', { name: 'Job Logs', exact: true }).click();
  const cleared = page.waitForRequest('**/audits/job-logs?limit=50&offset=0');
  await page.getByTestId('audit-filter-clear-all').click();
  await cleared;
  await expect(page).toHaveURL(/\?tab=job$/);
  await expect(page.getByTestId('audit-filter-chips')).toHaveCount(0);
});

const recording = { tenant_id: 'default', session_id: 's1', subject_id: '1', asset_id: '101', account_id: 'ops',
  storage_uri: '', byte_count: 0, content_sha256: '', started_at: checked, ended_at: '2026-12-19T00:01:00Z' };

test('command markers use risk_level and blocked even without a denied command label', async ({ page }) => {
  await page.route('**/session-recordings/1', route => route.fulfill({
    json: { ...recording, id: 1, protocol: 'ssh', status: 'closed', failure_reason: '' }
  }));
  const items: SessionCommandEvent[] = [
    { id: 8, tenant_id: 'default', session_id: 's1', recording_id: 1, sequence: 1, occurred_at: '2026-12-19T00:00:03Z',
      command: 'whoami', output_excerpt: '[denied]', exit_code: 126, risk_level: 'high', blocked: true }
  ];
  await page.route('**/session-recordings/1/commands', route => route.fulfill({ json: { items, total: 1 } }));
  await page.goto('/replay/1?t=3');
  await expect(page.getByRole('slider')).toHaveValue('3000');
  const marker = page.getByTestId('replay-marker-0');
  await expect(marker).toHaveAttribute('data-risk', 'high');
  await expect(marker).toHaveAttribute('data-blocked', 'true');
  await expect(page.locator('.jg-timeline')).toContainText('Blocked');
  await marker.click();
  await expect(page.getByTestId('replay-marker-popover')).toContainText('High risk');
});

test('graphical playback uses server marks, summary and millisecond offsets', async ({ page }) => {
  const body = '4.sync,1.0;4.sync,4.2500;4.sync,5.60000;';
  const meta: GraphicalPlaybackSession = { ...recording, recording_id: 2, protocol: 'rdp', status: 'completed',
    byte_count: body.length, audit_marks: [{ offset_ms: 2500, label: 'whoami', kind: 'command', severity: 'low', summary: '命令执行' }] };
  await page.route('**/session-recordings/2', route => route.fulfill({
    json: { ...recording, byte_count: body.length, id: 2, protocol: 'rdp', status: 'completed', failure_reason: '' }
  }));
  await page.route('**/session-recordings/2/graphical-playback', route => route.fulfill({ json: meta }));
  await page.route('**/session-recordings/2/graphical-content', route => route.fulfill({ body, contentType: 'application/octet-stream' }));
  await page.goto('/replay/2?t=1.5');
  await expect(page.getByRole('slider')).toHaveValue('1500');
  const marker = page.getByTestId('replay-marker-0');
  await expect(marker).toHaveAttribute('data-risk', 'low');
  await marker.click();
  const popover = page.getByTestId('replay-marker-popover');
  await expect(popover).toContainText('whoami');
  await expect(popover).toContainText('命令执行');
  await popover.getByRole('button', { name: 'Jump here' }).click();
  await expect(page.getByRole('slider')).toHaveValue('2500');
});
