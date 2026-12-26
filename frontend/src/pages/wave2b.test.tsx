import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, afterEach, test, expect, vi } from 'vitest';
import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import App from '../App';
import type { ApiClient } from '../api/client';
import { loadPlayback } from './replay/player';
import { clock } from './connect/transport';
import { fullPageAsyncTimeout } from '../test/warmPages';

const session = {
  id: 'id1',
  subject_id: '2',
  subject_username: 'ops',
  account_id: 'root',
  asset_id: '11',
  protocol: 'ssh',
  asset_name: 'Audit host',
  status: 'active',
  created_at: '2026-12-19T11:23:22Z'
};
const viewer = {
  id: 2,
  username: 'ops',
  permissions: ['sessions:connect', 'audit:read', 'sessions:manage'],
  menu_permissions: ['sessions', 'audits', 'workflows']
};
const sends = vi.fn();
class Socket {
  static OPEN = 1;
  readyState = 1;
  send = sends;
  close = vi.fn();
  onopen?: () => void;
  onmessage?: (e: MessageEvent) => void;
  onclose?: (e: CloseEvent) => void;
  constructor(readonly url: string) {
    sockets.push(this);
    queueMicrotask(() => this.onopen?.());
  }
}
const sockets: Socket[] = [];
const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
  const path = String(input);
  if (path.endsWith('/token/refresh')) return Response.json({ access_token: 'memory' });
  if (path.endsWith('/auth/me')) return Response.json(viewer);
  if (path.endsWith('/sessions/id1')) return Response.json(session);
  if (path.endsWith('/session-recordings/11'))
    return Response.json({ ...session, session_id: 'id1', started_at: session.created_at });
  if (path.endsWith('/11/cast')) return Response.json({}, { status: 404 });
  if (path.endsWith('/shares/invite/join')) return Response.json({ join_id: 'join-1', session_id: 'id1', ws_ticket: 'once-only' });
  if (path.endsWith('/ws-ticket')) return Response.json({ ws_ticket: 'once' });
  if (path.endsWith('/online-sessions')) return Response.json({ items: [session], total: 1 });
  if (path.includes('/admin/sessions/'))
    return Response.json({ items: [{ ...session, status: 'closed', recording_ids: [5] }], total: 1 });
  if (init?.method === 'POST') return Response.json({});
  return Response.json({ items: [], total: 0 });
});
fullPageAsyncTimeout();
beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('jg.locale', 'en-US');
  fetchMock.mockClear();
  sends.mockClear();
  sockets.length = 0;
  vi.stubGlobal('fetch', fetchMock);
  vi.stubGlobal('WebSocket', Socket);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});
function open(path: string) {
  history.pushState(null, '', path);
  return render(<App />);
}

test.each(['/connect/id1', '/replay/11'])('fits only a mounted, measurable terminal on %s', async (path) => {
  let resize: (() => void) | undefined;
  let width = 0, height = 600;
  const core: { _renderService?: { hasRenderer: () => boolean } } = {
    _renderService: { hasRenderer: () => true }
  };
  const element = document.createElement('div');
  vi.spyOn(Terminal.prototype, 'open').mockImplementation(function (this: Terminal, host) {
    Object.assign(this, { element, _core: core });
    Object.defineProperties(host, { clientWidth: { get: () => width }, clientHeight: { get: () => height } });
    host.append(element);
  });
  vi.stubGlobal('ResizeObserver', class {
    constructor(private callback: () => void) {}
    observe(el: Element) {
      if (el.classList.contains('jg-terminal')) resize = this.callback;
    }
    disconnect() {}
    unobserve() {}
  });
  const fit = vi.spyOn(FitAddon.prototype, 'fit').mockImplementationOnce(() => {
    throw new TypeError("Cannot read properties of undefined (reading 'dimensions')");
  });
  // Wait beyond the 120 ms resize debounce before checking each independent measurement.
  const frame = () => new Promise(resolve => setTimeout(resolve, 150));
  const view = open(path);
  await waitFor(() => expect(resize).toBeDefined());
  await frame();
  expect(fit).not.toHaveBeenCalled();
  width = 800;
  core._renderService = undefined;
  resize!();
  await frame();
  expect(fit).not.toHaveBeenCalled();
  core._renderService = { hasRenderer: () => false };
  resize!();
  await frame();
  expect(fit).not.toHaveBeenCalled();
  core._renderService = { hasRenderer: () => true };
  height = 0;
  resize!();
  await frame();
  expect(fit).not.toHaveBeenCalled();
  height = 600;
  const parent = element.parentElement!;
  element.remove();
  resize!();
  await frame();
  expect(fit).not.toHaveBeenCalled();
  parent.append(element);
  resize!();
  await frame();
  resize!();
  await frame();
  expect(fit).toHaveBeenCalledTimes(2);
  resize!();
  view.unmount();
  resize!();
  await frame();
  expect(fit).toHaveBeenCalledTimes(2);
});

test('authorization failure is distinct from administrator termination', async () => {
  open('/connect/id1');
  await screen.findByText('REC');
  act(() => sockets[0].onclose?.(new CloseEvent('close', { code: 4403 })));
  expect(screen.getByRole('status')).toHaveTextContent('Authorization expired or denied');
});

test('a refreshed observation needs a new invitation', async () => {
  open('/connect/id1?mode=share&shareId=spent');
  expect(await screen.findByText(/ask the owner for a new link/)).toBeVisible();
  expect(sockets).toHaveLength(0);
});

test('join exchanges the invitation for a distinct first-frame ticket', async () => {
  open('/workspace/sessions');
  fireEvent.click(await screen.findByRole('button', { name: 'Join Shared Session' }));
  fireEvent.change(await screen.findByPlaceholderText('Share ID'), { target: { value: 'invite' } });
  const token = await screen.findByPlaceholderText('Share Token');
  expect(sockets).toHaveLength(0);
  fireEvent.change(token, { target: { value: 'temporary-share' } });
  fireEvent.click(screen.getByRole('button', { name: 'Join as Observer' }));
  await waitFor(() => expect(sockets).toHaveLength(1));
  expect(sockets[0].url).toMatch(/\/joins\/join-1\/ws$/);
  expect(sends).toHaveBeenCalledWith(JSON.stringify({ type: 'auth', ticket: 'once-only' }));
  expect(location.href).not.toContain('temporary-share');
  expect(Array.from({ length: localStorage.length }, (_, i) => localStorage.getItem(localStorage.key(i)!)))
    .not.toContain('temporary-share');
  expect(screen.queryByLabelText('Share Token')).toBeNull();
});

test('restores the terminal without loading the shell, guards dangerous single-line paste and stops on termination', async () => {
  const view = open('/connect/id1?protocol=rdp');
  expect(await screen.findByText('REC')).toBeVisible();
  expect(document.querySelector('.jg-shell')).toBeNull();
  expect(sockets[0].url).toMatch(/\/sessions\/id1\/terminal\/ws$/);
  expect(sends).toHaveBeenCalledWith(JSON.stringify({ type: 'auth', ticket: 'once' }));
  expect(location.href).not.toContain('once');
  expect(sends).toHaveBeenCalledWith(expect.stringContaining('"resize"'));
  const host = document.querySelector('.jg-terminal')!;
  fireEvent.paste(host, { clipboardData: { getData: () => 'shutdown' } });
  expect(await screen.findByText('Potentially Dangerous Command Detected')).toBeVisible();
  expect(sends).not.toHaveBeenCalledWith(expect.stringContaining('shutdown'));
  fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  fireEvent.click(screen.getByRole('button', { name: 'Search terminal output' }));
  const search = screen.getByRole('textbox', { name: 'Search terminal output' });
  fireEvent.change(search, { target: { value: 'log' } });
  fireEvent.click(screen.getByRole('button', { name: 'Regular expression' }));
  fireEvent.keyDown(search, { key: 'Enter' });
  fireEvent.keyDown(search, { key: 'Escape' });
  act(() => {
    sockets[0].onmessage?.(new MessageEvent('message', { data: JSON.stringify({ type: 'output', data: 'sample output' }) }));
    sockets[0].onclose?.(new CloseEvent('close', { code: 4410 }));
  });
  expect(host).toHaveTextContent('sample output');
  expect(screen.getByRole('status')).toHaveTextContent('Session terminated by an administrator');
  expect(screen.getByRole('button', { name: 'Reconnect' })).toBeDisabled();
  view.unmount();
  expect(sockets[0].close).toHaveBeenCalled();
});

test('unexpected disconnect exchanges a new ticket on manual retry and never leaks the address', async () => {
  open('/connect/id1');
  await screen.findByText('REC');
  act(() => sockets[0].onclose?.(new CloseEvent('close', { code: 1006 })));
  fireEvent.click(screen.getByRole('button', { name: 'Stop retrying' }));
  fireEvent.click(screen.getAllByRole('button', { name: 'Reconnect' })[0]);
  await waitFor(() => expect(sockets).toHaveLength(2));
  expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('ws-ticket'))).toHaveLength(2);
  expect(localStorage.getItem('jg.terminal.fontSize')).toBe('14');
});

test('force terminate submits the operator reason and history uses server pagination', async () => {
  open('/console/sessions');
  fireEvent.click(await screen.findByRole('button', { name: 'Force Terminate' }));
  const dialog = await screen.findByRole('dialog');
  const confirm = within(dialog).getByRole('button', { name: 'Force Terminate' });
  expect(confirm).toBeDisabled();
  fireEvent.change(within(dialog).getByLabelText('Reason'), { target: { value: '  incident 7  ' } });
  fireEvent.click(confirm);
  await waitFor(() =>
    expect(fetchMock).toHaveBeenCalledWith(
      '/api/v1/sessions/id1/terminate',
      expect.objectContaining({ body: JSON.stringify({ reason: 'incident 7' }) })
    )
  );
  fireEvent.click(screen.getByRole('tab', { name: 'Session History' }));
  expect(await screen.findByRole('button', { name: 'Replay' })).toBeVisible();
  expect(fetchMock).toHaveBeenCalledWith(expect.stringContaining('status=history'), expect.anything());
});

test('gates the full-screen route before contacting the session API', async () => {
  vi.stubGlobal('fetch', async (input: RequestInfo | URL, init?: RequestInit) =>
    String(input).endsWith('/auth/me') ? Response.json({ ...viewer, menu_permissions: ['audits'] }) : fetchMock(input, init)
  );
  open('/connect/id1');
  expect(await screen.findByText('403')).toBeVisible();
  expect(location.pathname).toBe('/connect/id1');
  expect(fetchMock.mock.calls.some(([url]) => String(url).includes('/sessions/id1'))).toBe(false);
});

test('plays only output frames, preserves command offsets and never falls back on authorization errors', async () => {
  const record = { ...session, started_at: session.created_at };
  const api = {
    get: vi.fn(async (path: string) =>
      path.endsWith('commands')
        ? { items: [{ command: 'status', output_excerpt: 'ok', occurred_at: '2026-12-19T11:23:24Z' }] }
        : record
    ),
    getBlob: vi.fn().mockResolvedValue({ text: async () => '{"version":2}\n[0,"i","in"]\n[2,"o","ok"]' })
  };
  const load = () => loadPlayback(api as unknown as ApiClient, '11');
  const player = await load();
  expect(player.frames).toEqual([{ ms: 2000, text: 'ok' }]);
  expect(player.markers[0].ms).toBe(2000);
  expect(clock(3661000, true)).toBe('01:01:01');
  api.getBlob.mockResolvedValueOnce({ text: async () =>
    '{"version":2,"width":101,"height":34}\n[0,"o","\\u001b[2J"]\n[0.25,"r","123x45"]\n[1,"o","中文"]\n' });
  const cast = await load();
  expect(cast.size).toEqual({ cols: 101, rows: 34 });
  expect(cast.frames).toEqual([
    { ms: 0, text: '\x1b[2J' }, { ms: 250, text: '', size: { cols: 123, rows: 45 } }, { ms: 1000, text: '中文' }
  ]);
  api.getBlob.mockRejectedValueOnce({ status: 403 });
  await expect(load()).rejects.toMatchObject({ status: 403 });
  api.getBlob.mockRejectedValueOnce({ status: 404 });
  expect((await load()).commandOnly).toBe(true);
});
