import { useAuth } from '../auth/AuthContext';
import { useBatchActions } from '../hooks/useBatchActions';
import { useUrlFilters } from '../hooks/useUrlFilters';
import { useAssetsById } from './assets/assetQueries';
import { Overlay } from '../ui/Overlay';
import { useEffect, useState } from 'react';
import { Button, Select, Switch, Tabs } from 'antd';
import { useLocation, useNavigate } from 'react-router-dom';
import { useI18n } from '../i18n';
import { PageHeader, EntityRef, DataTable, RowActions, StatusBadge, TimeText } from '../ui';
import { tableState, useAccess, useResource } from './queries';
import { active, clock, launch, webProtocols } from './connect/transport';
import { ShareDialog } from './sessions/Sharing';
import { useSessionActions } from './sessions/useSessionActions';
import type { ListResponse, SessionRecord } from './types';

export function SessionsPage() {
  const { t } = useI18n(),
    navigate = useNavigate(),
    { can, menu } = useAccess();
  const monitor = useLocation().pathname === '/console/sessions';
  const [auto, setAuto] = useState(false);
  const { params: filters, q, update, filter, pagination, page } = useUrlFilters({
    tab: monitor ? ['online', 'history'] : [], status: ['active', 'connecting', 'closed', 'failed', 'expired']
  });
  const tab = filters.get('tab') || 'online', status = filters.get('status') || '', proto = filters.get('protocol') || '';
  const size = pagination.pageSize;
  const [sharing, setSharing] = useState<string>();
  const history = monitor && tab === 'history';
  const params = new URLSearchParams({
    status: status || tab,
    protocol: proto,
    q,
    page: String(page),
    page_size: String(size)
  });
  const paged = monitor && (history || !can('audit:read'));
  const path = !monitor
    ? '/api/v1/sessions/'
    : paged
      ? '/api/v1/admin/sessions/?' + params
      : '/api/v1/audits/online-sessions';
  const source = useResource<ListResponse<SessionRecord>>(path);
  const { stop, canStop } = useSessionActions(source.reload);
  const rows = source.data?.items ?? [];
  const assets = useAssetsById(!monitor && menu('assets') ? rows.map(s => s.asset_id) : []);
  const ids = rows
    .filter((s) => ['rdp', 'vnc'].includes(s.protocol))
    .map((s) => s.id)
    .join(',');
  const playback = useResource<{ items: Record<string, number> }>(
    !monitor && !!ids && '/api/v1/session-recordings/graphical-replayable?session_ids=' + encodeURIComponent(ids)
  );
  useEffect(() => {
    if (!monitor || history || !auto) return;
    const timer = setInterval(source.reload, 15000);
    return () => clearInterval(timer);
  }, [monitor, history, auto, source.reload]);
  const filtered = rows
    .map((s) => {
      const asset = assets.data?.find((a) => String(a.id) === s.asset_id);
      return { ...s, asset_name: s.asset_name || asset?.name, asset_address: s.asset_address || asset?.address };
    })
    .filter(
      (s) =>
        history ||
        ((!status || s.status === status) &&
          (!proto || s.protocol === proto) &&
          [s.id, s.asset_name, s.asset_id, s.account_id, s.subject_username, s.subject_id]
            .join(' ')
            .toLowerCase()
            .includes(q.toLowerCase()))
    );
  const { api } = useAuth();
  const batch = useBatchActions<SessionRecord>({
    rows: filtered, eligible: active, reload: source.reload,
    name: s => [s.asset_name || s.asset_id, s.subject_username || s.subject_id, s.id].join(' · '),
    actions: monitor && !history && canStop ? [{
      key: 'terminate', danger: true, description: t('sessions.actions.stop'),
      endpoint: '/api/v1/admin/sessions/batch-close',
      single: (s, reason) => api.post('/api/v1/sessions/' + encodeURIComponent(s.id) + '/terminate', { reason })
    }] : []
  });
  function actions(s: SessionRecord, omit: string[] = []) {
    const detail = '/sessions/' + encodeURIComponent(s.id) + '?space=' + (monitor ? 'console' : 'workspace');
    const rid = playback.data?.items[s.id] || s.recording_ids?.[0] || s.graphical_recording_id;
    const list = [{ label: t('common.actions.details'), onClick: () => navigate(detail) }];
    if (active(s)) {
      if (monitor) {
        if (canStop) list.push(stop(s, true));
        if (can('sessions:manage') && ['ssh', 'k8s', 'kubernetes'].includes(s.protocol))
          list.push({ label: t('sessions.actions.observe'), onClick: () => launch(s, true) });
      } else {
        if (webProtocols.includes(s.protocol))
          list.unshift({ label: t('sessions.actions.openTerminal'), onClick: () => launch(s) });
        list.push({ label: t('workspace.sessions.share'), onClick: () => setSharing(s.id) }, stop(s, false));
      }
    } else if (rid)
      list.unshift({
        label: t('workspace.sessions.replay'),
        onClick: () => void window.open('/replay/' + rid, '_blank', 'noopener')
      });
    if (menu('audits'))
      list.push({ label: t('workspace.sessions.audit'), onClick: () => navigate('/console/audits?session_id=' + s.id) });
    return <RowActions actions={list.filter(item => !omit.includes(item.label))} />;
  }
  const duration = (s: SessionRecord) =>
    clock((s.closed_at ? Date.parse(s.closed_at) : Date.now()) - Date.parse(s.created_at), true);
  function sessionCard(s: SessionRecord) {
    const live = active(s);
    return <>
      <div className="jg-row">
        <EntityRef kind="session" id={s.id} to={'/sessions/' + s.id + '?space=' + (monitor ? 'console' : 'workspace')} />
        <StatusBadge domain="session" status={s.status} pulse={s.status === 'active'} />
      </div>
      <div className="jg-row">
        {monitor && <span>{s.subject_username || s.subject_id} ·</span>}
        <EntityRef kind="asset" id={s.asset_id} name={s.asset_name} copyable={false} />
        <span>· {s.protocol.toUpperCase()} · <span className="jg-mono">{duration(s)}</span></span>
      </div>
      <div className="jg-mobile-card-actions">
        {live && monitor && canStop && <Button danger data-testid={'mobile-session-terminate-' + s.id}
          onClick={stop(s, true).onClick}>{stop(s, true).label}</Button>}
        {live && !monitor && webProtocols.includes(s.protocol) &&
          <Button type="primary" onClick={() => launch(s)}>{t('sessions.actions.openTerminal')}</Button>}
        {actions(s, live && monitor && canStop ? [stop(s, true).label]
          : live && !monitor && webProtocols.includes(s.protocol) ? [t('sessions.actions.openTerminal')] : [])}
      </div>
    </>;
  }
  return (
    <div className="jg-page jg-w2b jg-sessions">
      <PageHeader
        title={t(monitor ? 'nav.menu.monitor' : 'nav.menu.sessions')}
        subtitle={t('workspace.sessions.subtitle')}
        actions={
          monitor ? (
            !history && (
              <label>
                <Switch checked={auto} onChange={setAuto} /> {t('sessions.actions.refresh')}
              </label>
            )
          ) : (
            <Button onClick={() => setSharing('')}>{t('sessions.actions.joinShared')}</Button>
          )
        }
        footer={
          monitor && (
            <Tabs
              activeKey={tab}
              onChange={(key) => {
                update({ tab: key, page: 1, status: '' });
              }}
              items={(['online', 'history'] as const).map((key) => ({ key, label: t(`sessions.tabs.${key}`) }))}
            />
          )
        }
      />
      <DataTable<SessionRecord>
        {...tableState(source)}
        {...batch}
        dataSource={filtered}
        rowKey="id"
        tableLayout="fixed" scroll={{ x: '100%' }}
        mobileCardRender={sessionCard}
        search={{
          value: q,
          onChange: (v) => {
            filter('q')(v);
          }
        }}
        pagination={paged ? { ...pagination, total: source.data?.total } : pagination}
        empty={{
          title: t(monitor ? 'console.audit.none' : 'workspace.sessions.empty'),
          description: !monitor ? t('workspace.sessions.hint') : undefined
        }}
        filters={
          <>
            <Select
              aria-label={t('common.table.status')}
              value={status}
              onChange={(v) => {
                filter('status')(v);
              }}
              options={[
                '',
                ...(history
                  ? ['closed', 'failed', 'expired']
                  : monitor
                    ? ['active', 'connecting']
                    : ['active', 'closed', 'failed'])
              ].map((value) => ({
                value,
                label: value ? <StatusBadge domain="session" status={value} /> : t('sessions.actions.all')
              }))}
            />
            <Select
              aria-label={t('common.table.protocol')}
              value={proto}
              onChange={(v) => {
                filter('protocol')(v);
              }}
              options={['', 'ssh', 'k8s', 'rdp', 'vnc'].map((value) => ({
                value,
                label: value.toUpperCase() || t('common.table.protocol')
              }))}
            />
          </>
        }
        columns={[
          {
            title: t('console.audit.session'),
            priority: 'essential',
            width: 134,
            render: (_, s) => (
              <EntityRef
                kind="session"
                id={s.id}
                to={'/sessions/' + s.id + '?space=' + (monitor ? 'console' : 'workspace')}
              />
            )
          },
          {
            title: t('common.table.user'),
            hidden: !monitor,
            width: 130,
            render: (_, s) => <EntityRef kind="user" id={s.subject_id} name={s.subject_username} />
          },
          {
            title: t('common.table.asset'),
            priority: 'essential',
            width: 210,
            render: (_, s) => (
              <>
                <EntityRef kind="asset" id={s.asset_id} name={s.asset_name} />
                {s.asset_address && <div className="jg-mono jg-session-address">{s.asset_address}</div>}
              </>
            )
          },
          { title: t('common.table.account'), priority: 'optional', ellipsis: true, width: 90, dataIndex: 'account_id' },
          { title: t('common.table.protocol'), width: 105, render: (_, s) => s.protocol.toUpperCase() },
          {
            title: t('common.table.status'),
            priority: 'essential',
            width: 95,
            render: (_, s) => <StatusBadge domain="session" status={s.status} pulse={s.status === 'active'} />
          },
          { title: t('console.audit.ip'), hidden: !monitor, priority: 'optional', width: 135, dataIndex: 'client_ip' },
          {
            title: t('common.table.startedAt'),
            width: 156,
            render: (_, s) => (
              <>
                <TimeText value={s.created_at} />
                <div className="jg-mono">{duration(s)}</div>
              </>
            )
          },
          {
            title: t('workspace.sessions.closedAt'),
            hidden: monitor,
            priority: 'optional',
            width: 156,
            render: (_, s) => <TimeText value={s.closed_at} />
          },
          {
            title: t('common.table.action'),
            className: 'jg-session-actions',
            fixed: 'right',
            priority: 'essential',
            width: monitor ? 225 : 206,
            render: (_, s) => actions(s)
          }
        ]}
      />
      <Overlay value={sharing}>{sharing => <ShareDialog sessionId={sharing} close={() => setSharing(undefined)} />}</Overlay>
    </div>
  );
}
