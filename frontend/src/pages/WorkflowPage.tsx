import { useAssetsById } from './assets/assetQueries';
import { Overlay } from '../ui/Overlay';
import { useState } from 'react';
import { Button, Alert, Badge, Select, Space, Switch, Tabs, Typography } from 'antd';
import { useLocation } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { useMedia } from '../theme/Preferences';
import { DataTable, PageHeader, RowActions, EntityRef, StatusBadge, TimeText } from '../ui';
import { useApiMessage } from './pageUtils';
import { tableState, useAccess, useResource } from './queries';
import { CreateRequestDrawer } from './workflow/CreateRequestDrawer';
import { RequestDetailDrawer } from './workflow/RequestDetailDrawer';
import { ConnectDrawer } from './assets/ConnectDrawer';
import type { JitGrant, ListResponse, TicketStep, WorkflowRequest } from './types';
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
          names: (currentStep?.approver_user_ids ?? []).join(t('common.table.separator')) || '-'
        })}
      </Typography.Text>
      <Space size={[4, 4]} wrap>
        {steps.map((step: TicketStep) => (
          <span key={step.level}>
            {t('workspace.requests.step', { level: step.level })} · <StatusBadge domain="ticket_step" status={step.status} />
          </span>
        ))}
      </Space>
    </div>
  );
}

export function WorkflowPage() {
  const { user } = useAuth(),
    { t } = useI18n(),
    { can } = useAccess(),
    msg = useApiMessage(),
    location = useLocation();
  const approvals = location.pathname === '/console/approvals',
    mobile = useMedia('(max-width: 767px)');
  const [tab, setTab] = useState('first'),
    [creating, setCreating] = useState(!!location.state?.assetId);
  const [q, setQ] = useState(''),
    [status, setStatus] = useState<string>(),
    [kind, setKind] = useState<string>(),
    [warning, setWarning] = useState(false);
  const [detail, setDetail] = useState<WorkflowRequest>(),
    [connect, setConnect] = useState<JitGrant>();
  const requests = useResource<ListResponse<WorkflowRequest>>('/api/v1/workflows/requests');
  const grants = useResource<ListResponse<JitGrant>>(!approvals && '/api/v1/workflows/grants/active');
  const assets = useAssetsById(approvals ? [] :
    [...requests.data?.items ?? [], ...grants.data?.items ?? []].map(item => item.asset_id));
  const inventory = assets.data ?? [];
  const mine = String(user?.id);
  const authorized = (r: WorkflowRequest) => {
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
      [r.id, r.asset_id, r.account_id, r.reason, r.requester_username].join(' ').toLowerCase().includes(q.toLowerCase())
  );
  const refresh = () => {
    requests.reload();
    grants.reload();
    setDetail(undefined);
  };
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
            onChange={setTab}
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
      {!approvals && tab === 'second' ? (
        <DataTable
          {...tableState(grants)}
          dataSource={grantsList}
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
              fixed: mobile ? false : 'right',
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
          dataSource={visible}
          rowKey="id"
          search={{ value: q, onChange: setQ }}
          filters={
            <>
              <Select
                allowClear
                placeholder={t('common.table.type')}
                value={kind}
                onChange={setKind}
                options={[
                  ...new Map(rows.map((r) => [r.action, { value: r.action, label: ticketTypeLabel(r, t) }])).values()
                ]}
              />
              {approvals ? (
                <label>
                  <Switch checked={warning} onChange={setWarning} /> {t('workflow.drawer.host')}
                </label>
              ) : (
                <Select
                  allowClear
                  placeholder={t('common.table.status')}
                  value={status}
                  onChange={setStatus}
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
              title: t('workspace.requests.id'),
              render: (_, r) => <EntityRef kind="request" id={r.id} onClick={() => setDetail(r)} />
            },
            { title: t('common.table.type'), render: (_, r) => ticketTypeLabel(r, t) },
            {
              title: t('common.table.asset'),
              render: (_, r) => <EntityRef kind="asset" id={r.asset_id} name={assetFor(r.asset_id)?.name} />
            },
            {
              title: t('common.table.command'),
              render: (_: unknown, record: WorkflowRequest) => {
                const command = commandText(record);
                if (!command) return '-';
                return (
                  <Button type="link" size="small" className="jg-command" title={command} onClick={() => setDetail(record)}>
                    {truncateCommand(command, 80)}
                  </Button>
                );
              }
            },
            {
              title: t('workspace.requests.requester'),
              render: (_, r) => <EntityRef kind="user" id={r.requester_id} name={r.requester_username} />
            },
            { title: t('common.table.account'), dataIndex: 'account_id' },
            { title: t('workspace.requests.reason'), dataIndex: 'reason', ellipsis: true },
            {
              title: t('workspace.requests.progress'),
              render: (_: unknown, record: WorkflowRequest) =>
                hasTicketFlow(record) ? <FlowProgress request={record} /> : '-'
            },
            {
              title: t('workspace.requests.hostKey'),
              render: (_: unknown, record: WorkflowRequest) => {
                const hostKey = hostKeyMeta(record);
                if (!hostKey?.state || hostKey.state === 'approved') {
                  return '-';
                }
                if (hostKey.state === 'changed') {
                  return (
                    <div className="jg-hostkey-changed">
                      <Alert type="error" showIcon message={t('workspace.assets.hostChanged')} />
                    </div>
                  );
                }
                return <div className="jg-hostkey-unknown">{t('workspace.assets.hostUnknown')}</div>;
              }
            },

            { title: t('common.table.protocol'), dataIndex: 'protocol' },
            {
              title: t('workflow.drawer.duration'),
              render: (_, r) => t('workflow.drawer.minutes', { count: r.requested_ttl_seconds / 60 })
            },
            { title: t('common.table.status'), render: (_, r) => <StatusBadge domain="workflow" status={r.status} /> },
            {
              title: t('workflow.drawer.submitted'),
              render: (_, r) => {
                const since = r.submitted_at || r.created_at;
                const elapsed = Math.max(0, Math.floor((Date.now() - Date.parse(since)) / 60000));
                return (
                  <>
                    <TimeText value={since} />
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
              fixed: mobile ? false : 'right',
              render: (_, r) => (
                <RowActions actions={[{ label: t('common.actions.details'), onClick: () => setDetail(r) }, ...actions(r)]} />
              )
            }
          ]}
        />
      )}
      <Overlay value={detail}>{detail => <RequestDetailDrawer request={detail} close={() => setDetail(undefined)} actions={actions(detail)} />}</Overlay>
      <Overlay value={creating && !approvals ? true : undefined}>{() => (
        <CreateRequestDrawer
          seed={location.state}
          close={() => setCreating(false)}
          done={() => {
            setCreating(false);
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
