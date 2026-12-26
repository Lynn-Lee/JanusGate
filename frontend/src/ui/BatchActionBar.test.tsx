import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { runBatch } from '../hooks/runBatch';
import { BatchActionBar } from './BatchActionBar';

it('hides empty selections, reports skipped rows and locks while submitting', () => {
  const clear = vi.fn();
  const actions = [{ key: 'delete', label: 'Delete', onClick: vi.fn() }];
  const bar = (count: number, eligible: number, busy?: string) =>
    <BatchActionBar {...{ count, eligible, busy, clear, actions }} />;
  const view = render(bar(0, 0));
  expect(screen.queryByTestId('batch-action-bar')).toBeNull();
  view.rerender(bar(3, 0));
  expect(screen.getByTestId('batch-action-delete')).toBeDisabled();
  view.rerender(bar(3, 2, 'delete'));
  expect(screen.getByTestId('batch-action-bar')).toHaveTextContent('2 项可执行，跳过 1 项');
  expect(screen.getByText('取消选择').closest('button')).toBeDisabled();
  view.rerender(bar(3, 2));
  fireEvent.click(screen.getByText('取消选择'));
  expect(clear).toHaveBeenCalledOnce();
});

it.each([404, 405])('limits fallback concurrency to four on %s and preserves failures', async status => {
  let busy = 0, peak = 0;
  const rows = Array.from({ length: 11 }, (_, id) => ({ id }));
  const single = vi.fn(async ({ id }) => {
    peak = Math.max(peak, ++busy);
    await Promise.resolve();
    busy--;
    if (id === 6) throw Object.assign(new Error('failure'), { requestId: 'req-6' });
  });
  const result = await runBatch(rows, single, () => Promise.reject({ status }));
  expect(peak).toBe(4);
  expect(single).toHaveBeenCalledTimes(11);
  expect(result.succeeded).toHaveLength(10);
  expect(result.failed).toMatchObject([{ id: '6', request_id: 'req-6' }]);
});

it('never replays ambiguous errors, or counts omitted ids as successes', async () => {
  const single = vi.fn();
  const rows = [{ id: 1 }, { id: 2 }];
  await expect(runBatch(rows, single, () => Promise.reject({ status: 500 }))).rejects.toEqual({ status: 500 });
  const report = await runBatch(rows, single, async () => ({ succeeded: ['2'], failed: [] }));
  expect(report.failed).toMatchObject([{ id: '1' }]);
  expect(report.succeeded).toEqual(['2']);
  expect(single).not.toHaveBeenCalled();
});
