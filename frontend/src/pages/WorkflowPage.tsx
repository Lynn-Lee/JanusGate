import { useI18n, type Translate } from '../i18n';
import { useConfirm } from '../hooks/useConfirm';
import { DataTable, EntityRef, PageHeader, RowActions, StatusBadge } from '../ui';
import { Alert, Button, Card, Form, Input, InputNumber, Modal, Space, Typography } from 'antd';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { createSessionWithConnectionToken } from '../api/sessionTokens';
import { useAuth } from '../auth/AuthContext';
import { useApiData, useApiMessage, useSessionCache } from './pageUtils';
import type { JitGrant, ListResponse, TicketStep, WorkflowRequest } from './types';

type WorkflowFormValues = {
  asset_id: string;
  account_id: string;
  protocol: string;
  reason: string;
  requested_ttl_seconds: number;
};

type LocationState = { assetId?: string; accountId?: string; protocol?: string; pod?: string; container?: string; k8sStreamMode?: 'pty' | 'attach' | 'exec' } | null;

type HostKeyMeta = {
  state?: string;
  title?: string;
  fingerprint?: string;
  public_key?: string;
  previous_fingerprint?: string;
};

function hostKeyMeta(request: WorkflowRequest): HostKeyMeta | null {
  const raw = request.metadata?.host_key;
  if (!raw || typeof raw !== 'object') {
    return null;
  }
  return raw as HostKeyMeta;
}

function hasTicketFlow(request: WorkflowRequest): boolean {
  return Boolean(request.ticket_flow_id) && (request.total_levels ?? 0) > 0;
}

function isCommandReview(request: WorkflowRequest): boolean {
  return request.action === 'command.review' || request.metadata?.ticket_type === 'command_review';
}

function isLoginRequest(request: WorkflowRequest): boolean {
  return request.action === 'login.review' || request.metadata?.ticket_type === 'login_request';
}

function isAssetLoginReview(request: WorkflowRequest): boolean {
  return request.action === 'asset_login.review' || request.metadata?.ticket_type === 'asset_login_review';
}

function ticketTypeLabel(request: WorkflowRequest, t: Translate): string {
  if (isCommandReview(request)) return t('workspace.requests.commandReview');
  if (isLoginRequest(request)) return t('workspace.requests.login');
  if (isAssetLoginReview(request)) return t('workspace.requests.assetLogin');
  if (hasTicketFlow(request)) return t('workspace.requests.assetGrant');
  return request.action === 'session.connect' ? t('workspace.requests.temporary') : request.action || t('workspace.requests.access');
}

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
    <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
      <Typography.Text>
        {t('workspace.requests.level', { current, total })}
      </Typography.Text>
      <Typography.Text type="secondary">
        {t('workspace.requests.approvers', { names: (currentStep?.approver_user_ids ?? []).join(t('common.table.separator')) || '-' })}
      </Typography.Text>
      <Space size={[4, 4]} wrap>
        {steps.map((step: TicketStep) => (
          <span key={step.level}>{t('workspace.requests.step', { level: step.level })} · <StatusBadge domain="ticket_step" status={step.status} /></span>
        ))}
      </Space>
    </div>
  );
}

export function WorkflowPage() {
  const { t } = useI18n();
  const { confirm } = useConfirm();
  const { api, user } = useAuth();
  const location = useLocation();
  const approvals = location.pathname === '/console/approvals';
  const navigate = useNavigate();
  const state = location.state as LocationState;
  const requests = useApiData(() => api.get<ListResponse<WorkflowRequest>>('/api/v1/workflows/requests'), []);
  const grants = useApiData(() => approvals ? Promise.resolve({ items: [], total: 0 })
    : api.get<ListResponse<JitGrant>>('/api/v1/workflows/grants/active'), [approvals]);
  const msg = useApiMessage();
  const cache = useSessionCache();
  const [detail, setDetail] = useState<WorkflowRequest | null>(null);

  const refresh = () => {
    requests.reload();
    grants.reload();
  };

  const createRequest = async (values: WorkflowFormValues) => {
    try {
      const created = await api.post<WorkflowRequest>('/api/v1/workflows/requests', {
        ...values,
        action: 'session.connect',
        metadata: { source: 'frontend-console' }
      });
      await api.post<WorkflowRequest>(`/api/v1/workflows/requests/${created.id}/submit`);
      msg.success(t('workspace.requests.submitted'));
      refresh();
    } catch (err) {
      msg.error(err);
    }
  };

  const decide = (request: WorkflowRequest, action: 'approve' | 'reject') => {
    const hostKey = hostKeyMeta(request);
    const reject = action === 'reject';
    const changed = !reject && hostKey?.state === 'changed';
    const first = !reject && hostKey?.state === 'unknown';
    const label = t(reject ? 'common.actions.reject' : 'common.actions.approve');
    const rejection = isCommandReview(request) ? t('workspace.requests.rejectCommand')
      : isLoginRequest(request) ? t('workspace.requests.rejectLogin')
      : isAssetLoginReview(request) ? t('workspace.requests.rejectAsset') : t('console.approvals.reject');
    return confirm({
      title: changed ? t('workspace.assets.hostChanged') : first ? t('workspace.assets.hostUnknown') : label,
      severity: reject || changed ? 'danger' : 'standard',
      description: reject ? rejection : t('console.approvals.review'),
      impacts: [request.id, [request.requester_username || request.requester_id, request.asset_id, request.account_id].join(' · '),
        ...((changed || first) && hostKey?.fingerprint ? [hostKey.fingerprint] : [])],
      reasonMode: 'required', reasonLabel: t('common.confirm.decision'),
      okText: changed ? t('console.approvals.changed') : label,
      onConfirm: async ({ reason }) => {
        const updated = await api.post<WorkflowRequest>(
          `/api/v1/workflows/requests/${request.id}/${action}`,
          action === 'approve'
            ? {
                decision_reason: reason,
                grant_ttl_seconds: isCommandReview(request)
                  ? 600
                  : isLoginRequest(request) || isAssetLoginReview(request)
                    ? 28800
                    : 1800
              }
            : { decision_reason: reason }
        );
        if (action === 'approve') {
          if (updated.status === 'pending' && hasTicketFlow(request)) {
            msg.success(t('workspace.requests.stepApproved'));
          } else if (isCommandReview(request)) {
            msg.success(t('workspace.requests.runAgain'));
          } else if (isLoginRequest(request)) {
            msg.success(t('workspace.requests.signInAgain'));
          } else if (isAssetLoginReview(request)) {
            msg.success(t('workspace.requests.connectAgain'));
          } else if (hasTicketFlow(request)) {
            msg.success(t('workspace.requests.stepApproved'));
          } else {
            msg.success(t('workspace.requests.approved'));
          }
        } else if (isCommandReview(request)) {
          msg.success(t('workspace.requests.commandDenied'));
        } else if (isLoginRequest(request)) {
          msg.success(t('workspace.requests.loginDenied'));
        } else if (isAssetLoginReview(request)) {
          msg.success(t('workspace.requests.assetDenied'));
        } else {
          msg.success(t('workspace.requests.denied'));
        }
        refresh();
      }
    });
  };

  const revoke = (request: WorkflowRequest) => confirm({
    title: t('console.approvals.revoke'), severity: 'danger', reasonMode: 'required',
    description: t('console.approvals.impact'), impacts: [request.id, request.asset_id],
    okText: t('common.actions.revoke'),
    onConfirm: async ({ reason }) => {
      await api.post<WorkflowRequest>(`/api/v1/workflows/requests/${request.id}/revoke`, { reason });
      msg.success(t('console.approvals.revoked'));
      refresh();
    }
  });

  const createSession = async (grant: JitGrant) => {
    try {
      const isK8s = grant.protocol.toLowerCase() === 'k8s' || grant.protocol.toLowerCase() === 'kubernetes';
      const extras =
        isK8s && (!state?.assetId || state.assetId === grant.asset_id)
          ? { pod: state?.pod, container: state?.container, k8s_stream_mode: state?.k8sStreamMode || 'pty' }
          : {};
      const session = await createSessionWithConnectionToken(api, grant, extras);
      const next = [session, ...cache.read().filter((item) => item.id !== session.id)];
      cache.write(next);
      msg.success(t('workspace.requests.created'));
      navigate('/workspace/sessions');
    } catch (err) {
      msg.error(err);
    }
  };

  return (
    <section className="jg-page">
      <PageHeader title={t(approvals ? 'console.approvals.title' : 'nav.menu.requests')} />
      {!approvals && <div className="jg-card-grid">
        <Card className="jg-span-grid jg-form-page" title={t('workspace.assets.request')}>
          <Form layout="vertical" initialValues={{ asset_id: state?.assetId ?? '', account_id: state?.accountId ?? '', protocol: state?.protocol ?? 'ssh', requested_ttl_seconds: 1800 }} onFinish={(values) => void createRequest(values as WorkflowFormValues)}>
            <Form.Item label={t('common.table.assetId')} name="asset_id" rules={[{ required: true, message: t('common.form.assetId') }]}><Input /></Form.Item>
            <Form.Item label={t('common.table.account')} name="account_id" rules={[{ required: true, message: t('workspace.requests.accountRequired') }]}><Input /></Form.Item>
            <Form.Item label={t('common.table.protocol')} name="protocol" rules={[{ required: true, message: t('common.form.protocol') }]}><Input /></Form.Item>
            <Form.Item label={t('workspace.requests.accessReason')} name="reason" rules={[{ required: true, message: t('workspace.requests.reasonRequired') }]}><Input.TextArea rows={3} /></Form.Item>
            <Form.Item label={t('workspace.requests.duration')} name="requested_ttl_seconds" rules={[{ required: true, message: t('workspace.requests.durationRequired') }]}><InputNumber min={60} max={86400} style={{ width: '100%' }} /></Form.Item>
            <Button type="primary" htmlType="submit">{t('workspace.requests.submit')}</Button>
          </Form>
        </Card>
        <Card title={t('workspace.requests.grants')}>
          <DataTable loading={grants.loading} error={grants.error} errorRequestId={grants.requestId} onRefresh={grants.reload}
              size="small"
              rowKey="id"
              dataSource={grants.data?.items.filter(grant => grant.subject_id === String(user?.id)) ?? []}
              empty={{ title: t('workspace.requests.noGrants'), description: t('workspace.requests.grantHint') }}
              columns={[
                { title: t('workspace.requests.grant'), dataIndex: 'id', render: id => <EntityRef kind="grant" id={id} /> },
                { title: t('common.table.asset'), dataIndex: 'asset_id' },
                { title: t('common.table.status'), dataIndex: 'status', render: (status: string) => <StatusBadge domain="grant" status={status} /> },
                { title: t('common.table.action'), fixed: 'right', render: (_: unknown, grant: JitGrant) => <Button type="link" size="small" onClick={() => void createSession(grant)}>{t('workspace.requests.start')}</Button> }
              ]}
            />
        </Card>
      </div>}
      <Card title={t(approvals ? 'nav.menu.approvals' : 'nav.menu.requests')}>
        <DataTable loading={requests.loading} error={requests.error} errorRequestId={requests.requestId} onRefresh={requests.reload}
            rowKey="id"
            dataSource={(requests.data?.items ?? []).filter(item => approvals ||
              item.requester_id === String(user?.id))}
            empty={{ title: t('workspace.requests.empty') }}
            columns={[
              { title: t('workspace.requests.id'), dataIndex: 'id', render: id => <EntityRef kind="request" id={id} /> },
              { title: t('common.table.type'), render: (_: unknown, record: WorkflowRequest) => ticketTypeLabel(record, t) },
              { title: t('common.table.asset'), dataIndex: 'asset_id' },
              {
                title: t('common.table.command'),
                render: (_: unknown, record: WorkflowRequest) => {
                  const command = commandText(record);
                  if (!command) return '-';
                  return (
                    <Button type="link" size="small" className="jg-command" title={command}
                      onClick={() => setDetail(record)}
                    >
                      {truncateCommand(command, 80)}
                    </Button>
                  );
                }
              },
              { title: t('workspace.requests.requester'), dataIndex: 'requester_username', render: (value: string, record: WorkflowRequest) => value || record.requester_id },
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
              { title: t('common.table.status'), dataIndex: 'status', render: (status: string) => <StatusBadge domain="workflow" status={status} /> },
              { title: t('workspace.requests.grant'), dataIndex: 'grant_id', render: id => <EntityRef kind="grant" id={id} /> },
              {
                title: t('common.table.action'), fixed: 'right',
                render: (_: unknown, record: WorkflowRequest) => (
                  <RowActions actions={[
                    ...(approvals ? [
                      { label: t('common.actions.approve'), disabled: record.status !== 'pending', onClick: () => void decide(record, 'approve') },
                      { label: t('common.actions.reject'), danger: true, disabled: record.status !== 'pending', onClick: () => void decide(record, 'reject') }
                    ] : []),
                    { label: t('common.actions.revoke'), danger: true, disabled: !['approved', 'pending'].includes(record.status), onClick: () => void revoke(record) }
                  ]} />
                )
              }
            ]}
          />
      </Card>
      <Modal
        title={t('workspace.requests.details')}
        open={Boolean(detail)}
        onCancel={() => setDetail(null)}
        footer={<Button onClick={() => setDetail(null)}>{t('common.actions.dismiss')}</Button>}
        destroyOnHidden
        width={720}
      >
        {detail ? (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            <div>
              <Typography.Text type="secondary">{t('common.table.asset')}</Typography.Text>
              <div>{detail.asset_id}</div>
            </div>
            <div>
              <Typography.Text type="secondary">{t('workspace.requests.requester')}</Typography.Text>
              <div>{detail.requester_username || detail.requester_id}</div>
            </div>
            {commandText(detail) ? (
              <div>
                <Typography.Text type="secondary">{t('common.table.command')}</Typography.Text>
                <Typography.Paragraph
                  copyable
                  style={{
                    marginBottom: 0,
                    fontFamily: 'var(--jg-font-mono)',
                    whiteSpace: 'pre-wrap',
                    wordBreak: 'break-all'
                  }}
                >
                  {commandText(detail)}
                </Typography.Paragraph>
              </div>
            ) : null}
            {hasTicketFlow(detail) ? <FlowProgress request={detail} /> : null}
          </Space>
        ) : null}
      </Modal>
    </section>
  );
}
