import { Button, Card, DatePicker, Input, Select, Space, Tabs, Tag, Typography } from 'antd';
import { useState } from 'react';
import dayjs from 'dayjs';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { useConfirm } from '../hooks/useConfirm';
import { useI18n } from '../i18n';
import { useMedia } from '../theme/Preferences';
import { DataTable, PageHeader, StatusBadge, TimeText } from '../ui';
import { useApiMessage } from './pageUtils';
import { useResource, tableState } from './queries';
import type {
  AuditEvent,
  AuditListResponse,
  LoginSession,
  LoginSessionListResponse,
  SessionCommandEvent,
  ListResponse
} from './types';
import { AuditDetailDrawer } from './audits/AuditDetailDrawer';
import {
  AUDIT_PAGE_SIZE,
  typedColumns,
  loginSessionMethod,
  isAuditAdmin,
  resultCode,
  resultLabel,
  newestFirst
} from './audits/columns';
import type { ApiError } from '../api/client';
import { download } from './download';
export { auditMetadataRedactedKeys, safeMetadata, AUDIT_PAGE_SIZE } from './audits/columns';

const categoryKeys = {
  workflow: 'workflow',
  session: 'session',
  auth: 'auth',
  policy: 'categoryPolicy',
  connector: 'categoryConnector',
  vault: 'categoryVault',
  audit: 'categoryAudit',
  operate: 'operate',
  activity: 'activity',
  file_transfer: 'file',
  password_change: 'password',
  job: 'job'
} as const;
const paths = {
  all: 'events',
  operate: 'operate-logs',
  activity: 'activity-logs',
  file: 'file-transfers',
  password: 'password-changes',
  job: 'job-logs',
  login: 'login-sessions',
  commands: 'commands'
};
const tabs = ['all', 'operate', 'activity', 'commands', 'file', 'password', 'job', 'login'] as const;
type Tab = (typeof tabs)[number];

export function AuditsPage() {
  const [params, setParams] = useSearchParams(),
    { t } = useI18n(),
    navigate = useNavigate();
  const tab = tabs.find((k) => k === params.get('tab')) || 'all';
  return (
    <section className="jg-page jg-w2b">
      <PageHeader
        title={t('nav.menu.audits')}
        subtitle={t('console.audit.subtitle')}
        actions={
          <Button type="primary" onClick={() => navigate('/console/audits/reports')}>
            {t('nav.menu.auditReports')}
          </Button>
        }
      />
      <Card>
        <Tabs
          destroyOnHidden
          activeKey={tab}
          onChange={(tab) => setParams({ tab })}
          items={tabs.map((key) => ({
            key,
            label: key === 'commands' ? t('console.audit.tabCommands') : t(`console.audit.${key}`),
            children:
              key === tab ? (
                tab === 'login' ? (
                  <LoginSessions />
                ) : tab === 'commands' ? (
                  <Commands />
                ) : (
                  <Events key={key} tab={tab} />
                )
              ) : null
          }))}
        />
      </Card>
    </section>
  );
}

function Commands() {
  const { t } = useI18n();
  const [query, setQuery] = useState('');
  const source = useResource<ListResponse<SessionCommandEvent>>(
    !!query.trim() && '/api/v1/session-recordings/commands?query=' + encodeURIComponent(query.trim())
  );
  return (
    <DataTable
      rowKey="id"
      {...tableState(source)}
      dataSource={source.data?.items ?? []}
      filters={<Input.Search placeholder={t('common.table.command')} maxLength={120} onSearch={setQuery} />}
      columns={[
        { title: t('common.table.command'), dataIndex: 'command' },
        { title: t('workspace.sessions.output'), dataIndex: 'output_excerpt', ellipsis: true },
        { title: t('console.audit.time'), render: (_, r) => <TimeText value={r.occurred_at} /> },
        {
          title: t('workspace.sessions.replay'),
          render: (_, r) => <a href={'/replay/' + r.recording_id}>{t('workspace.sessions.replay')}</a>
        }
      ]}
    />
  );
}

function Events({ tab }: { tab: Exclude<Tab, 'commands' | 'login'> }) {
  const { t } = useI18n(),
    { api } = useAuth(),
    msg = useApiMessage();
  const [params, setParams] = useSearchParams(),
    [selected, setSelected] = useState<AuditEvent>();
  const mobile = useMedia('(max-width: 767px)');
  const current = Math.max(1, Number(params.get('page')) || 1);
  const filter = (values: Record<string, string | undefined>) => {
    const next = new URLSearchParams(params);
    next.delete('page');
    for (const [key, v] of Object.entries(values))
      if (v) next.set(key, v);
      else next.delete(key);
    setParams(next, { replace: true });
  };
  const all = tab === 'all';
  const query = new URLSearchParams();
  for (const key of ['q', 'category', 'session_id', 'actor', 'start_time', 'end_time', 'severity', 'result']) {
    const value =
      params.get(key) ?? (key === 'start_time' ? params.get('from') : key === 'end_time' ? params.get('to') : null);
    if (value) query.set(key, value);
  }
  const csv = '/api/v1/audits/events/export?format=csv&' + query;
  if (!all || current > 1) {
    query.set('limit', String(AUDIT_PAGE_SIZE));
    query.set('offset', String((current - 1) * AUDIT_PAGE_SIZE));
  }
  const source = useResource<AuditListResponse>('/api/v1/audits/' + paths[tab] + (query.size ? '?' + query : ''));
  const from = dayjs(params.get('start_time')),
    to = dayjs(params.get('end_time'));
  const columns = tab === 'all' ? undefined : typedColumns[tab]?.(t);
  const rows = source.data?.items ?? [];
  return (
    <>
      <DataTable<AuditEvent>
        rowKey="id"
        {...tableState(source)}
        dataSource={columns && tab !== 'activity' ? newestFirst(rows) : rows}
        search={
          all
            ? { value: params.get('q') || '', placeholder: t('console.audit.search'), onChange: (q) => filter({ q }) }
            : undefined
        }
        filters={
          all && (
            <>
              {(['session_id', 'actor'] as const).map((k) => (
                <Input
                  key={k}
                  allowClear
                  placeholder={t(k === 'actor' ? 'console.audit.actor' : 'common.table.sessionId')}
                  value={params.get(k) || ''}
                  onChange={(e) => filter({ [k]: e.target.value })}
                />
              ))}
              <Select
                allowClear
                aria-label={t('console.audit.type')}
                placeholder={t('console.audit.category')}
                value={params.get('category') || undefined}
                onChange={(category) => filter({ category })}
                options={Object.entries(categoryKeys).map(([value, key]) => ({ value, label: t(`console.audit.${key}`) }))}
              />
              <Select
                allowClear
                aria-label={t('console.audit.level')}
                placeholder={t('console.audit.level')}
                value={params.get('severity') || undefined}
                onChange={(severity) => filter({ severity })}
                options={['low', 'medium', 'high', 'critical'].map((value) => ({
                  value,
                  label: <StatusBadge domain="audit_severity" status={value} />
                }))}
              />
              <Select
                allowClear
                aria-label={t('console.audit.result')}
                placeholder={t('console.audit.result')}
                value={params.get('result') || undefined}
                onChange={(result) => filter({ result })}
                options={['success', 'failed', 'pending', 'rate_limited'].map((value) => ({
                  value,
                  label: <StatusBadge domain="audit_result" status={value} />
                }))}
              />
              <DatePicker.RangePicker
                showTime
                placeholder={[t('console.audit.rangeStart'), t('console.audit.rangeEnd')]}
                value={from.isValid() && to.isValid() ? [from, to] : null}
                onChange={(r) => filter({ start_time: r?.[0]?.toISOString(), end_time: r?.[1]?.toISOString() })}
              />
              <Button
                onClick={() =>
                  filter({
                    q: '',
                    category: '',
                    session_id: '',
                    actor: '',
                    start_time: '',
                    end_time: '',
                    from: '',
                    to: '',
                    severity: '',
                    result: ''
                  })
                }
              >
                {t('common.actions.reset')}
              </Button>
              <Button
                onClick={() =>
                  void api
                    .getBlob(csv)
                    .then((b) => download(b, 'events.csv'))
                    .catch(msg.error)
                }
              >
                {t('console.audit.csv')}
              </Button>
            </>
          )
        }
        pagination={{
          current,
          pageSize: AUDIT_PAGE_SIZE,
          total: source.data?.total,
          showSizeChanger: false,
          hideOnSinglePage: true,
          onChange: (p) => filter({ page: String(p) })
        }}
        empty={{ title: t(all ? 'console.audit.empty' : 'console.audit.noLogs') }}
        columns={[
          ...(columns ?? [
            { priority: 'essential' as const, title: t('console.audit.time'), dataIndex: 'created_at', render: (v: string) => <TimeText value={v} /> },
            { priority: 'essential' as const, title: t('console.audit.actor'), dataIndex: 'actor_username' },
            { title: t('console.audit.type'), dataIndex: 'event_type', priority: 'secondary' as const },
            {
              title: t('console.audit.resource'),
              render: (_: unknown, r: AuditEvent) => [r.resource_type, r.resource_id].filter(Boolean).join(':') || '—'
            },
            {
              title: t('console.audit.level'),
              render: (_: unknown, r: AuditEvent) => <StatusBadge domain="audit_severity" status={r.severity} />
            },
            {
              priority: 'essential' as const,
              title: t('console.audit.result'),
              render: (_: unknown, r: AuditEvent) => (resultCode(r) ? resultLabel(r) : r.message || '—')
            }
          ]),
          ...(all || tab === 'file'
            ? [
                {
                  title: t('common.table.action'),
                  priority: 'essential' as const,
                  fixed: mobile ? (false as const) : ('right' as const),
                  render: (_: unknown, r: AuditEvent) => (
                    <Button type="link" size="small" onClick={() => setSelected(r)}>
                      {t('common.actions.details')}
                    </Button>
                  )
                }
              ]
            : [])
        ]}
      />
      <AuditDetailDrawer record={selected} close={() => setSelected(undefined)} />
    </>
  );
}

function LoginSessions() {
  const { api, user, logout } = useAuth(),
    { t } = useI18n(),
    { confirmAudited } = useConfirm(),
    navigate = useNavigate(),
    apiMessage = useApiMessage();
  const canRevokeLoginSession = isAuditAdmin(user);
  const [page, setPage] = useState(1);
  const loginSessions = useResource<LoginSessionListResponse>(
    '/api/v1/audits/login-sessions?limit=50&offset=' + (page - 1) * 50
  );
  const confirmRevokeLoginSession = (record: LoginSession) => {
    const kickingSelf = record.current;
    void confirmAudited({
      title: t('console.audit.offline'),
      impacts: [record.username],
      description: kickingSelf ? t('console.audit.selfImpact') : t('console.audit.otherImpact'),
      okText: t('console.audit.offline'),
      cancelText: t('common.actions.cancel'),
      onConfirm: async ({ reason }) => {
        try {
          await api.post(`/api/v1/audits/login-sessions/${encodeURIComponent(record.sid)}/revoke`, undefined, reason);
          apiMessage.success(t('console.audit.ended'));
          if (kickingSelf) {
            await logout();
            navigate('/login');
            return;
          }
          loginSessions.reload();
        } catch (error) {
          const status = (error as ApiError).status;
          if (status === 404) {
            apiMessage.error(t('console.audit.alreadyEnded'));
            loginSessions.reload();
            return;
          }
          throw new Error(t('console.audit.endFailed'));
        }
      }
    });
  };

  return (
    <>
      <Typography.Paragraph type="secondary">{t('console.audit.loginHint')}</Typography.Paragraph>
      <DataTable<LoginSession>
        {...tableState(loginSessions)}
        rowKey="sid"
        dataSource={loginSessions.data?.items ?? []}
        pagination={{
          current: page,
          pageSize: 50,
          total: loginSessions.data?.total,
          showSizeChanger: false,
          hideOnSinglePage: true,
          onChange: setPage
        }}
        empty={{ title: t('console.audit.noLogins') }}
        columns={[
          {
            title: t('common.table.user'),
            priority: 'essential',
            render: (_value: unknown, record: LoginSession) => (
              <Space>
                <span>{record.username}</span>
                {record.current ? <Tag>{t('console.audit.current')}</Tag> : null}
              </Space>
            )
          },
          {
            title: t('console.audit.loginMethod'),
            dataIndex: 'method',
            render: (value: string) => loginSessionMethod(value, t)
          },
          { title: 'IP', priority: 'optional', dataIndex: 'ip', render: (value: string) => value || '—' },
          { title: t('console.audit.loginTime'), dataIndex: 'issued_at', render: (value) => <TimeText value={value} /> },
          ...(canRevokeLoginSession
            ? [
                {
                  title: t('common.table.action'),
                  priority: 'essential' as const,
                  render: (_value: unknown, record: LoginSession) => (
                    <Button danger size="small" onClick={() => confirmRevokeLoginSession(record)}>
                      {t('console.audit.offline')}
                    </Button>
                  )
                }
              ]
            : [])
        ]}
      />
    </>
  );
}
