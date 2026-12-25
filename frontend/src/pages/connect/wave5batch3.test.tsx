import { act, render, renderHook, waitFor } from '@testing-library/react';
import { afterEach, expect, test, vi } from 'vitest';
import { parseWindowsAccount } from '../accounts/windowsAccount';
import { useCloseTab } from './CloseFallbackPanel';
import { takeShareToken } from './invitation';
import { shareLink } from './share';
import { WatermarkOverlay } from './WatermarkOverlay';

const auth = vi.hoisted(() => ({ user: { username: 'lynn', watermark_enabled: true } }));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => auth }));
afterEach(() => {
  auth.user.watermark_enabled = true;
  vi.useRealTimers();
});

test('windows account formats match the server rules', () => {
  expect(parseWindowsAccount('CORP\\ops', 'corp')).toEqual({ user: 'ops', domain: 'CORP' });
  expect(parseWindowsAccount('ops@corp.example.com')).toEqual({ user: 'ops', domain: 'corp.example.com' });
  expect(parseWindowsAccount('CORP\\ops', 'OTHER')).toEqual({ error: 'conflict' });
  for (const bad of ['CORP\\ops@x.com', 'ops@corp', 'a*b', '\\ops']) {
    expect(parseWindowsAccount(bad)).toEqual({ error: 'invalid' });
  }
});

test('share tokens live in the fragment and are erased once read', () => {
  const link = shareLink({ session_id: 's1', share_id: 'sh1', share_token: 'tok', participant_user_id: '2',
    status: 'active', expires_at: '', created_at: '' });
  expect(link).toContain('#token=tok');
  expect(link).not.toContain('?token=');
  history.pushState(null, '', new URL(link).pathname + new URL(link).search + new URL(link).hash);
  expect(takeShareToken('sh1')).toBe('tok');
  expect(location.hash).toBe('');
  expect(takeShareToken('sh1')).toBe('tok');
});

test('watermark is restored after removal or restyling and follows the tenant switch', async () => {
  const view = render(<div><WatermarkOverlay sessionId="session-123456" /></div>);
  const find = () => view.container.querySelector<HTMLElement>('[data-testid="terminal-watermark"]');
  expect(find()?.dataset.watermark).toMatch(/^lynn · session- · \d{4}-\d\d-\d\d \d\d:\d\d$/);
  find()!.remove();
  await waitFor(() => expect(find()).not.toBeNull());
  find()!.style.display = 'none';
  find()!.className = '';
  await waitFor(() => expect(find()?.style.display).toBe(''));
  expect(find()?.className).toBe('jg-watermark');
  auth.user.watermark_enabled = false;
  view.rerender(<div><WatermarkOverlay sessionId="session-123456" /></div>);
  expect(find()).toBeNull();
});

test('close fallback appears only when the browser keeps the tab', () => {
  vi.useFakeTimers();
  vi.spyOn(window, 'close').mockImplementation(() => {});
  const hook = renderHook(() => useCloseTab());
  act(() => hook.result.current.closeTab());
  expect(hook.result.current.blocked).toBe(false);
  act(() => { vi.advanceTimersByTime(150); });
  expect(hook.result.current.blocked).toBe(true);
});
