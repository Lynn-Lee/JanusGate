import type { ApiClient } from './client';

export type DirectoryUser = {
  id: number | string;
  username: string;
  display_name?: string;
  auth_type?: string;
};

export type DirectoryPage = {
  items: DirectoryUser[];
  total: number;
  limit?: number;
  offset?: number;
};

const PAGE_SIZE = 200;
const MAX_PAGES = 50;

// 用户目录接口已分页（B-7）。选择器需要完整目录，按 limit=200 逐页拉取直到 total；
// MAX_PAGES 是防御性上限，避免异常 total 导致无限循环。
export async function fetchAllDirectoryUsers(api: ApiClient): Promise<DirectoryPage> {
  const items: DirectoryUser[] = [];
  let total = 0;
  for (let page = 0; page < MAX_PAGES; page += 1) {
    const offset = page * PAGE_SIZE;
    const body = await api.get<DirectoryPage>(`/api/v1/users/?limit=${PAGE_SIZE}&offset=${offset}`);
    items.push(...body.items);
    total = body.total;
    if (body.items.length === 0 || items.length >= total) {
      break;
    }
  }
  return { items, total };
}