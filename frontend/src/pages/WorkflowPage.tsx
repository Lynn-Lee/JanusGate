import { useI18n } from '../i18n';
import { useConfirm } from '../hooks/useConfirm';
import { DataTable, EntityRef, PageHeader, RowActions, StatusBadge } from '../ui';
import { Alert, Button, Card, Form, Input, InputNumber, Modal, Space, Typography } from 'antd';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { createSessionWithConnectionToken } from '../api/sessionTokens';
import { useAuth } from '../auth/AuthContext';
import { getErrorMessage, useApiData, useApiMessage, useSessionCache } from './pageUtils';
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

function ticketTypeLabel(request: WorkflowRequest): string {
  if (isCommandReview(request)) return '命令复核';
  if (isLoginRequest(request)) return '登录申请';
  if (isAssetLoginReview(request)) return '资产登录复核';
  if (hasTicketFlow(request)) return '资产授权';
  return request.action === 'session.connect' ? '临时访问' : request.action || '访问申请';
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
        当前：第 {current} 级 / 共 {total} 级
      </Typography.Text>
      <Typography.Text type="secondary">
        本级审批人：{(currentStep?.approver_user_ids ?? []).join('、') || '-'}
      </Typography.Text>
      <Space size={[4, 4]} wrap>
        {steps.map((step: TicketStep) => (
          <span key={step.level}>第{step.level}级 · <StatusBadge domain="ticket_step" status={step.status} /></span>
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
      msg.error(getErrorMessage(err));
    }
  };

  const decide = (request: WorkflowRequest, action: 'approve' | 'reject') => {
    const hostKey = hostKeyMeta(request);
    const reject = action === 'reject';
    const changed = !reject && hostKey?.state === 'changed';
    const first = !reject && hostKey?.state === 'unknown';
    const label = t(reject ? 'common.actions.reject' : 'common.actions.approve');
    const rejection = isCommandReview(request) ? '确定拒绝？该命令将不会执行。'
      : isLoginRequest(request) ? '确定拒绝？申请人仍无法登录。'
      : isAssetLoginReview(request) ? '确定拒绝？申请人仍无法连接该资产。' : t('console.approvals.reject');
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
            msg.success('本级已通过');
          } else if (isCommandReview(request)) {
            msg.success('已通过，请重新执行该命令');
          } else if (isLoginRequest(request)) {
            msg.success('已通过，请在 8 小时内重新登录');
          } else if (isAssetLoginReview(request)) {
            msg.success('已通过，请在 8 小时内重新连接');
          } else if (hasTicketFlow(request)) {
            msg.success('本级已通过');
          } else {
            msg.success('申请已批准');
          }
        } else if (isCommandReview(request)) {
          msg.success('命令未通过复核');
        } else if (isLoginRequest(request)) {
          msg.success('登录申请未通过');
        } else if (isAssetLoginReview(request)) {
          msg.success('资产登录未通过');
        } else {
          msg.success('申请已拒绝');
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
      msg.success('会话已创建');
      navigate('/workspace/sessions');
    } catch (err) {
      msg.error(getErrorMessage(err));
    }
  };

  return (
    <section className="jg-page">
      <PageHeader title={t(approvals ? 'console.approvals.title' : 'nav.menu.requests')} />
      {!approvals && <div className="jg-card-grid">
        <Card title={t('workspace.assets.request')}>
          <Form layout="vertical" initialValues={{ asset_id: state?.assetId ?? '', account_id: state?.accountId ?? '', protocol: state?.protocol ?? 'ssh', requested_ttl_seconds: 1800 }} onFinish={(values) => void createRequest(values as WorkflowFormValues)}>
            <Form.Item label="资产 ID" name="asset_id" rules={[{ required: true, message: '请输入资产 ID' }]}><Input /></Form.Item>
            <Form.Item label="账号" name="account_id" rules={[{ required: true, message: '请输入目标账号' }]}><Input /></Form.Item>
            <Form.Item label="协议" name="protocol" rules={[{ required: true, message: '请输入协议' }]}><Input /></Form.Item>
            <Form.Item label="访问理由" name="reason" rules={[{ required: true, message: '请输入访问理由' }]}><Input.TextArea rows={3} /></Form.Item>
            <Form.Item label="申请时长（秒）" name="requested_ttl_seconds" rules={[{ required: true, message: '请输入申请时长' }]}><InputNumber min={60} max={86400} style={{ width: '100%' }} /></Form.Item>
            <Button type="primary" htmlType="submit">提交申请</Button>
          </Form>
        </Card>
        <Card title={t('workspace.requests.grants')}>
          <DataTable loading={grants.loading} error={grants.error} errorRequestId={grants.requestId} onRefresh={grants.reload}
              size="small"
              rowKey="id"
              dataSource={grants.data?.items.filter(grant => grant.subject_id === String(user?.id)) ?? []}
              empty={{ title: '暂无生效中的授权', description: '审批通过后会显示在这里。' }}
              columns={[
                { title: t('workspace.requests.grant'), dataIndex: 'id', render: id => <EntityRef kind="grant" id={id} /> },
                { title: t('common.table.asset'), dataIndex: 'asset_id' },
                { title: t('common.table.status'), dataIndex: 'status', render: (status: string) => <StatusBadge domain="grant" status={status} /> },
                { title: t('common.table.action'), fixed: 'right', render: (_: unknown, grant: JitGrant) => <Button type="link" size="small" onClick={() => void createSession(grant)}>创建会话</Button> }
              ]}
            />
        </Card>
      </div>}
      <Card title={t(approvals ? 'nav.menu.approvals' : 'nav.menu.requests')}>
        <DataTable loading={requests.loading} error={requests.error} errorRequestId={requests.requestId} onRefresh={requests.reload}
            rowKey="id"
            dataSource={(requests.data?.items ?? []).filter(item => approvals ||
              item.requester_id === String(user?.id))}
            empty={{ title: '暂无访问申请' }}
            columns={[
              { title: '申请 ID', dataIndex: 'id', render: id => <EntityRef kind="request" id={id} /> },
              { title: '类型', render: (_: unknown, record: WorkflowRequest) => ticketTypeLabel(record) },
              { title: t('common.table.asset'), dataIndex: 'asset_id' },
              {
                title: '命令',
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
              { title: '申请人', dataIndex: 'requester_username', render: (value: string, record: WorkflowRequest) => value || record.requester_id },
              { title: t('common.table.account'), dataIndex: 'account_id' },
              { title: '理由', dataIndex: 'reason', ellipsis: true },
              {
                title: '审批进度',
                render: (_: unknown, record: WorkflowRequest) =>
                  hasTicketFlow(record) ? <FlowProgress request={record} /> : '-'
              },
              {
                title: '主机密钥',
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
        title="工单详情"
        open={Boolean(detail)}
        onCancel={() => setDetail(null)}
        footer={<Button onClick={() => setDetail(null)}>关闭</Button>}
        destroyOnHidden
        width={720}
      >
        {detail ? (
          <Space direction="vertical" style={{ width: '100%' }} size="middle">
            <div>
              <Typography.Text type="secondary">资产</Typography.Text>
              <div>{detail.asset_id}</div>
            </div>
            <div>
              <Typography.Text type="secondary">申请人</Typography.Text>
              <div>{detail.requester_username || detail.requester_id}</div>
            </div>
            {commandText(detail) ? (
              <div>
                <Typography.Text type="secondary">命令</Typography.Text>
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
