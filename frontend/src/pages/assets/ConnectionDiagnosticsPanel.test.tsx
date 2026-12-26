import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, expect, it, vi } from 'vitest';
import { ConnectionDiagnosticsPanel } from './ConnectionDiagnosticsPanel';

const api = vi.hoisted(() => ({ request: vi.fn(), permissions: ['assets:test'] }));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ api, user: { permissions: api.permissions } }) }));
beforeEach(() => { api.request.mockReset(); api.permissions = ['assets:test']; });

it('blocks a direct link without assets:test', () => {
  api.permissions = ['assets:write'];
  render(<ConnectionDiagnosticsPanel assetId={7} />);
  expect(screen.getByText('缺少操作权限')).toBeVisible();
  expect(api.request).not.toHaveBeenCalled();
});

it('does not downgrade permission errors to a basic probe', async () => {
  api.request.mockRejectedValueOnce(Object.assign(new Error('Forbidden'), { status: 403 }));
  render(<ConnectionDiagnosticsPanel assetId={7} />);
  expect(await screen.findByText('Forbidden')).toBeVisible();
  expect(api.request).toHaveBeenCalledOnce();
});

it.each([404, 501])('uses the legacy POST only when diagnosis is unsupported (%s)', async status => {
  api.request.mockRejectedValueOnce({ status }).mockResolvedValueOnce({ reachable: true, error: '' });
  render(<ConnectionDiagnosticsPanel assetId={7} />);
  expect(await screen.findByText(/基础连通性测试/)).toBeVisible();
  expect(api.request.mock.calls.map(([path, init]) => [path, init.method])).toEqual([
    ['/api/v1/assets/7/diagnose', 'POST'], ['/api/v1/assets/test-connection?asset_id=7', 'POST']
  ]);
});

it('cancels in flight and ignores late errors without starting a fallback', async () => {
  let reject!: (error: unknown) => void;
  api.request.mockImplementation(() => new Promise((_, fail) => { reject = fail; }));
  render(<ConnectionDiagnosticsPanel assetId={7} />);
  await waitFor(() => expect(api.request).toHaveBeenCalledOnce());
  fireEvent.click(screen.getByRole('button', { name: /取\s*消/ }));
  expect(api.request.mock.calls[0][1].signal.aborted).toBe(true);
  reject({ status: 404 });
  expect(await screen.findByText('诊断已取消')).toBeVisible();
  expect(api.request).toHaveBeenCalledOnce();
});
