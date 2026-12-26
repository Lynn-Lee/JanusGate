import type { ApiError } from '../api/client';

export type BatchResult = {
  succeeded: string[];
  failed: { id: string; code: string; message: string; request_id?: string }[];
};

export async function runBatch<T extends { id: string | number }>(
  rows: T[], single: (item: T) => Promise<unknown>, batch?: () => Promise<BatchResult>
): Promise<BatchResult> {
  if (batch) {
    try {
      const result = await batch();
      const ids = new Set(result.succeeded.map(String));
      const failures = new Map(result.failed.map(f => [String(f.id), f]));
      const report: BatchResult = { succeeded: [], failed: [] };
      for (const row of rows) {
        const id = String(row.id);
        if (ids.has(id) && !failures.has(id)) report.succeeded.push(id);
        else report.failed.push(failures.get(id) ?? { id, code: 'MISSING_RESULT', message: '' });
      }
      return report;
    } catch (error) {
      // Older servers may resolve the batch path to a GET-only /{id} route.
      if (![404, 405].includes((error as ApiError).status)) throw error;
    }
  }
  const result: BatchResult = { succeeded: [], failed: [] };
  const queue = rows.values();
  async function worker() {
    for (const item of queue) {
      const id = String(item.id);
      try {
        await single(item);
        result.succeeded.push(id);
      } catch (error) {
        const e = error as ApiError;
        result.failed.push({ id, code: e.code, message: e.message, request_id: e.requestId });
      }
    }
  }
  await Promise.all(Array.from({ length: Math.min(rows.length, 4) }, worker));
  return result;
}
