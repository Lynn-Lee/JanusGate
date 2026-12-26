import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { runBatch } from '../hooks/runBatch';
import { useBatchActions } from '../hooks/useBatchActions';
import { BatchActionBar } from './BatchActionBar';

vi.mock('../auth/AuthContext', () => ({ useAuth: () => ({ api: {} }) }));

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

it('blocks over 100 eligible rows without truncating the selection', () => {
  const onClick = vi.fn();
  const bar = (eligible: number) => <BatchActionBar count={101} eligible={eligible} clear={vi.fn()}
    actions={[{ key: 'delete', label: 'Delete', onClick }]} />;
  const view = render(bar(101));
  expect(screen.getByRole('alert')).toHaveTextContent('100');
  const button = screen.getByTestId('batch-action-delete');
  expect(button).toBeDisabled();
  fireEvent.click(button);
  expect(onClick).not.toHaveBeenCalled();
  view.rerender(bar(100));
  expect(screen.queryByRole('alert')).toBeNull();
  expect(button).toBeEnabled();
});

it('prunes missing keys permanently and clears selection when leaving an actionable tab', () => {
  const rows = [{ id: 1 }, { id: 2 }];
  const { result, rerender } = renderHook(({ items, enabled }) => useBatchActions({
    rows: items, eligible: () => true, name: row => String(row.id), reload: vi.fn(),
    actions: enabled ? [{ key: 'delete', description: 'Delete', single: vi.fn() }] : []
  }), { initialProps: { items: rows, enabled: true } });
  act(() => result.current.rowSelection!.onChange!([1, 2], rows, { type: 'all' }));
  rerender({ items: rows.slice(1), enabled: true });
  expect(result.current.rowSelection?.selectedRowKeys).toEqual([2]);
  rerender({ items: rows, enabled: true });
  expect(result.current.rowSelection?.selectedRowKeys).toEqual([2]);
  rerender({ items: rows, enabled: false });
  rerender({ items: rows, enabled: true });
  expect(result.current.rowSelection?.selectedRowKeys).toEqual([]);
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
  const report = await runBatch(rows, single, async () => ({ total: 1, succeeded_count: 1, failed_count: 0,
    results: [{ id: 2, ok: true, status: 'deleted', error: null }] }));
  expect(report.failed).toMatchObject([{ id: '1' }]);
  expect(report.succeeded).toEqual(['2']);
  expect(single).not.toHaveBeenCalled();
});

it('matches batch results by id and uses the error or status for failures', async () => {
  const single = vi.fn();
  const report = await runBatch([{ id: 'a' }, { id: 'b' }, { id: 'c' }], single, async () => ({
    total: 3, succeeded_count: 1, failed_count: 2, results: [
      { id: 'c', ok: false, status: 'denied', error: null },
      { id: 'a', ok: true, status: 'closed', error: null },
      { id: 'b', ok: false, status: 'failed', error: 'BUSY' }
    ]
  }));
  expect(report.succeeded).toEqual(['a']);
  expect(report.failed).toMatchObject([{ id: 'b', code: 'BUSY' }, { id: 'c', code: 'denied' }]);
  expect(single).not.toHaveBeenCalled();
});

it('fails malformed 200 responses without replaying single writes', async () => {
  const single = vi.fn();
  const item = { id: 1, ok: true, status: 'deleted', error: null };
  const counts = { total: 1, succeeded_count: 1, failed_count: 0 };
  for (const body of [null, {}, { results: [item] }, { ...counts, results: [null] },
    { ...counts, results: [{ ...item, ok: 'true' }] }, { ...counts, results: [{ ...item, ok: false }] }]) {
    const report = await runBatch([{ id: 1 }], single, async () => body);
    expect(report.succeeded).toEqual([]);
    expect(report.failed).toMatchObject([{ id: '1', code: 'INVALID_BATCH_RESULT' }]);
  }
  expect(single).not.toHaveBeenCalled();
});
