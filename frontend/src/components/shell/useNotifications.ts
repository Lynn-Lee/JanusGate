import { useCallback, useEffect, useRef, useState } from 'react';
import type { ApiError } from '../../api/client';
import { useAuth } from '../../auth/AuthContext';

export type InAppMessage = {
  id: number; event_type: string; title: string; created_at: string | null;
  content?: string; body?: Record<string, unknown>; resource_id?: string;
  deep_link?: string; is_read?: boolean; read_at?: string | null;
};
type Inbox = { items: InAppMessage[]; unread_count: number };

export const events = {
  'workflow.request.submitted': 'nav.notifications.submitted',
  'workflow.request.approved': 'nav.notifications.approved',
  'workflow.request.rejected': 'nav.notifications.rejected',
  'workflow.request.step_approved': 'nav.notifications.step',
  'workflow.grant.expiring': 'nav.notifications.expiring'
} as const;

export function messageRoute(item: InAppMessage) {
  if (item.deep_link && /^\/(workspace|console|sessions)\/[\w/-]+(\?[^#]*)?$/.test(item.deep_link)) return item.deep_link;
  const id = item.resource_id || item.body?.workflow_request_id;
  const review = ['workflow.request.submitted', 'workflow.request.step_approved'].includes(item.event_type);
  return (review ? '/console/approvals' : '/workspace/requests') + (id ? '?requestId=' + encodeURIComponent(String(id)) : '');
}

export function useNotifications(unreadOnly: boolean) {
  const { api, user } = useAuth();
  const [data, setData] = useState<Inbox>({ items: [], unread_count: 0 });
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ApiError>();
  const version = useRef(0);
  const storageKey = 'jg.notifications.read.' + user?.tenant_id + '.' + user?.id;
  const reload = useCallback(async () => {
    const seq = ++version.current;
    try {
      const inbox = await api.get<Inbox>('/api/v1/in-app-messages/?limit=20' + (unreadOnly ? '&unread_only=true' : ''));
      if (seq !== version.current) return;
      const local: number[] = JSON.parse(localStorage.getItem(storageKey) || '[]');
      const items = (inbox.items ?? []).map(item => ({ ...item, is_read: !!(item.is_read || item.read_at || local.includes(item.id)) }));
      setData({ items, unread_count: inbox.unread_count ?? items.filter(item => !item.is_read).length });
      setError(undefined);
    } catch (e) {
      if (seq === version.current) setError(e as ApiError);
    } finally {
      if (seq === version.current) setLoading(false);
    }
  }, [api, storageKey, unreadOnly]);
  useEffect(() => {
    void reload();
    const refresh = () => { if (!document.hidden) void reload(); };
    const timer = window.setInterval(refresh, 60000);
    document.addEventListener('visibilitychange', refresh);
    window.addEventListener('jg-inbox', refresh);
    return () => {
      clearInterval(timer);
      document.removeEventListener('visibilitychange', refresh);
      window.removeEventListener('jg-inbox', refresh);
    };
  }, [reload]);

  async function mark(item?: InAppMessage) {
    if (item?.is_read || busy) return;
    const seq = ++version.current;
    setBusy(true);
    const items = data.items.map(row => !item || row.id === item.id ? { ...row, is_read: true } : row);
    setData({ items, unread_count: item ? Math.max(0, data.unread_count - 1) : 0 });
    try {
      const result = await api.post<{ unread_count: number }>('/api/v1/in-app-messages/' + (item ? item.id + '/read' : 'read-all'));
      if (seq === version.current) setData({ items, unread_count: result?.unread_count ?? 0 });
    } catch (e) {
      if ([404,405].includes((e as ApiError).status)) {
        const local: number[] = JSON.parse(localStorage.getItem(storageKey) || '[]');
        localStorage.setItem(storageKey, JSON.stringify([...new Set([...local, ...items.filter(r => r.is_read).map(r => r.id)])]));
        console.warn('INBOX_READ_UNAVAILABLE');
      } else if (seq === version.current) {
        setData(data);
        setError(e as ApiError);
      }
    } finally { setBusy(false); }
  }
  return { items: data.items.filter(item => !unreadOnly || !item.is_read), count: data.unread_count, loading, error, busy, reload, mark };
}
