import { describe, expect, it, vi } from 'vitest';
import type { ApiClient } from './client';
import { fetchAllDirectoryUsers, type DirectoryPage } from './directory';

function user(id: number) {
  return { id, username: `user-${id}`, display_name: '' };
}

function mockApi(pages: DirectoryPage[]) {
  const calls: string[] = [];
  const get = vi.fn(async (path: string) => {
    calls.push(path);
    const page = pages[calls.length - 1];
    if (!page) throw new Error(`unexpected fetch: ${path}`);
    return page;
  });
  return { api: { get } as unknown as ApiClient, calls };
}

describe('fetchAllDirectoryUsers', () => {
  it('单页取完即停，不发起多余请求', async () => {
    const { api, calls } = mockApi([{ items: [user(1), user(2)], total: 2 }]);
    const result = await fetchAllDirectoryUsers(api);
    expect(result.items.map((item) => item.id)).toEqual([1, 2]);
    expect(result.total).toBe(2);
    expect(calls).toEqual(['/api/v1/users/?limit=200&offset=0']);
  });

  it('目录超过一页时按 offset 逐页拉全，不漏用户', async () => {
    const firstPage = Array.from({ length: 200 }, (_, index) => user(index + 1));
    const secondPage = Array.from({ length: 50 }, (_, index) => user(index + 201));
    const { api, calls } = mockApi([
      { items: firstPage, total: 250 },
      { items: secondPage, total: 250 }
    ]);
    const result = await fetchAllDirectoryUsers(api);
    expect(result.items).toHaveLength(250);
    expect(result.items[249].id).toBe(250);
    expect(result.total).toBe(250);
    expect(calls).toEqual([
      '/api/v1/users/?limit=200&offset=0',
      '/api/v1/users/?limit=200&offset=200'
    ]);
  });

  it('空页兜底停止，异常 total 不会导致无限循环', async () => {
    const { api, calls } = mockApi([{ items: [], total: 99999 }]);
    const result = await fetchAllDirectoryUsers(api);
    expect(result.items).toEqual([]);
    expect(calls).toHaveLength(1);
  });

  it('空目录返回空列表', async () => {
    const { api, calls } = mockApi([{ items: [], total: 0 }]);
    const result = await fetchAllDirectoryUsers(api);
    expect(result).toEqual({ items: [], total: 0 });
    expect(calls).toHaveLength(1);
  });
});