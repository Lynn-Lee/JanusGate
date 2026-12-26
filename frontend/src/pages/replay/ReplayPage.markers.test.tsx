import { App } from 'antd';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, expect, test, vi } from 'vitest';
import ReplayPage from './ReplayPage';
import { linkedTime, nearestMarker, riskOf, type Marker, type Playback } from './player';

const playback = vi.hoisted(() => ({ value: undefined as unknown }));
vi.mock('./player', async importOriginal => ({
  ...await importOriginal<typeof import('./player')>(),
  loadPlayback: async () => playback.value,
  mountPlayer: (_: unknown, __: unknown, loaded: (ms: number) => void) => {
    queueMicrotask(() => loaded(60000));
    return { seek() {}, dispose() {} };
  }
}));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ api: {}, user: { username: 'u' } }) }));
vi.mock('../connect/WatermarkOverlay', () => ({ WatermarkOverlay: () => null }));

const markers: Marker[] = [
  { ms: 3000, label: 'ls', kind: 'command', code: 0 },
  { ms: 20000, label: 'false', kind: 'alert', code: 1 },
  { ms: 41000, label: '[denied]', kind: 'alert', code: null },
  { ms: 50000, label: '', kind: 'mark' }
];
const media = (items: Marker[]) => ({
  record: { protocol: 'ssh', session_id: 's1', asset_id: '1', account_id: 'ops', asset_name: 'web', started_at: '2026-12-01T00:00:00Z' },
  graphics: false, commandOnly: false, frames: [], markers: items
}) as Playback;

const open = (url: string, items = markers) => {
  playback.value = media(items);
  render(<App><MemoryRouter initialEntries={[url]}><Routes><Route path="/replay/:id" element={<ReplayPage />} /></Routes></MemoryRouter></App>);
};

beforeEach(() => vi.restoreAllMocks());

test('server risk takes precedence over text and exit code and blocked is shown separately', async () => {
  open('/replay/7?t=3', [
    { ...markers[0], label: 'echo blocked', risk: 'medium', blocked: false },
    { ...markers[1], risk: 'low', blocked: false },
    { ...markers[2], risk: 'high', blocked: true },
    { ms: 50000, kind: 'command', label: 'whoami', risk: 'low', blocked: false }
  ]);
  expect(await screen.findByTestId('replay-marker-0')).toHaveAttribute('data-risk', 'medium');
  expect(screen.getByTestId('replay-marker-1')).toHaveAttribute('data-risk', 'low');
  expect(screen.getByRole('button', { name: '00:50 whoami' })).toBeVisible();
  expect(document.querySelector('.jg-timeline')).toHaveTextContent('中危');
  expect(document.querySelector('.jg-timeline')).toHaveTextContent('已拦截');
  expect(document.querySelector('.jg-timeline')).toHaveTextContent('高危');
});

test('infers risk, parses ?t= seconds and picks the nearest event', () => {
  expect(markers.map(riskOf)).toEqual(['normal', 'high', 'critical', 'normal']);
  expect([null, '12', '1.5', '-3', 'abc', '999', '', 'Infinity'].map(v => linkedTime(v, 60000)))
    .toEqual([null, 12000, 1500, 0, 0, 60000, 0, 60000]);
  expect(nearestMarker(markers, 19000)).toBe(1);
  expect(nearestMarker([], 0)).toBe(-1);
});

test('seeks to the linked second, highlights the nearest event and copies a new link', async () => {
  const user = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue();
  open('/replay/7?t=19');
  await waitFor(() => expect(screen.getByRole('slider')).toHaveValue('19000'));
  const current = document.querySelector('.jg-timeline [aria-current="true"]');
  expect(current).toHaveTextContent('false');
  expect(screen.getByTestId('replay-marker-2')).toHaveAttribute('data-risk', 'critical');
  await user.click(screen.getByTestId('replay-copy-deeplink-btn'));
  expect(write).toHaveBeenCalledWith(location.origin + '/replay/7?t=19');
  expect(await screen.findByText('已复制 00:19 时间点链接')).toBeInTheDocument();
});

test('labels legacy marks as degraded and jumps from the popover', async () => {
  open('/replay/7');
  await waitFor(() => expect(screen.getByRole('slider')).toHaveAttribute('max', '60000'));
  await userEvent.click(screen.getByTestId('replay-marker-3'));
  const popover = await screen.findByTestId('replay-marker-popover');
  expect(popover).toHaveTextContent('审计标记 @ 00:50');
  expect(popover).toHaveTextContent('降级');
  await userEvent.click(screen.getByRole('button', { name: '跳转到此处' }));
  expect(screen.getByRole('slider')).toHaveValue('50000');
});

test('shows an empty timeline without blocking playback', async () => {
  open('/replay/7', []);
  expect(await screen.findByText('暂无时间轴标记')).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole('button', { name: '播放' })).toBeEnabled());
});
