export type Entry = {
  path: string; name: string; is_dir: boolean; size: number; mode: string; mtime: number | null;
};
export type Directory = { path: string; entries: Entry[]; readonly: boolean; max_upload_bytes: number };
export type Transfer = {
  id: number; name: string; path: string; file?: File; size: number; sent: number; rate: number;
  state: 'active' | 'complete' | 'cancelled' | 'failed'; error?: string;
};
