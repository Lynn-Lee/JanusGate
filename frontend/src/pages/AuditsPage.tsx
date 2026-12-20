import { OnlineSessionTable } from './OnlineSessionTable';
import dayjs from 'dayjs';
import { useConfirm } from '../hooks/useConfirm';
import { useI18n } from '../i18n';
import { DataTable, PageHeader, StatusBadge, TimeText } from '../ui';
import { Button, Card, Descriptions, Drawer, DatePicker, Pagination, Modal, Select, Space, Statistic, Table, Tabs, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import type { ApiError } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import { GraphicalReplayView } from '../components/GraphicalReplayView';
import { ErrorState, LoadingState } from '../components/StatusView';
import { getErrorMessage, useApiData, useApiMessage } from './pageUtils';
import { GovernanceReportCard } from './settings/GovernancePanels';
import { SqlReportPanel } from './settings/SqlReportPanel';
import { canReadReports, canWriteReports } from './settings/permissions';
import type {
  AuditComplianceReport,
  AuditEvent,
  AuditListResponse,
  AuditReportSummary,
  LoginSession,
  LoginSessionListResponse,
  OnlineSessionListResponse
} from './types';

export const auditMetadataRedactedKeys = [
  'password',
  'passwd',
  'secret',
  'token',
  'access_token',
  'refresh_token',
  'api_key',
  'private_key',
  'authorization',
  'cookie',
  'credential',
  'credentials',
  'ssh_key',
  'connection_string',
  'dsn'
];

const typedLogTabs = ['operate', 'activity', 'file', 'password', 'job'] as const;

export const AUDIT_PAGE_SIZE = 50;

export function safeMetadata(metadata: Record<string, unknown>) {
  return JSON.stringify(
    metadata,
    (key, value) => (auditMetadataRedactedKeys.some((item) => key.toLowerCase().includes(item)) ? '******' : value),
    2
  );
}

const operateActionLabels: Record<string, string> = {
  'asset.create': '创建',
  'account.create': '创建',
  'asset.update': '更新',
  'account.update': '更新',
  'asset.delete': '删除',
  'account.rotation.schedule': '发起轮换'
};

const resourceKindLabels: Record<string, string> = {
  asset: '资产',
  account: '账号'
};

const passwordModeLabels: Record<string, string> = {
  'password.change': '自助改密',
  'credential.rotate': '轮换'
};

function unmapped(record: AuditEvent): string {
  return record.event_type;
}

function displayActor(record: AuditEvent): string {
  if (record.actor_id === 'system' || record.actor_username === 'system') {
    return '系统';
  }
  return record.actor_username || record.actor_id;
}

function operateAction(record: AuditEvent): string {
  return operateActionLabels[record.action] ?? unmapped(record);
}

function operateResource(record: AuditEvent): string {
  const kind = resourceKindLabels[record.resource_type];
  const name = record.metadata.resource_name;
  if (kind && typeof name === 'string' && name) return `${kind} · ${name}`;
  return unmapped(record);
}

function operateSummary(record: AuditEvent): string {
  if (operateActionLabels[record.action] !== '更新') return '—';
  const fields = record.metadata.changed_fields;
  if (!Array.isArray(fields)) return '—';
  const names = fields.filter((item): item is string => typeof item === 'string' && item.length > 0);
  if (!names.length) return '—';
  return `修改了：${names.join('、')}`;
}

function passwordAccount(record: AuditEvent): string {
  if (record.action === 'password.change') return '登录密码';
  const username = record.metadata.account_username;
  const assetName = record.metadata.asset_name;
  if (typeof username === 'string' && username && typeof assetName === 'string' && assetName) {
    return `${username} @ ${assetName}`;
  }
  return unmapped(record);
}

function passwordMode(record: AuditEvent): string {
  return passwordModeLabels[record.action] ?? unmapped(record);
}

function resultCode(record: AuditEvent) {
  const status = record.metadata.status;
  if (record.event_type === 'auth.login.rate_limited') return 'rate_limited';
  if (record.event_type.endsWith('.failed') || status === 'failed') return 'failed';
  if (['auth.login.succeeded', 'auth.logout', 'auth.session.revoked'].includes(record.event_type)) return 'completed';
  return typeof status === 'string' ? status : '';
}

function resultLabel(record: AuditEvent) {
  const status = resultCode(record);
  return ['completed', 'success', 'delivered', 'failed', 'pending', 'rate_limited'].includes(status)
    ? <StatusBadge domain="audit_result" status={status} /> : unmapped(record);
}

function jobTypeLabel(record: AuditEvent): string {
  const jobType = record.metadata.job_type;
  if (jobType === 'ansible.playbook') {
    const name = typeof record.metadata.playbook_name === 'string' ? record.metadata.playbook_name : '';
    const label = `Playbook：${name}`;
    return record.metadata.check_mode === true ? `${label}（检查模式）` : label;
  }
  if (jobType === 'job.adhoc') return '临时命令';
  return unmapped(record);
}

function newestFirst(items: AuditEvent[]): AuditEvent[] {
  return [...items].sort((left, right) => {
    if (left.sequence_number !== right.sequence_number) return right.sequence_number - left.sequence_number;
    return right.created_at.localeCompare(left.created_at);
  });
}

const operateColumns: ColumnsType<AuditEvent> = [
  { title: '时间', dataIndex: 'created_at', render: value => <TimeText value={value} /> },
  { title: '操作人', render: (_value, record) => displayActor(record) },
  { title: '动作', render: (_value, record) => operateAction(record) },
  { title: '资源', render: (_value, record) => operateResource(record) },
  { title: '摘要', render: (_value, record) => operateSummary(record) }
];

const passwordColumns: ColumnsType<AuditEvent> = [
  { title: '时间', dataIndex: 'created_at', render: value => <TimeText value={value} /> },
  { title: '操作人', render: (_value, record) => displayActor(record) },
  { title: '账号', render: (_value, record) => passwordAccount(record) },
  { title: '方式', render: (_value, record) => passwordMode(record) },
  { title: '结果', render: (_value, record) => resultLabel(record) }
];

const jobColumns: ColumnsType<AuditEvent> = [
  { title: '时间', dataIndex: 'created_at', render: value => <TimeText value={value} /> },
  { title: '发起人', render: (_value, record) => displayActor(record) },
  { title: '作业类型', render: (_value, record) => jobTypeLabel(record) },
  {
    title: '目标数',
    render: (_value, record) => (typeof record.metadata.target_count === 'number' ? String(record.metadata.target_count) : '-')
  },
  { title: '结果', render: (_value, record) => resultLabel(record) }
];

const activityMethodLabels: Record<string, string> = {
  password: '密码',
  totp: 'TOTP',
  sms: '短信',
  email: '邮件',
  security_key: '安全密钥',
  passkey: '通行密钥',
  oidc: 'OIDC',
  oauth2: 'OAuth2',
  cas: 'CAS',
  saml: 'SAML',
  '2fa': '二次验证'
};

const loginSessionMethodLabels = activityMethodLabels;

function activityEvent(record: AuditEvent): string {
  if (
    record.event_type === 'auth.login.succeeded'
    || record.event_type === 'auth.login.failed'
    || record.event_type === 'auth.login.rate_limited'
  ) {
    return '登录';
  }
  if (record.event_type === 'auth.logout') return '登出';
  if (record.event_type === 'auth.session.revoked') {
    const operator = record.metadata.operator_username;
    const name = typeof operator === 'string' && operator ? operator : displayActor(record);
    return `被强制下线（操作人：${name}）`;
  }
  return unmapped(record);
}

function activityMethod(record: AuditEvent): string {
  const method = record.metadata.method;
  if (typeof method !== 'string' || !method) return '—';
  return activityMethodLabels[method] ?? method;
}

function activityIp(record: AuditEvent): string {
  const ip = record.metadata.ip;
  return typeof ip === 'string' && ip ? ip : '—';
}

function activityUser(record: AuditEvent) {
  if (record.event_type === 'auth.login.rate_limited') {
    const attempted = record.metadata.attempted_username;
    if (typeof attempted !== 'string' || !attempted) return '—';
    return (
      <span>
        {attempted}
        <Typography.Text type="secondary">（尝试）</Typography.Text>
      </span>
    );
  }
  if (record.event_type !== 'auth.login.failed') return displayActor(record);
  const attempted = record.metadata.attempted_username;
  const name = typeof attempted === 'string' && attempted ? attempted : displayActor(record);
  return (
    <span>
      {name}
      <Typography.Text type="secondary">（尝试）</Typography.Text>
    </span>
  );
}

const activityColumns: ColumnsType<AuditEvent> = [
  { title: '时间', dataIndex: 'created_at', render: value => <TimeText value={value} /> },
  { title: '用户', render: (_value, record) => activityUser(record) },
  { title: '事件', render: (_value, record) => activityEvent(record) },
  { title: '方式', render: (_value, record) => activityMethod(record) },
  { title: 'IP', render: (_value, record) => activityIp(record) },
  { title: '结果', render: (_value, record) => resultLabel(record) }
];

const typedColumns: Record<string, ColumnsType<AuditEvent> | undefined> = {
  operate: operateColumns,
  activity: activityColumns,
  password: passwordColumns,
  job: jobColumns
};

function isAuditAdmin(user: { is_superuser?: boolean; permissions?: string[] } | null): boolean {
  return Boolean(user?.is_superuser || user?.permissions?.includes('admin'));
}

function loginSessionMethod(method: string): string {
  return loginSessionMethodLabels[method] ?? (method || '—');
}

export function AuditsPage() {
  const { api, user, logout } = useAuth();
  const navigate = useNavigate();
  const { confirmLocal } = useConfirm();
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  const keyword = params.get('q') ?? '';
  const categories = ['workflow', 'session', 'auth'] as const;
  const category = categories.find(item => item === params.get('category'));
  const result = (['success', 'failed', 'pending', 'rate_limited'] as const).find(item => item === params.get('result'));
  const from = dayjs(params.get('from'));
  const to = dayjs(params.get('to'));
  const requestedPage = Number(params.get('page'));
  const page = Number.isSafeInteger(requestedPage) && requestedPage > 1 ? requestedPage : 1;
  const filter = (values: Record<string, string | undefined>) => {
    const next = new URLSearchParams(params);
    next.delete('page');
    for (const [key, value] of Object.entries(values)) {
      if (value) next.set(key, value);
      else next.delete(key);
    }
    setParams(next, { replace: true });
  };
  const apiMessage = useApiMessage();
  const canRevokeLoginSession = isAuditAdmin(user);
  const showSqlReports = canReadReports(Boolean(user?.is_superuser), user?.permissions ?? []);
  const writeSqlReports = canWriteReports(Boolean(user?.is_superuser), user?.permissions ?? []);
  const [selected, setSelected] = useState<AuditEvent | null>(null);
  const [activeTab, setActiveTab] = useState('all');
  const [downloadingCompliance, setDownloadingCompliance] = useState(false);
  const [complianceReport, setComplianceReport] = useState<AuditComplianceReport | null>(null);
  const [activityPage, setActivityPage] = useState(1);
  const [loginSessionPage, setLoginSessionPage] = useState(1);
  const summary = useApiData(() => api.get<AuditReportSummary>('/api/v1/audits/reports/summary'), []);
  const query = new URLSearchParams();
  if (category) query.set('category', category);
  if (page > 1) query.set('offset', String((page - 1) * AUDIT_PAGE_SIZE));
  const path = '/api/v1/audits/events' + (query.size ? '?' + query : '');
  const events = useApiData(() => api.get<AuditListResponse>(path), [path]);
  const needle = keyword.trim().toLowerCase();
  const filtered = (events.data?.items ?? []).filter(event => {
    if (category && event.category !== category && !event.event_type.startsWith(category + '.')) return false;
    if (from.isValid() && dayjs(event.created_at).isBefore(from)) return false;
    if (to.isValid() && dayjs(event.created_at).isAfter(to)) return false;
    const status = resultCode(event);
    if (result && !(result === 'success' ? ['completed', 'delivered', 'success'].includes(status) : result === status)) return false;
    if (!needle) return true;
    return [event.actor_username, event.actor_id, event.event_type, event.action, event.resource_type,
      event.resource_id, event.metadata.resource_name, event.session_id, event.message]
      .some(value => typeof value === 'string' && value.toLowerCase().includes(needle));
  });
  const operateLogs = useApiData(() => api.get<AuditListResponse>('/api/v1/audits/operate-logs'), []);
  const activityLogs = useApiData(
    () => api.get<AuditListResponse>(
      `/api/v1/audits/activity-logs?limit=${AUDIT_PAGE_SIZE}&offset=${(activityPage - 1) * AUDIT_PAGE_SIZE}`
    ),
    [activityPage]
  );
  const fileTransfers = useApiData(() => api.get<AuditListResponse>('/api/v1/audits/file-transfers'), []);
  const passwordChanges = useApiData(() => api.get<AuditListResponse>('/api/v1/audits/password-changes'), []);
  const jobLogs = useApiData(() => api.get<AuditListResponse>('/api/v1/audits/job-logs'), []);
  const onlineSessions = useApiData(() => api.get<OnlineSessionListResponse>('/api/v1/audits/online-sessions'), []);
  const loginSessions = useApiData(
    () => api.get<LoginSessionListResponse>(
      `/api/v1/audits/login-sessions?limit=${AUDIT_PAGE_SIZE}&offset=${(loginSessionPage - 1) * AUDIT_PAGE_SIZE}`
    ),
    [loginSessionPage]
  );
  const [replayRecordingId, setReplayRecordingId] = useState<number | null>(null);
  const [replayableBySession, setReplayableBySession] = useState<Record<string, number>>({});


  useEffect(() => {
    const sessionIds = new Set<string>();
    for (const source of [events.data, operateLogs.data, activityLogs.data]) {
      for (const item of source?.items ?? []) {
        if (item.session_id) sessionIds.add(item.session_id);
      }
    }
    for (const item of onlineSessions.data?.items ?? []) {
      sessionIds.add(item.id);
    }
    if (!sessionIds.size) {
      setReplayableBySession({});
      return;
    }
    const ids = Array.from(sessionIds).join(',');
    let cancelled = false;
    void api
      .get<{ items: Record<string, number> }>(`/api/v1/session-recordings/graphical-replayable?session_ids=${encodeURIComponent(ids)}`)
      .then((payload) => {
        if (!cancelled) setReplayableBySession(payload.items ?? {});
      })
      .catch(() => {
        if (!cancelled) setReplayableBySession({});
      });
    return () => {
      cancelled = true;
    };
  }, [api, events.data, operateLogs.data, activityLogs.data, onlineSessions.data]);

  const typedSources: Record<string, ReturnType<typeof useApiData<AuditListResponse>>> = {
    operate: operateLogs,
    activity: activityLogs,
    file: fileTransfers,
    password: passwordChanges,
    job: jobLogs
  };

  const confirmRevokeLoginSession = (record: LoginSession) => {
    const kickingSelf = record.current;
    void confirmLocal({
      title: t('console.audit.offline'),
      impacts: [record.username],
      description: kickingSelf
        ? '这是你当前的会话，下线后你将被登出。'
        : '下线后该会话立即失效，对方需要重新登录。',
      okText: t('console.audit.offline'),
      cancelText: '取消',
      onConfirm: async () => {
        try {
          await api.post(`/api/v1/audits/login-sessions/${encodeURIComponent(record.sid)}/revoke`);
          apiMessage.success('已下线');
          if (kickingSelf) {
            await logout();
            navigate('/login');
            return;
          }
          loginSessions.reload();
        } catch (error) {
          const status = (error as ApiError).status;
          if (status === 404) {
            apiMessage.error('该会话已不在线');
            loginSessions.reload();
            return;
          }
          throw new Error('下线失败');
        }
      }
    });
  };

  const downloadComplianceReport = async () => {
    setDownloadingCompliance(true);
    try {
      const report = await api.get<AuditComplianceReport>('/api/v1/audits/reports/compliance?template=soc2-access');
      setComplianceReport(report);
      const blob = new Blob([JSON.stringify(report, null, 2)], { type: report.content_type });
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = report.download_filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      apiMessage.success('合规报表已生成');
    } catch (error) {
      apiMessage.error(getErrorMessage(error));
    } finally {
      setDownloadingCompliance(false);
    }
  };

  const renderEventTable = (
    source: ReturnType<typeof useApiData<AuditListResponse>>,
    emptyText: string,
    columns?: ColumnsType<AuditEvent>,
    sortNewest = false,
    serverPage?: { current: number; onChange: (page: number) => void }
  ) => (
    <DataTable
          loading={source.loading} error={source.error} errorRequestId={source.requestId} onRefresh={source.reload}
          search={source === events ? { value: keyword, placeholder: t('console.audit.search'), onChange: q => filter({ q }) } : undefined}
          filters={source === events && <>
            <Select aria-label={t('console.audit.type')} placeholder={t('console.audit.type')} allowClear
              value={category} onChange={category => filter({ category })}
              options={categories.map(value => ({ value, label: t(`console.audit.${value}`) }))} />
            <Select aria-label={t('console.audit.result')} placeholder={t('console.audit.result')} allowClear
              value={result} onChange={result => filter({ result })}
              options={(['success', 'failed', 'pending', 'rate_limited'] as const).map(value =>
                ({ value, label: t(`status.audit_result.${value}`) }))} />
            <DatePicker.RangePicker showTime placeholder={[t('console.audit.rangeStart'), t('console.audit.rangeEnd')]}
              value={from.isValid() && to.isValid() ? [from, to] : null}
              onChange={range => filter({ from: range?.[0]?.toISOString(), to: range?.[1]?.toISOString() })} />
            <Button onClick={() => filter({ q: '', category: '', result: '', from: '', to: '' })}>{t('common.actions.reset')}</Button>
          </>}
          rowKey="id"
          dataSource={(source === events ? filtered : sortNewest ? newestFirst(source.data?.items ?? []) : (source.data?.items ?? [])).map((item) => ({
            ...item,
            graphical_recording_id: item.session_id ? replayableBySession[item.session_id] : undefined
          }))}
          pagination={serverPage
            ? {
                current: serverPage.current,
                pageSize: AUDIT_PAGE_SIZE,
                total: source.data?.total ?? 0,
                showSizeChanger: false,
                hideOnSinglePage: true,
                onChange: serverPage.onChange
              }
            : undefined}
          empty={{ title: emptyText }}
          columns={columns ?? [
            { title: t('console.audit.time'), dataIndex: 'created_at', render: value => <TimeText value={value} /> },
            { title: t('console.audit.actor'), dataIndex: 'actor_username' },
            { title: t('console.audit.type'), dataIndex: 'event_type' },
            { title: t('console.audit.resource'), render: (_: unknown, record: AuditEvent) => `${record.resource_type}:${record.resource_id}` },
            { title: t('console.audit.level'), dataIndex: 'severity', render: value => <StatusBadge domain="audit_severity" status={value} /> },
            { title: t('console.audit.result'), render: (_: unknown, record: AuditEvent) => resultCode(record) ? resultLabel(record) : record.message || '—' },
            {
              title: t('console.audit.actions'), fixed: 'right',
              render: (_: unknown, record: AuditEvent) => (
                <Space>
                  {(record as AuditEvent & { graphical_recording_id?: number }).graphical_recording_id ? (
                    <Button
                      size="small"
                      onClick={() =>
                        setReplayRecordingId(
                          (record as AuditEvent & { graphical_recording_id?: number }).graphical_recording_id ?? null
                        )
                      }
                    >
                      重放
                    </Button>
                  ) : null}
                  <Button type="link" size="small" onClick={() => setSelected(record)}>{t('common.actions.details')}</Button>
                </Space>
              )
            }
          ]}
    />
  );

  return (
    <section className="jg-page">
      <PageHeader title={t('nav.menu.audits')} subtitle={t('console.audit.subtitle')}
        actions={<Button type="primary" loading={downloadingCompliance} onClick={downloadComplianceReport}>
          {t('console.audit.download')}
        </Button>} />
      <div className="jg-card-grid">
        <Card>
          {summary.loading ? <LoadingState /> : null}
          {summary.error ? <ErrorState message={summary.error} requestId={summary.requestId} onRetry={summary.reload} /> : null}
          {!summary.loading && !summary.error ? (
            <Statistic title={t('console.audit.total')} value={summary.data?.total ?? 0} />
          ) : null}
        </Card>
        <Card>
          <Statistic title={t('console.audit.high')} value={summary.data?.high_or_critical_total ?? 0} valueStyle={{ color: 'var(--jg-danger-fg)' }} />
        </Card>
        <Card>
          <Statistic title={t('console.audit.siem')} value={summary.data?.by_siem_delivery_status.failed ?? 0} />
        </Card>
        <Card>
          <Statistic title={t('console.audit.compliance')} value={complianceReport?.total ?? 0} />
          {complianceReport ? (
            <Typography.Text type="secondary" copyable>
              {complianceReport.report_signature}
            </Typography.Text>
          ) : null}
        </Card>
      </div>
      <GovernanceReportCard />
      {showSqlReports ? <SqlReportPanel canWrite={writeSqlReports} /> : null}
      <Card>
        <Tabs
          activeKey={activeTab}
          onChange={setActiveTab}
          destroyOnHidden
          items={[
            {
              key: 'all',
              label: t('console.audit.all'),
              children: (
                <>
                  {events.data && events.data.total > events.data.items.length &&
                    <div className="jg-row jg-block">
                      <span>{t('console.audit.scope', { count: events.data.items.length, total: events.data.total })}</span>
                      <Pagination size="small" current={page} pageSize={AUDIT_PAGE_SIZE} total={events.data.total}
                        showSizeChanger={false} onChange={page => filter({ page: String(page) })} />
                    </div>}
                  {renderEventTable(events, t('console.audit.empty'))}
                </>
              )
            },
            ...typedLogTabs.map(key => {
              const tab = { key, label: t(`console.audit.${key}`) };
              const columns = typedColumns[tab.key];
              return {
                key: tab.key,
                label: tab.label,
                children: renderEventTable(
                  typedSources[tab.key],
                  columns ? '还没有记录' : `暂无${tab.label}。`,
                  columns,
                  tab.key !== 'activity' && Boolean(columns),
                  tab.key === 'activity'
                    ? { current: activityPage, onChange: setActivityPage }
                    : undefined
                )
              };
            }),
            {
              key: 'login-sessions',
              label: t('console.audit.login'),
              children: (
                <>
                  <Typography.Paragraph type="secondary">
                    仅列出本次上线后签发的登录会话；会话缓存重启后列表会清空，历史登录记录请看活动日志。
                  </Typography.Paragraph>
                  {loginSessions.loading ? <LoadingState /> : null}
                  {loginSessions.error ? <ErrorState message={loginSessions.error} requestId={loginSessions.requestId} onRetry={loginSessions.reload} /> : null}
                  {!loginSessions.loading && !loginSessions.error ? (
                    <Table
                      rowKey="sid"
                      dataSource={loginSessions.data?.items ?? []}
                      pagination={{
                        current: loginSessionPage,
                        pageSize: AUDIT_PAGE_SIZE,
                        total: loginSessions.data?.total ?? 0,
                        showSizeChanger: false,
                        hideOnSinglePage: true,
                        onChange: setLoginSessionPage
                      }}
                      locale={{ emptyText: '没有在线的登录会话' }}
                      columns={[
                        {
                          title: '用户',
                          render: (_value: unknown, record: LoginSession) => (
                            <Space>
                              <span>{record.username}</span>
                              {record.current ? <Tag>当前会话</Tag> : null}
                            </Space>
                          )
                        },
                        { title: '登录方式', dataIndex: 'method', render: (value: string) => loginSessionMethod(value) },
                        { title: 'IP', dataIndex: 'ip', render: (value: string) => value || '—' },
                        { title: '登录时间', dataIndex: 'issued_at', render: value => <TimeText value={value} /> },
                        ...(canRevokeLoginSession
                          ? [{
                              title: '操作',
                              render: (_value: unknown, record: LoginSession) => (
                                <Button danger size="small" onClick={() => confirmRevokeLoginSession(record)}>
                                  {t('console.audit.offline')}
                                </Button>
                              )
                            }]
                          : [])
                      ]}
                    />
                  ) : null}
                </>
              )
            },
            {
              key: 'online',
              label: t('console.audit.pam'),
              children: <OnlineSessionTable source={onlineSessions} />
            }
          ]}
        />
      </Card>
      <Drawer title="审计详情" open={Boolean(selected)} onClose={() => setSelected(null)} width={560}>
        {selected ? (
          <Descriptions column={1} bordered size="small">
            <Descriptions.Item label="事件 ID">{selected.id}</Descriptions.Item>
            <Descriptions.Item label="动作">{selected.action}</Descriptions.Item>
            <Descriptions.Item label="会话">{selected.session_id || '-'}</Descriptions.Item>
            <Descriptions.Item label="metadata"><pre>{safeMetadata(selected.metadata)}</pre></Descriptions.Item>
          </Descriptions>
        ) : null}
      </Drawer>
      <Modal
        title="图形会话重放窗口"
        open={replayRecordingId != null}
        footer={null}
        width="90vw"
        destroyOnHidden
        closable={false}
        styles={{ header: { display: 'none' }, body: { padding: 0 } }}
        onCancel={() => setReplayRecordingId(null)}
      >
        {replayRecordingId != null ? (
          <GraphicalReplayView recordingId={replayRecordingId} onClose={() => setReplayRecordingId(null)} />
        ) : null}
      </Modal>
    </section>
  );
}
