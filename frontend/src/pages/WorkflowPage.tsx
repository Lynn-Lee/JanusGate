import { useUrlFilters } from '../hooks/useUrlFilters';
import { useAssetsById } from './assets/assetQueries';
import { Overlay } from '../ui/Overlay';
import { useState } from 'react';
import { Button, Alert, Badge, Select, Switch, Tabs, Typography } from 'antd';
import { useLocation } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { DataState, DataTable, PageHeader, RowActions, EntityRef, StatusBadge, TimeText } from '../ui';
import { useApiMessage } from './pageUtils';
import { tableState, useAccess, useResource } from './queries';
import { CreateRequestDrawer } from './workflow/CreateRequestDrawer';
import { RequestDetailDrawer } from './workflow/RequestDetailDrawer';
import { ConnectDrawer } from './assets/ConnectDrawer';
import type { JitGrant, ListResponse, WorkflowRequest } from './types';
import { useBatchActions } from '../hooks/useBatchActions';
import { useDecisions } from './workflow/useDecisions';
import {
  hasTicketFlow,
  hostKeyMeta,
  isCommandReview,
  isLoginRequest,
  isAssetLoginReview,
  ticketTypeLabel
} from './workflow/requestTypes';
function commandText(request: WorkflowRequest): string {
  const raw = request.metadata?.command;
  return typeof raw === 'string' ? raw : '';
}

function truncateCommand(command: string, max = 80): string {
  if (command.length <= max) return command;
  return `${command.slice(0, max)}…`;
}

function FlowProgress({ request }: { request: WorkflowRequest }) {
  const { t } = useI18n();
  if (!hasTicketFlow(request)) {
    return null;
  }
  const steps = [...(request.steps ?? [])].sort((a, b) => a.level - b.level);
  const current = request.current_level ?? 1;
  const total = request.total_levels ?? steps.length;
  const currentStep = steps.find((step) => step.level === current);
  return (
    <div className="jg-stack-sm">
      <Typography.Text>{t('workspace.requests.level', { current, total })}</Typography.Text>
      <Typography.Text type="secondary">
        {t('workspace.requests.approvers', {
          names: (currentStep?.approver_usernames?.length ? currentStep.approver_usernames : currentStep?.approver_user_ids ?? []).join(t('common.table.separator')) || '-'
        })}
      </Typography.Text>

    </div>
  );
}

export function WorkflowPage() {
  const { user, api } = useAuth(),
    { t } = useI18n(),
    { can } = useAccess(),
    msg = useApiMessage(),
    location = useLocation();
  const approvals = location.pathname === '/console/approvals';
  const { params, update, q, filter, pagination } = useUrlFilters({
    tab: ['first', 'second'], status: ['pending','approved','rejected','revoked','expired']
  });
  const tab = params.get('tab') || 'first', status = params.get('status') || undefined;
  const kind = params.get('kind') || undefined, warning = params.get('warning') === '1';
  const requestId = params.get('requestId');
  const setDetail = (row?: WorkflowRequest) => update({ requestId: row?.id });
  const [creating, setCreating] = useState(!!location.state?.assetId);
  const [connect, setConnect] = useState<JitGrant>();
  const seed = params.has('create') ? {
    assetId: params.get('assetId') ?? undefined, accountId: params.get('accountId') ?? undefined,
    protocol: params.get('protocol') ?? undefined
  } : location.state;
  const closeCreate = () => {
    setCreating(false);
    update({ create: null, assetId: null, accountId: null, protocol: null });
  };
  const requests = useResource<ListResponse<WorkflowRequest>>('/api/v1/workflows/requests');
  const grants = useResource<ListResponse<JitGrant>>(!approvals && '/api/v1/workflows/grants/active');
  const assets = useAssetsById(approvals ? [] :
    [...requests.data?.items ?? [], ...grants.data?.items ?? []].map(item => item.asset_id));
  const inventory = assets.data ?? [];
  const mine = String(user?.id);
  const authorized = (r: WorkflowRequest) => {
    if (r.can_decide != null) return r.can_decide;
    if (r.requester_id === mine || r.status !== 'pending') return false;
    if (hasTicketFlow(r))
      return !!r.steps
        ?.find((step) => step.level === r.current_level && step.status === 'pending')
        ?.approver_user_ids.map(String)
        .includes(mine);
    if (isCommandReview(r) || isLoginRequest(r) || isAssetLoginReview(r)) {
      const ids = r.metadata?.reviewer_subject_ids;
      return Array.isArray(ids) && ids.length ? ids.map(String).includes(mine) : can('workflow:admin');
    }
    return can('workflow:admin') || can('workflow:approve');
  };
  const all = requests.data?.items ?? [];
  const matched = all.find(r => r.id === requestId);
  const single = useResource<WorkflowRequest>(!!requestId && !requests.loading && !matched &&
    '/api/v1/workflows/requests/' + encodeURIComponent(requestId!));
  const detail = matched ?? (single.data?.id === requestId ? single.data : undefined);
  const pending = all.filter(authorized);
  const rows = approvals
    ? tab === 'first'
      ? pending
      : all.filter((r) => !['pending', 'draft'].includes(r.status))
    : all.filter((r) => r.requester_id === mine);
  const visible = rows.filter(
    (r) =>
      (!status || r.status === status) &&
      (!kind || r.action === kind) &&
      (!warning || ['unknown', 'changed'].includes(hostKeyMeta(r)?.state || '')) &&
      [r.id, r.asset_id, r.account_id, r.reason, r.requester_username, r.requester_name, r.asset_name, r.target_account_name].join(' ').toLowerCase().includes(q.toLowerCase())
  );
  const refresh = () => {
    requests.reload();
    grants.reload();
    if (requestId) setDetail(undefined);
  };
  const [batchTtl, setBatchTtl] = useState(1800);
  const batch = useBatchActions<WorkflowRequest>({
    controls: busy => <label className="jg-row">{t('console.approvals.batchTtl')}
      <Select disabled={busy} value={batchTtl} onChange={setBatchTtl}
        options={[300, 600, 1800, 3600, 28800, 86400].map(value => ({ value, label: String(value) }))} />
    </label>,
    rows: visible, reload: refresh, eligible: r => r.status === 'pending' && authorized(r),
    name: r => [r.requester_name || r.requester_username, r.asset_name || r.asset_id,
      r.target_account_name || r.account_id, hostKeyMeta(r)?.fingerprint, r.id].filter(Boolean).join(' · '),
    actions: approvals && tab === 'first' && pending.length ? (['approve', 'reject'] as const).map(key => ({
      key, danger: key === 'reject', grantTtlSeconds: key === 'approve' ? batchTtl : undefined,
      description: key === 'approve' ? t('console.approvals.review') + ' ' + t('console.approvals.batchTtl') + ' · ' + batchTtl
        : t('console.approvals.reject'),
      endpoint: '/api/v1/workflows/requests/batch-decision',
      single: (r, reason) => api.post('/api/v1/workflows/requests/' + encodeURIComponent(r.id) + '/' + key,
        { decision_reason: reason, grant_ttl_seconds: key === 'approve' ? batchTtl : undefined })
    })) : []
  });
  const { decide, revoke } = useDecisions(refresh);
  const grantsList = (grants.data?.items ?? []).filter((g) => g.subject_id === mine && g.status === 'active');
  const assetFor = (id: string) => inventory.find((a) => String(a.id) === id);
  function actions(r: WorkflowRequest) {
    const grant = grantsList.find((g) => g.workflow_request_id === r.id);
    if (approvals && authorized(r))
      return [
        { label: t('common.actions.approve'), onClick: () => void decide(r, 'approve') },
        { label: t('common.actions.reject'), danger: true, onClick: () => void decide(r, 'reject') }
      ];
    const revokeAllowed =
      (!approvals && r.status === 'pending' && r.requester_id === mine) ||
      (r.status === 'approved' && (can('workflow:approve') || can('workflow:admin')));
    return [
      ...(revokeAllowed ? [{ label: t('common.actions.revoke'), danger: true, onClick: () => void revoke(r) }] : []),
      ...(grant && assetFor(r.asset_id)
        ? [
            {
              label: t('workspace.assets.connect'),
              onClick: () => {
                setDetail(undefined);
                setConnect(grant);
              }
            }
          ]
        : [])
    ];
  }
  const decisionButtons = (r: WorkflowRequest, card: boolean) => actions(r).map(a =>
    <Button key={a.label} type={card ? (a.danger ? 'default' : 'primary') : 'link'} size={card ? 'middle' : 'small'}
      danger={a.danger} data-testid={'workflow-row-' + (a.danger ? 'reject-' : 'approve-') + r.id} onClick={a.onClick}>
      {a.label}
    </Button>);
  const hostRisk = (r: WorkflowRequest) => {
    const risk = hostKeyMeta(r)?.state;
    return (risk === 'changed' || risk === 'unknown') && <Button type="link" size="small" onClick={() => setDetail(r)}>
      <StatusBadge domain="host_key" status={risk} tone={risk === 'changed' ? 'danger' : 'warning'}
        label={t(risk === 'changed' ? 'workspace.assets.hostChanged' : 'workspace.assets.hostUnknown')} />
    </Button>;
  };
  const requestCard = (r: WorkflowRequest) => <>
    <div className="jg-row">
      <EntityRef kind="request" id={r.id} copyable={false} onClick={() => setDetail(r)} />
      <StatusBadge domain="workflow" status={r.status} />
    </div>
    <div>{ticketTypeLabel(r, t)} · {r.requester_name || r.requester_username}</div>
    <EntityRef kind="asset" id={r.asset_id} name={r.asset_name || assetFor(r.asset_id)?.name} copyable={false} />
    <div>{r.target_account_name || r.account_id} · {r.protocol.toUpperCase()}</div>
    <div>{commandText(r) ? truncateCommand(commandText(r)) : r.reason}</div>
    {hostRisk(r)}
    {actions(r).length > 0 && <div className="jg-mobile-card-actions">
      {approvals && authorized(r) ? decisionButtons(r, true) : <RowActions actions={actions(r)} />}
    </div>}
  </>;
  return (
    <section className="jg-page jg-w2b">
      <PageHeader
        title={t(approvals ? 'console.approvals.title' : 'nav.menu.requests')}
        actions={
          approvals ? (
            <Button onClick={refresh}>{t('common.actions.refresh')}</Button>
          ) : (
            <Button type="primary" onClick={() => setCreating(true)}>
              {t('workflow.drawer.createTitle')}
            </Button>
          )
        }
        footer={
          <Tabs
            activeKey={tab}
            onChange={tab => update({ tab, status: '', page: 1 })}
            items={[
              {
                key: 'first',
                label: approvals ? (
                  <>
                    {t('workflow.tabs.pendingMine')} <Badge count={pending.length} />
                  </>
                ) : (
                  t('nav.menu.requests')
                )
              },
              { key: 'second', label: t(approvals ? 'workflow.tabs.processed' : 'workspace.requests.grants') }
            ]}
          />
        }
      />
      {requestId && !matched && single.error && <Alert type="error" closable onClose={() => setDetail()}
        message={<DataState variant="error" message={single.error} requestId={single.requestId} onRetry={single.reload} />} />}
      {!approvals && tab === 'second' ? (
        <DataTable
          {...tableState(grants)}
          pagination={pagination}
          search={{ value: q, onChange: filter('q') }}
          dataSource={grantsList.filter(g => [g.account_id, g.asset_id, g.protocol, assetFor(g.asset_id)?.name].join(' ').toLowerCase().includes(q.toLowerCase()))}
          rowKey="id"
          empty={{ title: t('workspace.requests.noGrants'), description: t('workspace.requests.grantHint') }}
          columns={[
            { title: t('workspace.requests.grant'), render: (_, g) => <EntityRef kind="grant" id={g.id} /> },
            {
              title: t('common.table.asset'),
              render: (_, g) => <EntityRef kind="asset" id={g.asset_id} name={assetFor(g.asset_id)?.name} />
            },
            { title: t('common.table.account'), dataIndex: 'account_id' },
            { title: t('console.assets.expires'), render: (_, g) => <TimeText value={g.expires_at} /> },
            {
              title: t('common.table.action'),
              fixed: 'right',
              render: (_, g) => (
                <Button disabled={!assetFor(g.asset_id)} onClick={() => setConnect(g)}>
                  {t('workspace.assets.connect')}
                </Button>
              )
            }
          ]}
        />
      ) : (
        <DataTable<WorkflowRequest>
          {...tableState(requests)}
          {...batch}
          className="jg-workflows" tableLayout="fixed" scroll={{ x: '100%' }}
          pagination={pagination}
          dataSource={visible}
          rowKey="id"
          mobileCardRender={requestCard}
          rowClassName={r => r.id === requestId ? 'jg-row-active' : ''}
          onRow={r => ({ 'aria-current': r.id === requestId ? 'true' : undefined })}
          search={{ value: q, onChange: filter('q') }}
          filters={
            <>
              <Select
                allowClear
                placeholder={t('common.table.type')}
                value={kind}
                onChange={filter('kind')}
                options={[
                  ...new Map(rows.map((r) => [r.action, { value: r.action, label: ticketTypeLabel(r, t) }])).values()
                ]}
              />
              {approvals ? (
                <label>
                  <Switch checked={warning} onChange={value => filter('warning')(value ? '1' : '')} /> {t('workflow.drawer.host')}
                </label>
              ) : (
                <Select
                  allowClear
                  placeholder={t('common.table.status')}
                  value={status}
                  onChange={filter('status')}
                  options={['pending', 'approved', 'rejected', 'revoked', 'expired'].map((value) => ({
                    value,
                    label: <StatusBadge domain="workflow" status={value} />
                  }))}
                />
              )}
            </>
          }
          empty={{ title: t('workspace.requests.empty') }}
          columns={[
            {
              title: t('workflow.columns.ticket'), width: '14%', priority: 'essential',
              render: (_, r) => <>
                <EntityRef kind="request" id={r.id} copyable={false} onClick={() => setDetail(r)} />
                <div>{ticketTypeLabel(r, t)}</div>
              </>
            },
            { title: t('workspace.requests.requester'), width: '11%',
              render: (_, r) => <EntityRef kind="user" id={r.requester_id} name={r.requester_name || r.requester_username} copyable={false} /> },
            { title: t('workflow.columns.target'), width: '19%', priority: 'essential',
              render: (_, r) => <>
                <EntityRef kind="asset" id={r.asset_id} name={r.asset_name || assetFor(r.asset_id)?.name}
                  meta={r.asset_address || assetFor(r.asset_id)?.address} copyable={false} />
                <div className="jg-ellipsis">{r.target_account_name || r.account_id} · {r.protocol.toUpperCase()}</div>
              </> },
            { title: t('workflow.columns.reasonAndRisk'),
              render: (_, r) => {
                const command = commandText(r);
                return <><div className="jg-ellipsis" title={command || r.reason}>{command ? truncateCommand(command, 60) : r.reason}</div>
                  {hostRisk(r)}</>;
              } },
            { title: t('workspace.requests.progress'), width: '13%', priority: 'optional',
              render: (_, r) => hasTicketFlow(r) ? <FlowProgress request={r} /> : r.approver_name || r.approver_username || '—' },
            {
              title: t('workflow.columns.statusAndSla'), width: '14%', priority: 'essential',
              render: (_, r) => {
                const since = r.submitted_at || r.created_at;
                const elapsed = Math.max(0, Math.floor((Date.now() - Date.parse(since)) / 60000));
                return (
                  <>
                    <StatusBadge domain="workflow" status={r.status} /><div><TimeText value={since} mode="relative" /></div>
                    {approvals && r.status === 'pending' && (
                      <div className={elapsed > 1440 ? 'jg-w2b-danger' : elapsed > 120 ? 'jg-w2b-warning' : ''}>
                        {t('workflow.sla.waiting', { duration: t('workflow.drawer.minutes', { count: elapsed }) })}
                      </div>
                    )}
                  </>
                );
              }
            },
            {
              title: t('common.table.action'),
              fixed: 'right', priority: 'essential',
              width: 148,
              render: (_, r) => approvals && authorized(r)
                ? <div className="jg-workflow-actions">{decisionButtons(r, false)}</div>
                : <RowActions actions={actions(r)} />
            }
          ]}
        />
      )}
      <Overlay value={detail}>{detail => <RequestDetailDrawer request={detail} close={() => setDetail(undefined)} actions={actions(detail)} />}</Overlay>
      <Overlay value={(creating || params.get('create') === '1') && !approvals ? true : undefined}>{() => (
        <CreateRequestDrawer
          seed={seed}
          close={closeCreate}
          done={() => {
            closeCreate();
            msg.success(t('workspace.requests.submitted'));
            refresh();
          }}
        />
      )}</Overlay>
      <Overlay value={connect && assetFor(connect.asset_id) ? connect : undefined}>{connect => (
        <ConnectDrawer asset={assetFor(connect.asset_id)!} grant={connect} onClose={() => setConnect(undefined)} />
      )}</Overlay>
    </section>
  );
}
