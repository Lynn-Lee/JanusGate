import { BellOutlined, MailOutlined } from '@ant-design/icons';
import { Badge, Button, Popover, Switch } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { DataState, TimeText } from '../../ui';
import { events, messageRoute, useNotifications } from './useNotifications';

export function NotificationBell() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const trigger = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);
  const [only, setOnly] = useState(false);
  const { items, count, loading, error, busy, reload, mark } = useNotifications(only);
  const title = t('nav.notifications.unreadCount', { count });
  useEffect(() => {
    if (!open) return;
    const close = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { setOpen(false); trigger.current?.focus(); }
    };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, [open]);

  const panel = <section data-testid="notification-popover" role="dialog" aria-label={title} className="jg-notif-panel">
    <div className="jg-notif-header"><strong>{title}</strong>
      <div className="jg-notif-actions"><label><Switch size="small" checked={only} onChange={setOnly} /> {t('nav.notifications.unreadOnly')}</label>
      <Button type="link" disabled={!count} loading={busy} data-testid="notification-read-all" onClick={() => void mark()}>
        {t('nav.notifications.markAllRead')}</Button></div></div>
    {loading ? <DataState variant="loading" rows={3} /> : error ?
      <DataState variant="error" message={t('nav.notifications.loadFailed')} requestId={error.requestId} onRetry={reload} />
      : !items.length ? <DataState variant="empty" compact title={t('nav.notifications.empty')} />
      : <div className="jg-notif-list">{items.map(item => {
        const label = events[item.event_type as keyof typeof events];
        return <button key={item.id} className="jg-notif-item" data-testid={'notification-item-' + item.id}
          data-read={!!item.is_read} disabled={busy} onClick={() => {
            void mark(item);
            setOpen(false);
            navigate(messageRoute(item));
          }}>
          <strong><MailOutlined /> {label ? t(label) : item.title}</strong>
          <span className="jg-ellipsis">{item.content || item.resource_id || String(item.body?.message ?? '')}</span>
          <TimeText mode="relative" value={item.created_at} />
        </button>;
      })}</div>}
  </section>;
  return <Popover content={panel} placement="bottomRight" trigger="click" open={open} onOpenChange={setOpen}>
    <Button type="text" ref={trigger} aria-label={title} aria-expanded={open} aria-haspopup="dialog" data-testid="topbar-notification-bell">
      <Badge count={count} overflowCount={99} size="small" data-testid="notification-unread-badge"><BellOutlined /></Badge>
    </Button>
  </Popover>;
}
