import { AlertOutlined, CloudServerOutlined, DesktopOutlined, FileProtectOutlined, ReloadOutlined } from '@ant-design/icons';
import { Button, Card, Switch, Tooltip } from 'antd';
import { useEffect, useState, type ReactNode } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { DataState, DataTable, EntityRef, PageHeader, RequestId, StatusBadge, TimeText } from '../../ui';
import { QueryBlock } from '../QueryBlock';
import { useAccess, useResource, type QueryState } from '../queries';
import type { AuditEvent, AuditReportSummary, ListResponse, OnlineSession, TreeAsset, WorkflowRequest } from '../types';
import { OnboardingChecklistCard } from './OnboardingChecklistCard';
import './console.css';

function Metric({ query, label, value, to, icon, tone, children }: {
  query: QueryState; label: string; value?: number; to?: string; icon: ReactNode; tone: string; children?: ReactNode
}) {
  if (query.error) return <DataState variant="error" title={label} message={query.error}
    requestId={query.requestId} onRetry={query.reload} />;
  return <QueryBlock query={query} rows={2}><article className="jg-stat jg-kpi" aria-busy={query.loading}>
    <div className="jg-w2-between">{to ? <Link to={to}>{label}</Link> : label}<span data-tone={tone}>{icon}</span></div>
    <strong className="jg-tabular" data-danger={tone === 'danger'}>{value ?? '—'}</strong>
    <div className="jg-w2-between jg-kpi-foot">{children}{to && <span aria-hidden>→</span>}</div>
  </article></QueryBlock>;
}

const newest = (a: { created_at: string }, b: { created_at: string }) => Date.parse(b.created_at) - Date.parse(a.created_at);

export default function ConsoleOverviewPage() {
  const { can, menu } = useAccess();
  const { t } = useI18n();
  const navigate = useNavigate();
  const [auto, setAuto] = useState(false);
  const [time, setTime] = useState(Date.now);
  useEffect(() => {
    if (!auto) return;
    const handle = setInterval(() => setTime(Date.now()), 30000);
    return () => clearInterval(handle);
  }, [auto]);
  const audit = can('audit:read');
  const flows = menu('workflows');
  const read = can('assets:read');
  const write = menu('assets') && can('assets:write');
  const sessions = useResource<ListResponse<OnlineSession>>(audit && '/api/v1/audits/online-sessions', time);
  const requests = useResource<ListResponse<WorkflowRequest> & { pending_mine_count?: number }>(flows && '/api/v1/workflows/requests', time);
  const summary = useResource<AuditReportSummary>(audit && '/api/v1/audits/reports/summary', time);
  const login = useResource<{ total: number }>(audit && read && '/api/v1/audits/login-sessions?limit=1&offset=0', time);
  const assets = useResource<ListResponse<TreeAsset>>(read && '/api/v1/asset-nodes/ungrouped-assets', time);
  const high = useResource<ListResponse<AuditEvent>>(audit && '/api/v1/audits/events?severity=high&limit=5', time);
  const critical = useResource<ListResponse<AuditEvent>>(audit && '/api/v1/audits/events?severity=critical&limit=5', time);
  const queries = [sessions, requests, summary, login, assets, high, critical];
  const alerts = [...high.data?.items ?? [], ...critical.data?.items ?? []].sort(newest).slice(0, 5);
  const failedFeeds = [high, critical].filter(feed => feed.error);
  const [firstId, secondId] = [...new Set(failedFeeds.map(feed => feed.requestId).filter(Boolean))];
  const pending = requests.data?.items.filter(r => r.status === 'pending' && r.can_decide !== false).sort(newest) ?? [];
  const names = new Map(assets.data?.items.map(a => [String(a.id), a.name]));
  const siem = summary.data?.by_siem_delivery_status;
  const logs = menu('audits') ? '/console/audits' : undefined;
  const approvals = '/console/approvals';
  const monitor = menu('sessions') ? '/console/sessions' : logs;
  const more = (path?: string) => path && <Link to={path}>{t('workspace.home.viewAll')}</Link>;
  const empty = (path?: string) => <DataState variant="empty" compact title={t('common.state.empty')} action={more(path)} />;
  const actions = [
    [write, '/console/assets?action=create', t('console.assets.create')],
    [flows, approvals, t('nav.menu.approvals')],
    [logs, '/console/audits', t('nav.menu.audits')],
    [can('users:manage') || menu('rbac'), '/console/users', t('nav.menu.users')],
    [write, '/console/platforms', t('nav.menu.platforms')]
  ] as const;
  return <section className="jg-page">
    <PageHeader title={t('nav.menu.overview')} subtitle={t('console.overview.subtitle')} actions={<>
      <small className="jg-overview-updated">{t('console.overview.updated')} <TimeText value={time} mode="relative" /></small>
      <Switch checked={auto} aria-label={t('console.overview.autoRefresh')} onChange={setAuto} />{t('console.overview.autoRefresh')}
      <Button loading={queries.some(q => q.loading)} icon={<ReloadOutlined />} onClick={() => setTime(Date.now())}>{t('common.actions.refresh')}</Button>
    </>} />
    {!audit && !flows && !read && <DataState variant="empty" title={t('nav.space.empty')} description={t('nav.space.contact')} />}
    <OnboardingChecklistCard revision={time} />
    <div className="jg-kpis">
      {audit && <Metric query={sessions} label={t('console.overview.kpiOnlineSessions')} value={sessions.data?.total}
        icon={<DesktopOutlined />} tone="success" to={monitor} />}
      {flows && <Metric query={requests} label={t('console.overview.kpiPendingApprovals')} value={requests.data?.pending_mine_count ?? pending.length}
        icon={<FileProtectOutlined />} tone={pending.length ? 'warning' : 'neutral'} to={approvals} />}
      {audit && <Metric query={summary} label={t('console.overview.kpiHighAlerts')} value={summary.data?.high_or_critical_total}
        icon={<AlertOutlined />} tone={summary.data?.high_or_critical_total ? 'danger' : 'neutral'} to={logs}>
        {t('console.overview.siemFailed', { count: (siem?.failed ?? 0) + (siem?.dead_letter ?? 0) })}</Metric>}
      {read && <Metric query={assets} label={t('console.overview.kpiManagedAssets')} value={assets.data?.items.length}
        icon={<CloudServerOutlined />} tone="info" to={write ? '/console/assets' : undefined}>
        {audit && (login.error ? <Tooltip title={login.requestId || login.error}><Button danger type="link" size="small"
          icon={<ReloadOutlined />} onClick={login.reload}>{t('console.overview.unavailable')}</Button></Tooltip> :
          login.data && t('console.overview.loginSessions', { count: login.data.total }))}
      </Metric>}
    </div>
    {actions.some(([show]) => show) && <div className="jg-row jg-w2-actions"><strong>{t('console.overview.quickActions')}</strong>
      {actions.map(([show, path, label]) => show && <Button key={path} onClick={() => navigate(path)}>{label}</Button>)}
    </div>}
    <div className="jg-overview-columns">
      {audit && <Card title={t('console.overview.kpiOnlineSessions')} extra={more(monitor)}>
        <QueryBlock query={sessions}>{sessions.data?.items.length ?
          <DataTable rowKey="id" pagination={false} showDensityToggle={false} dataSource={sessions.data.items.slice(0, 5)}
            className="jg-session-summary" tableLayout="fixed" scroll={{ x: 440 }}
            loading={sessions.loading} columns={[
              { title: t('common.table.asset'), render: (_, s) => <>
                <EntityRef kind="asset" id={s.asset_id} name={names.get(s.asset_id)} copyable={false} />
                <div className="jg-mono">{s.protocol.toUpperCase()}</div></> },
              { title: t('common.table.account'), render: (_, s) => <>
                <EntityRef kind="account" id={s.account_id} copyable={false} />
                <div className="jg-mono">{s.client_ip}</div></> },
              { title: t('common.table.status'), width: 114, render: (_, s) => <StatusBadge domain="session" status={s.status} pulse /> },
              { title: t('console.audit.time'), width: 96, render: (_, s) => <TimeText value={s.updated_at} mode="relative" /> }
            ]} /> : empty(monitor)}</QueryBlock>
      </Card>}
      {flows && <Card title={t('console.overview.kpiPendingApprovals')} extra={more(approvals)}>
        <QueryBlock query={requests}>{pending.length ? pending.slice(0, 5).map(r => <div className="jg-brief" key={r.id}>
          <EntityRef kind="user" id={r.requester_id} name={r.requester_username} />
          <EntityRef kind="asset" id={r.asset_id} name={r.asset_name || names.get(r.asset_id)}
            meta={r.protocol.toUpperCase() + ' · ' + t('console.overview.minutes', { count: r.requested_ttl_seconds / 60 })} />
          <Tooltip title={r.reason}><span className="jg-ellipsis jg-ellipsis-sm">{r.reason}</span></Tooltip>
          <StatusBadge domain="workflow" status={r.status} /><TimeText mode="relative" value={r.created_at} />
          <Link to={approvals + '?requestId=' + encodeURIComponent(r.id)}>{t('console.overview.review')}</Link>
        </div>) : empty(approvals)}</QueryBlock>
      </Card>}
    </div>
    {audit && <Card title={t('console.overview.recentAlerts')} extra={more(logs)}>
      {failedFeeds.length > 0 && <DataState variant="error" requestId={firstId}
        message={<>{[...new Set(failedFeeds.map(feed => feed.error))].join(' · ')}{secondId && <RequestId value={secondId} />}</>}
        onRetry={() => failedFeeds.forEach(feed => feed.reload())} />}
      {(alerts.length || high.loading || critical.loading) ? <DataTable rowKey="id" pagination={false} showDensityToggle={false}
        loading={high.loading || critical.loading} dataSource={alerts} columns={[
          { title: t('console.audit.level'), render: (_, e) => <StatusBadge domain="audit_severity" status={e.severity} /> },
          { title: t('console.audit.type'), dataIndex: 'event_type', className: 'jg-mono' },
          { title: t('console.audit.actor'), render: (_, e) => <EntityRef kind="user" id={e.actor_id} name={e.actor_username} /> },
          { title: t('console.audit.resource'), render: (_, e) => <EntityRef kind={e.resource_type === 'user' ? 'user' : 'asset'}
            id={e.resource_id} name={e.resource_type} showId /> },
          { title: t('common.table.summary'), dataIndex: 'message', ellipsis: true },
          { title: t('console.audit.time'), render: (_, e) => <TimeText value={e.created_at} /> }
        ]} /> : !high.error && !critical.error && empty(logs)}
    </Card>}
  </section>;
}
