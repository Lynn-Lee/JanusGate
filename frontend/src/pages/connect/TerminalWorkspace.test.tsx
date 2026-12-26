import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { FitAddon } from '@xterm/addon-fit';
import type { Terminal } from '@xterm/xterm';
import type { SessionRecord } from '../types';
import { openFittedTerminal } from './terminalFit';
import TerminalWorkspace from './TerminalWorkspace';

const auth = vi.hoisted(() => ({
  api: { get: vi.fn(), post: vi.fn() }, user: { id: 1, menu_permissions: ['sessions'], watermark_enabled: false }
}));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => auth }));
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks(); vi.clearAllMocks(); });

it('fits only measurable hosts, debounces resizes and cancels pending fits on disposal', () => {
  vi.useFakeTimers();
  const fit = vi.spyOn(FitAddon.prototype, 'fit');
  const host = document.createElement('div');
  const element = document.createElement('div');
  document.body.append(host);
  host.append(element);
  let width = 239, height = 160;
  Object.defineProperties(host, { clientWidth: { get: () => width }, clientHeight: { get: () => height } });
  const term = { element, _core: { _renderService: { hasRenderer: () => true } },
    loadAddon: vi.fn(), open: vi.fn(), dispose: vi.fn() };
  const fitted = openFittedTerminal(term as unknown as Terminal, host);
  expect(fit).not.toHaveBeenCalled();
  width = 240;
  height = 159;
  fitted.resize();
  vi.advanceTimersByTime(120);
  expect(fit).not.toHaveBeenCalled();
  height = 160;
  fitted.resize();
  vi.advanceTimersByTime(119);
  fitted.resize();
  vi.advanceTimersByTime(119);
  expect(fit).not.toHaveBeenCalled();
  vi.advanceTimersByTime(1);
  expect(fit).toHaveBeenCalledOnce();
  fitted.resize();
  fitted.dispose();
  vi.advanceTimersByTime(120);
  expect(fit).toHaveBeenCalledOnce();
  expect(term.dispose).toHaveBeenCalledOnce();
  host.remove();
});

const sessions = Array.from({ length: 9 }, (_, i) => ({
  id: 's' + i, asset_name: 'host-' + i, account_id: 'ops', protocol: 'ssh', status: 'active',
  created_at: new Date().toISOString()
} as SessionRecord));

it('keeps inactive panels mounted, isolates observe mode and enforces the eight tab limit', async () => {
  auth.api.get.mockResolvedValue({ items: sessions });
  auth.api.post.mockReturnValue(new Promise(() => {}));
  render(<MemoryRouter><TerminalWorkspace session={sessions[0]} observe /></MemoryRouter>);
  expect(screen.queryByTestId('terminal-tab-bar')).toBeNull();
  const button = () => screen.getByTestId('terminal-tab-add');
  const split = screen.getByTestId('terminal-split-toggle');
  fireEvent.click(split);
  expect(screen.getByTestId('terminal-pane-1')).toHaveTextContent('选择已有标签');
  const original = screen.getByTestId('terminal-pane-0');
  for (let i = 1; i < 8; i++) {
    fireEvent.click(button());
    const choice = await screen.findByRole('button', { name: new RegExp('host-' + i) });
    fireEvent.click(choice);
    await waitFor(() => expect(screen.getByTestId('terminal-tab-s' + i)).toHaveAttribute('aria-selected', 'true'));
    expect(document.querySelectorAll('main')).toHaveLength(1);
    expect(screen.getByRole('tab', { selected: true })).toHaveAttribute('aria-controls', 'terminal-panel-s' + i);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  }
  expect(button()).toBeDisabled();
  fireEvent.keyDown(screen.getByRole('tab', { selected: true }), { key: 'ArrowLeft' });
  expect(screen.getByTestId('terminal-tab-s6')).toHaveFocus();
  fireEvent.keyDown(screen.getByRole('tab', { selected: true }), { key: 'End' });
  expect(screen.getByTestId('terminal-tab-s7')).toHaveFocus();
  expect(screen.getByTestId('terminal-tab-s0')).toHaveTextContent('旁观');
  fireEvent.click(screen.getByTestId('terminal-tab-s0'));
  expect(screen.getByTestId('terminal-pane-0')).toBe(original);
  expect(screen.getByTestId('terminal-sftp-btn')).toBeDisabled();
  expect(auth.api.post).toHaveBeenCalledTimes(8);
  fireEvent.click(screen.getByRole('button', { name: '关闭标签 host-7' }));
  expect(screen.queryByTestId('terminal-tab-s7')).toBeNull();
  expect(screen.queryByTestId('terminal-pane-1')).toBeNull();
  expect(screen.getByTestId('terminal-pane-0')).toBe(original);
  fireEvent.click(screen.getByTestId('terminal-split-toggle'));
  expect(screen.getByTestId('terminal-pane-1')).toBeVisible();
  expect(screen.getByTestId('terminal-tab-s0')).toHaveAttribute('aria-selected', 'true');
  expect(button()).toBeEnabled();
});
