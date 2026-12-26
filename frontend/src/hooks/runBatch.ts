import type { ApiError } from '../api/client';

type BatchReport = {
  succeeded: string[];
  failed: { id: string; code: string; message: string; request_id?: string }[];
};

type BatchItem = { id: string | number; ok: boolean; status: string; error: string | null };

function batchItems(body: unknown) {
  if (!body || typeof body !== 'object' || !('results' in body) || !Array.isArray(body.results) ||
    !('total' in body) || !('succeeded_count' in body) || !('failed_count' in body)) return;
  const items = new Map<string, BatchItem>();
  let succeeded = 0;
  for (const item of body.results) {
    if (!item || (typeof item.id !== 'string' && !Number.isInteger(item.id)) ||
      typeof item.ok !== 'boolean' || typeof item.status !== 'string' ||
      (item.error !== null && typeof item.error !== 'string') || items.has(String(item.id))) return;
    items.set(String(item.id), item);
    if (item.ok) succeeded++;
  }
  if (body.total === items.size && body.succeeded_count === succeeded && body.failed_count === items.size - succeeded)
    return items;
}

export async function runBatch<T extends { id: string | number }>(
  rows: T[], single: (item: T) => Promise<unknown>, batch?: () => Promise<unknown>
): Promise<BatchReport> {
  const result: BatchReport = { succeeded: [], failed: [] };
  if (batch) {
    try {
      const items = batchItems(await batch());
      for (const row of rows) {
        const id = String(row.id);
        const item = items?.get(id);
        if (item?.ok === true) result.succeeded.push(id);
        else if (item?.ok === false) result.failed.push({ id, code: item.error ?? item.status, message: '' });
        else result.failed.push({ id, code: items ? 'MISSING_RESULT' : 'INVALID_BATCH_RESULT', message: '' });
      }
      return result;
    } catch (error) {
      // Older servers may resolve the batch path to a GET-only /{id} route.
      if (![404, 405].includes((error as ApiError).status)) throw error;
    }
  }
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
