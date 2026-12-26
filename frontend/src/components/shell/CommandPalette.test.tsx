import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { navigation } from './navConfig';
import { CommandPalette } from './CommandPalette';
import { useAssetSearch, useCommandPalette } from './useCommandPalette';

const auth = vi.hoisted(() => ({ api: { get: vi.fn() }, user: {
  id: 1, username: 'test', email: '', display_name: '', is_superuser: false, totp_enabled: false, menu_permissions: ['sessions']
} }));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => auth }));
afterEach(() => { vi.useRealTimers(); vi.clearAllMocks(); });

it.each(['input', 'textarea', '[contenteditable]', '.xterm', '.jg-term-stage', '.jg-terminal'])(
  'never consumes shortcuts within %s', selector => {
    const { result } = renderHook(useCommandPalette);
    const parent = document.createElement(selector.startsWith('.') || selector.startsWith('[') ? 'div' : selector);
    if (selector.startsWith('.')) parent.className = selector.slice(1);
    if (selector.startsWith('[')) parent.setAttribute('contenteditable', 'true');
    document.body.append(parent);
    parent.tabIndex = 0;
    parent.focus();
    expect(fireEvent.keyDown(parent, { key: 'k', ctrlKey: true })).toBe(true);
    expect(fireEvent.keyDown(window, { key: 'K', metaKey: true })).toBe(true);
    expect(result.current.open).toBe(false);
    parent.remove();
    expect(fireEvent.keyDown(window, { key: 'k', metaKey: true })).toBe(false);
    expect(result.current.open).toBe(true);
  });

it.each(['ant-modal-wrap', 'ant-modal-wrap ant-modal-confirm-wrap', 'ant-drawer ant-drawer-open'])(
  'keeps the shortcut inactive while %s is open', className => {
    const { result } = renderHook(useCommandPalette);
    const view = render(<div className={className}><button>Cancel</button></div>);
    const button = screen.getByRole('button');
    button.focus();
    fireEvent.keyDown(button, { key: 'k', metaKey: true });
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(result.current.open).toBe(false);
    view.rerender(<div className={className} style={{ display: 'none' }} />);
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(result.current.open).toBe(true);
  });

it('debounces searches and ignores late responses for earlier queries', async () => {
  vi.useFakeTimers();
  let resolve!: (value: unknown) => void;
  auth.api.get.mockReturnValueOnce(new Promise(done => { resolve = done; })).mockResolvedValueOnce([{ name: 'new' }]);
  const hook = renderHook(useAssetSearch, { initialProps: 'o' });
  hook.rerender('old');
  await act(() => vi.advanceTimersByTimeAsync(299));
  expect(auth.api.get).not.toHaveBeenCalled();
  await act(() => vi.advanceTimersByTimeAsync(1));
  hook.rerender('new');
  await act(() => vi.advanceTimersByTimeAsync(300));
  await act(async () => resolve([{ name: 'old' }]));
  expect(hook.result.current.items).toEqual([{ name: 'new' }]);
  expect(auth.api.get).toHaveBeenCalledTimes(2);
});

it('filters unavailable routes and wraps keyboard navigation without asset permission', async () => {
  const close = vi.fn();
  render(<MemoryRouter><CommandPalette open onClose={close} nav={navigation(auth.user, [])} /></MemoryRouter>);
  const input = await screen.findByTestId('command-palette-input');
  expect(screen.getByRole('dialog', { name: '搜索资产和命令' })).toHaveAttribute('aria-labelledby');
  expect(screen.queryByText('新建资产')).toBeNull();
  const options = screen.getAllByRole('option');
  fireEvent.keyDown(input, { key: 'ArrowUp' });
  expect(input).toHaveAttribute('aria-activedescendant', options.at(-1)!.id);
  fireEvent.keyDown(input, { key: 'ArrowDown' });
  expect(input).toHaveAttribute('aria-activedescendant', options[0].id);
  fireEvent.keyDown(input, { key: 'Enter' });
  expect(close).toHaveBeenCalledOnce();
  expect(auth.api.get).not.toHaveBeenCalled();
});
