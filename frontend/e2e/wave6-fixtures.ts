import type { Page } from '@playwright/test';
import { ADMIN_USER, installApiFixtures } from './fixtures';

const session = { id: 's1', asset_id: '101', asset_name: 'edge', protocol: 'ssh', subject_id: '1', account_id: 'ops',
  status: 'active', created_at: '2026-12-19T00:00:00Z', recording_ids: [1] };

export async function setWave6Preferences(page: Page, theme: string, locale?: string) {
  await page.addInitScript(({ theme, locale }) => {
    if (locale) localStorage.setItem('jg.locale', locale);
    localStorage.setItem('jg.theme', theme);
  }, { theme, locale });
}

export async function wave6Fixtures(page: Page) {
  const state = await installApiFixtures(page, { ...ADMIN_USER, display_name: 'Admin' });
  await page.route('**/api/v1/sessions/s1', r => r.fulfill({ json: session }));
  await page.route('**/sessions/s1/recordings', r => r.fulfill({ json: [] }));
  await page.route('**/sessions/s1/ws-ticket', r => r.fulfill({ json: { ws_ticket: 't', terminal_mode: 'raw_pty' } }));
  await page.routeWebSocket(/terminal\/ws/, socket => socket.onMessage(raw => {
    const text = String(raw);
    if (!text.startsWith('{')) return;
    const frame = JSON.parse(text);
    if (frame.type === 'ping') socket.send(JSON.stringify({ type: 'pong', ts: frame.ts }));
  }));
  await page.route('**/session-recordings/1', r =>
    r.fulfill({ json: { ...session, session_id: 's1', started_at: session.created_at } }));
  await page.route('**/session-recordings/1/commands', r => r.fulfill({ json: { items: [
    { command: 'whoami', occurred_at: '2026-12-19T00:00:03Z', exit_code: 0 },
    { command: 'cat /missing', occurred_at: '2026-12-19T00:00:20Z', exit_code: 1 },
    { command: '[denied]', occurred_at: '2026-12-19T00:00:41Z', exit_code: null }
  ] } }));
  await page.route('**/session-recordings/1/cast', r => r.fulfill({
    contentType: 'application/x-asciicast', body: '{"version":2}\n[3,"o","whoami"]\n[60,"o","done"]\n' }));
  return state;
}
