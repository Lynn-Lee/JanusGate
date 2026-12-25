import { Overlay } from '../../ui/Overlay';
import { Button, Card, Descriptions, Select, Tabs } from 'antd';
import { useState } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { DataTable, EntityRef, PageHeader, TimeText, StatusBadge } from '../../ui';
import { useResource, useAccess, tableState } from '../queries';
import { QueryBlock } from '../QueryBlock';
import { Sharing, Observation, ShareDialog } from './Sharing';
import { useSessionActions } from './useSessionActions';
import { active, clock, launch, webProtocols } from '../connect/transport';
import type { SessionRecord, SessionCommandEvent, AuditListResponse, ListResponse } from '../types';

export default function SessionDetailPage() {
  const [params] = useSearchParams();
  const { state } = useLocation();
  const { menu, can } = useAccess();
  const { id } = useParams();
  const join = params.get('joinId');
  return join ? (
    <Observation key={JSON.stringify([id, join])} joinId={join} sid={id!} />
  ) : (
    <Detail
      key={id}
      sid={id!}
      monitor={
        (params.get('space') ?? state?.fromSpace ?? (can('audit:read') && menu('sessions') ? 'console' : 'workspace')) ===
        'console'
      }
    />
  );
}

function Detail({ sid, monitor }: { sid: string; monitor: boolean }) {
  const { t } = useI18n(),
    { user } = useAuth(),
    { menu, can } = useAccess();
  const [tab, setTab] = useState('commands'),
    [share, setShare] = useState(false),
    [selected, setSelected] = useState<number>();
  const source = useResource<SessionRecord>('/api/v1/sessions/' + encodeURIComponent(sid));
  const s = source.data;
  const { canStop, stop } = useSessionActions(source.reload);
  const own = s?.subject_id === String(user?.id);
  const records = useResource<Array<{ id: number; started_at: string }>>(!!s && '/api/v1/sessions/' + sid + '/recordings');
  const rid = selected ?? s?.recording_ids?.[0] ?? records.data?.[0]?.id;
  const start = records.data?.find?.((r) => r.id === rid)?.started_at || s?.created_at || '';
  const commands = useResource<ListResponse<SessionCommandEvent>>(
    !!rid && tab === 'commands' && '/api/v1/session-recordings/' + rid + '/commands'
  );
  const audit = useResource<AuditListResponse>(
    !!s &&
      can('audit:read') &&
      tab !== 'sharing' &&
      '/api/v1/audits/' + (tab === 'files' ? 'file-transfers' : 'events') + '?session_id=' + encodeURIComponent(sid)
  );
  const parent = monitor ? '/console/sessions' : '/workspace/sessions';
  return (
    <div className="jg-page jg-w2b">
      <QueryBlock query={source}>
        {s && (
          <>
            <PageHeader
              title={s.asset_name || s.asset_id}
              tags={<StatusBadge domain="session" status={s.status} />}
              breadcrumbs={[
                { label: t(monitor ? 'nav.menu.monitor' : 'nav.menu.sessions'), to: parent },
                { label: t('sessions.detail.title') }
              ]}
              actions={
                <div className="jg-row">
                  {own && active(s) && webProtocols.includes(s.protocol) && (
                    <Button type="primary" onClick={() => launch(s)}>
                      {t('sessions.actions.openTerminal')}
                    </Button>
                  )}
                  {rid && (
                    <Button href={'/replay/' + rid} target="_blank" rel="noopener">
                      {t('workspace.sessions.replay')}
                    </Button>
                  )}
                  {menu('audits') && (
                    <Link to={'/console/audits?session_id=' + sid}>{t('workspace.sessions.audit')}</Link>
                  )}
                  {own && active(s) && <Button onClick={() => setShare(true)}>{t('workspace.sessions.share')}</Button>}
                  {active(s) && (own || canStop) && (
                    <Button danger onClick={stop(s, !own || (monitor && canStop)).onClick}>
                      {stop(s, !own || (monitor && canStop)).label}
                    </Button>
                  )}
                </div>
              }
            />
            <Card>
              <Descriptions column={{ xs: 1, sm: 2, lg: 3 }} size="small">
                <Descriptions.Item label={t('common.table.sessionId')}>
                  <EntityRef kind="session" id={sid} name={sid} />
                </Descriptions.Item>
                <Descriptions.Item label={t('common.table.user')}>
                  <EntityRef kind="user" id={s.subject_id} name={s.subject_username} />
                </Descriptions.Item>
                <Descriptions.Item label={t('common.table.asset')}>
                  <EntityRef kind="asset" id={s.asset_id} name={s.asset_name} />
                </Descriptions.Item>
                <Descriptions.Item label={t('common.table.account')}>{s.account_id}</Descriptions.Item>
                <Descriptions.Item label={t('common.table.protocol')}>
                  {s.protocol.toUpperCase()} {s.pod && [s.k8s_stream_mode, s.pod, s.container].join(' ')}
                </Descriptions.Item>
                <Descriptions.Item label={t('console.audit.ip')}>{s.client_ip || '—'}</Descriptions.Item>
                <Descriptions.Item label={t('workspace.requests.grant')}>
                  <EntityRef kind="grant" id={s.jit_grant_id} />
                </Descriptions.Item>
                <Descriptions.Item label={t('workspace.requests.id')}>
                  <EntityRef kind="request" id={s.workflow_request_id} />
                </Descriptions.Item>
                <Descriptions.Item label={t('common.table.startedAt')}>
                  <TimeText value={s.created_at} />
                </Descriptions.Item>
                <Descriptions.Item label={t('workspace.sessions.closedAt')}>
                  <TimeText value={s.closed_at} />
                </Descriptions.Item>
                <Descriptions.Item label={t('connect.chrome.duration')}>
                  {clock((s.closed_at ? Date.parse(s.closed_at) : Date.now()) - Date.parse(s.created_at), true)}
                </Descriptions.Item>
              </Descriptions>
            </Card>
            <Card>
              <Tabs
                activeKey={tab}
                onChange={setTab}
                items={[
                  { key: 'commands', label: t('sessions.detail.tabCommands') },
                  ...(own || can('sessions:manage') ? [{ key: 'sharing', label: t('sessions.detail.tabSharing') }] : []),
                  ...(can('audit:read') ? [{ key: 'files', label: t('sessions.detail.tabFiles') }] : [])
                ]}
              />
              {tab === 'sharing' ? (
                <Sharing sid={sid} />
              ) : (
                <div className="jg-stack-md">
                  {tab === 'commands' && <h3>{t('sessions.detail.commands')}</h3>}
                  {tab === 'commands' && (
                    <DataTable
                      rowKey="id"
                      {...tableState(commands)}
                      dataSource={commands.data?.items ?? []}
                      filters={
                        <Select
                          aria-label={t('workspace.sessions.recording')}
                          value={rid}
                          onChange={setSelected}
                          options={(s.recording_ids ?? []).map((value) => ({ value, label: '#' + value }))}
                        />
                      }
                      columns={[
                        { title: t('workspace.sessions.occurred'), render: (_, e) => <TimeText value={e.occurred_at} /> },
                        {
                          title: t('common.table.command'),
                          render: (_, e) => (
                            <Link
                              to={
                                '/replay/' +
                                rid +
                                '?t=' +
                                Math.max(0, Date.parse(e.occurred_at || start) - Date.parse(start))
                              }
                            >
                              {e.command}
                            </Link>
                          )
                        },
                        { title: t('workspace.sessions.output'), dataIndex: 'output_excerpt', ellipsis: true },
                        { title: t('workspace.sessions.exit'), dataIndex: 'exit_code' }
                      ]}
                    />
                  )}
                  {tab === 'commands' && can('audit:read') && <h3>{t('sessions.detail.events')}</h3>}
                  {can('audit:read') && (
                    <DataTable
                      rowKey="id"
                      {...tableState(audit)}
                      dataSource={audit.data?.items ?? []}
                      columns={[
                        { title: t('console.audit.time'), render: (_, e) => <TimeText value={e.created_at} /> },
                        { title: t('console.audit.event'), dataIndex: 'event_type' },
                        {
                          title: t('console.audit.level'),
                          render: (_, e) => <StatusBadge domain="audit_severity" status={e.severity} />
                        },
                        ...(tab === 'files' ? (['direction', 'remote_path', 'size', 'sha256', 'status'] as const) : []).map(
                          (key) => ({
                            title: t(`sessions.detail.${key}`),
                            render: (_: unknown, e: AuditListResponse['items'][number]) => String(e.metadata?.[key] ?? '—')
                          })
                        )
                      ]}
                    />
                  )}
                </div>
              )}
            </Card>
          </>
        )}
      </QueryBlock>
      <Overlay value={share ? true : undefined}>{() => (
        <ShareDialog
          sessionId={sid}
          close={() => {
            setShare(false);
            source.reload();
          }}
        />
      )}</Overlay>
    </div>
  );
}
