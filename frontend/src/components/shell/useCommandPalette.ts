import { useEffect, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { assetPage } from '../../pages/assets/assetQueries';
import type { Asset, ListResponse } from '../../pages/types';

const protectedFocus = 'input, textarea, [contenteditable], .xterm, .jg-terminal, .jg-term-stage, .jg-stage, [role="textbox"]';

export function useCommandPalette() {
  const [open, setOpen] = useState(false);
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.shiftKey ||
        !(event.metaKey || event.ctrlKey) || event.key.toLowerCase() !== 'k') return;
      const overlays = document.querySelectorAll<HTMLElement>('.ant-modal-wrap, .ant-drawer-open');
      if (Array.from(overlays).some(el => el.style.display !== 'none') ||
        document.activeElement?.closest(protectedFocus) ||
        event.composedPath().some(el => el instanceof Element && el.matches(protectedFocus))) return;
      event.preventDefault();
      setOpen(true);
    };
    window.addEventListener('keydown', shortcut);
    return () => window.removeEventListener('keydown', shortcut);
  }, []);
  return { open, show: () => setOpen(true), close: () => setOpen(false) };
}

export function useAssetSearch(query: string) {
  const { api } = useAuth();
  const [revision, retry] = useState(0);
  const [result, setResult] = useState<{ query: string; items?: Asset[]; error?: boolean }>();
  useEffect(() => {
    if (!query) return;
    let current = true;
    const timer = window.setTimeout(async () => {
      try {
        const response = await api.get<ListResponse<Asset> | Asset[]>('/api/v1/assets/?q=' + encodeURIComponent(query) + '&limit=8');
        if (current) setResult({ query, items: assetPage(response).items.slice(0, 8) });
      } catch {
        if (current) setResult({ query, error: true });
      }
    }, 300);
    return () => { current = false; window.clearTimeout(timer); };
  }, [query, api, revision]);
  const match = query && result?.query === query ? result : undefined;
  return {
    items: match?.items ?? [], loading: !!query && !match, error: match?.error,
    retry: () => { setResult(undefined); retry(value => value + 1); }
  };
}
