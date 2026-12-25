import { useAssetsById } from './assets/assetQueries';
import { Overlay } from '../ui/Overlay';
import { useEffect, useState } from 'react';
import { Button, Select, Switch, Tabs } from 'antd';
import { useLocation, useNavigate } from 'react-router-dom';
import { useI18n } from '../i18n';
import { useMedia } from '../theme/Preferences';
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
  const mobile = useMedia('(max-width: 767px)');
  const [tab, setTab] = useState('online'),
    [auto, setAuto] = useState(false);
  const [q, setQ] = useState(''),
    [status, setStatus] = useState(''),
    [proto, setProto] = useState('');
  const [page, setPage] = useState(1),
    [size, setSize] = useState(20);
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
  function actions(s: SessionRecord) {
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
    return <RowActions actions={list} />;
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
                setTab(key);
                setPage(1);
                setStatus('');
              }}
              items={(['online', 'history'] as const).map((key) => ({ key, label: t(`sessions.tabs.${key}`) }))}
            />
          )
        }
      />
      <DataTable<SessionRecord>
        {...tableState(source)}
        dataSource={filtered}
        rowKey="id"
        scroll={{ x: mobile ? 'max-content' : monitor ? 1280 : 1152 }}
        search={{
          value: q,
          onChange: (v) => {
            setPage(1);
            setQ(v);
          }
        }}
        pagination={
          paged
            ? {
                current: page,
                total: source.data?.total,
                pageSize: size,
                onChange: (n, k) => {
                  setPage(n);
                  setSize(k);
                }
              }
            : undefined
        }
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
                setPage(1);
                setStatus(v);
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
                setPage(1);
                setProto(v);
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
            hidden: !monitor || mobile,
            width: 130,
            render: (_, s) => <EntityRef kind="user" id={s.subject_id} name={s.subject_username} />
          },
          {
            title: t('common.table.asset'),
            width: 210,
            render: (_, s) => (
              <>
                <EntityRef kind="asset" id={s.asset_id} name={s.asset_name} />
                {s.asset_address && <div className="jg-mono jg-session-address">{s.asset_address}</div>}
              </>
            )
          },
          { title: t('common.table.account'), hidden: mobile, ellipsis: true, width: 90, dataIndex: 'account_id' },
          { title: t('common.table.protocol'), width: 105, render: (_, s) => s.protocol.toUpperCase() },
          {
            title: t('common.table.status'),
            width: 95,
            render: (_, s) => <StatusBadge domain="session" status={s.status} pulse={s.status === 'active'} />
          },
          { title: t('console.audit.ip'), hidden: !monitor || mobile, width: 135, dataIndex: 'client_ip' },
          {
            title: t('common.table.startedAt'),
            hidden: mobile,
            width: 156,
            render: (_, s) => (
              <>
                <TimeText value={s.created_at} />
                <div className="jg-mono">
                  {clock((s.closed_at ? Date.parse(s.closed_at) : Date.now()) - Date.parse(s.created_at), true)}
                </div>
              </>
            )
          },
          {
            title: t('workspace.sessions.closedAt'),
            hidden: monitor || mobile,
            width: 156,
            render: (_, s) => <TimeText value={s.closed_at} />
          },
          {
            title: t('common.table.action'),
            className: 'jg-session-actions',
            fixed: mobile ? false : 'right',
            width: monitor ? 225 : 206,
            render: (_, s) => actions(s)
          }
        ]}
      />
      <Overlay value={sharing}>{sharing => <ShareDialog sessionId={sharing} close={() => setSharing(undefined)} />}</Overlay>
    </div>
  );
}
