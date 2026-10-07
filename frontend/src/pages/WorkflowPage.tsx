import { Alert, Button, Card, Form, Input, InputNumber, Modal, Space, Table, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { createSessionWithConnectionToken } from '../api/sessionTokens';
import { useAuth } from '../auth/AuthContext';
import { ErrorState, LoadingState } from '../components/StatusView';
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

const HOST_KEY_UNKNOWN_TITLE = '确认这台主机';
const HOST_KEY_CHANGED_TITLE = '这台主机的密钥变了';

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
  return request.action || 'JIT';
}

function commandText(request: WorkflowRequest): string {
  const raw = request.metadata?.command;
  return typeof raw === 'string' ? raw : '';
}

function truncateCommand(command: string, max = 80): string {
  if (command.length <= max) return command;
  return `${command.slice(0, max)}…`;
}


function stepStatusLabel(status: string): { text: string; color: string } {
  if (status === 'approved') return { text: '通过', color: 'green' };
  if (status === 'pending') return { text: '进行中', color: 'blue' };
  if (status === 'rejected') return { text: '拒绝', color: 'red' };
  return { text: '未开始', color: 'default' };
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
        {steps.map((step: TicketStep) => {
          const meta = stepStatusLabel(step.status);
          return (
            <Tag key={step.level} color={meta.color} style={step.status === 'not_started' ? { color: '#999', borderColor: '#d9d9d9' } : undefined}>
              第{step.level}级·{meta.text}
            </Tag>
          );
        })}
      </Space>
    </div>
  );
}

export function WorkflowPage() {
  const { api } = useAuth();
  const location = useLocation();
  const navigate = useNavigate();
  const state = location.state as LocationState;
  const requests = useApiData(() => api.get<ListResponse<WorkflowRequest>>('/api/v1/workflows/requests'), []);
  const grants = useApiData(() => api.get<ListResponse<JitGrant>>('/api/v1/workflows/grants/active'), []);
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
      msg.success('JIT 申请已提交');
      refresh();
    } catch (err) {
      msg.error(getErrorMessage(err));
    }
  };

  const decide = async (request: WorkflowRequest, action: 'approve' | 'reject') => {
    const hostKey = hostKeyMeta(request);
    if (
      action === 'reject' &&
      (hasTicketFlow(request) || isCommandReview(request) || isLoginRequest(request) || isAssetLoginReview(request))
    ) {
      const confirmed = await new Promise<boolean>((resolve) => {
        Modal.confirm({
          title: isCommandReview(request)
            ? '确定拒绝？该命令将不会执行。'
            : isLoginRequest(request)
              ? '确定拒绝？申请人仍无法登录。'
              : isAssetLoginReview(request)
                ? '确定拒绝？申请人仍无法连接该资产。'
                : '确定拒绝？整单将关闭且不签发授权。',
          okText: '拒绝',
          okType: 'danger',
          cancelText: '取消',
          onOk: () => resolve(true),
          onCancel: () => resolve(false)
        });
      });
      if (!confirmed) {
        return;
      }
    }
    if (action === 'approve' && hostKey?.state === 'changed') {
      const confirmed = await new Promise<boolean>((resolve) => {
        Modal.warning({
          title: HOST_KEY_CHANGED_TITLE,
          className: 'jg-hostkey-changed',
          okText: '仍然批准',
          cancelText: '取消',
          okCancel: true,
          okButtonProps: { danger: true },
          content: (
            <Alert
              type="warning"
              showIcon
              message={HOST_KEY_CHANGED_TITLE}
              description={hostKey.fingerprint ? `新指纹 ${hostKey.fingerprint}` : undefined}
            />
          ),
          onOk: () => resolve(true),
          onCancel: () => resolve(false)
        });
      });
      if (!confirmed) {
        return;
      }
    } else if (action === 'approve' && hostKey?.state === 'unknown') {
      const confirmed = await new Promise<boolean>((resolve) => {
        Modal.confirm({
          title: HOST_KEY_UNKNOWN_TITLE,
          className: 'jg-hostkey-unknown',
          okText: '确认',
          cancelText: '取消',
          content: hostKey.fingerprint ? `指纹 ${hostKey.fingerprint}` : '请确认这是预期的主机。',
          onOk: () => resolve(true),
          onCancel: () => resolve(false)
        });
      });
      if (!confirmed) {
        return;
      }
    }
    try {
      const updated = await api.post<WorkflowRequest>(
        `/api/v1/workflows/requests/${request.id}/${action}`,
        action === 'approve'
          ? {
              decision_reason: 'MVP 控制台审批通过',
              grant_ttl_seconds: isCommandReview(request)
                ? 600
                : isLoginRequest(request) || isAssetLoginReview(request)
                  ? 28800
                  : 1800
            }
          : { decision_reason: 'MVP 控制台拒绝' }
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
    } catch (err) {
      msg.error(getErrorMessage(err));
    }
  };

  const revoke = async (request: WorkflowRequest) => {
    try {
      await api.post<WorkflowRequest>(`/api/v1/workflows/requests/${request.id}/revoke`, { reason: 'console_revoked' });
      msg.success('Grant 已撤销，绑定 active session 将被关闭');
      refresh();
    } catch (err) {
      msg.error(getErrorMessage(err));
    }
  };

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
      navigate('/sessions');
    } catch (err) {
      msg.error(getErrorMessage(err));
    }
  };

  return (
    <section className="jg-page">
      <div className="jg-page-header">
        <div>
          <Typography.Title level={2}>Workflow/JIT 申请审批</Typography.Title>
          <Typography.Text type="secondary">覆盖申请、审批、active grant、创建会话和撤销闭环。</Typography.Text>
        </div>
      </div>
      <div className="jg-card-grid">
        <Card title="发起 JIT 申请">
          <Form layout="vertical" initialValues={{ asset_id: state?.assetId ?? '', account_id: state?.accountId ?? '', protocol: state?.protocol ?? 'ssh', requested_ttl_seconds: 1800 }} onFinish={(values) => void createRequest(values as WorkflowFormValues)}>
            <Form.Item label="资产 ID" name="asset_id" rules={[{ required: true, message: '请输入资产 ID' }]}><Input /></Form.Item>
            <Form.Item label="账号" name="account_id" rules={[{ required: true, message: '请输入目标账号' }]}><Input /></Form.Item>
            <Form.Item label="协议" name="protocol" rules={[{ required: true, message: '请输入协议' }]}><Input /></Form.Item>
            <Form.Item label="访问理由" name="reason" rules={[{ required: true, message: '请输入访问理由' }]}><Input.TextArea rows={3} /></Form.Item>
            <Form.Item label="申请时长（秒）" name="requested_ttl_seconds" rules={[{ required: true, message: '请输入申请时长' }]}><InputNumber min={60} max={86400} style={{ width: '100%' }} /></Form.Item>
            <Button type="primary" htmlType="submit">提交申请</Button>
          </Form>
        </Card>
        <Card title="Active grants">
          {grants.loading ? <LoadingState /> : null}
          {grants.error ? <ErrorState message={grants.error} onRetry={grants.reload} /> : null}
          {!grants.loading && !grants.error ? (
            <Table
              size="small"
              rowKey="id"
              dataSource={grants.data?.items ?? []}
              pagination={false}
              locale={{ emptyText: '暂无可用 active grant。审批通过后会显示在这里。' }}
              columns={[
                { title: 'Grant', dataIndex: 'id', ellipsis: true },
                { title: '资产', dataIndex: 'asset_id' },
                { title: '状态', dataIndex: 'status', render: (status: string) => <Tag color="green">{status}</Tag> },
                { title: '操作', render: (_: unknown, grant: JitGrant) => <Button type="primary" onClick={() => void createSession(grant)}>创建会话</Button> }
              ]}
            />
          ) : null}
        </Card>
      </div>
      <Card title="我的申请 / 待审批">
        {requests.loading ? <LoadingState /> : null}
        {requests.error ? <ErrorState message={requests.error} onRetry={requests.reload} /> : null}
        {!requests.loading && !requests.error ? (
          <Table
            rowKey="id"
            dataSource={requests.data?.items ?? []}
            pagination={{ pageSize: 8 }}
            locale={{ emptyText: '暂无 JIT 申请。请先提交申请。' }}
            columns={[
              { title: '申请 ID', dataIndex: 'id', ellipsis: true },
              { title: '类型', render: (_: unknown, record: WorkflowRequest) => ticketTypeLabel(record) },
              { title: '资产', dataIndex: 'asset_id' },
              {
                title: '命令',
                render: (_: unknown, record: WorkflowRequest) => {
                  const command = commandText(record);
                  if (!command) return '-';
                  return (
                    <Typography.Text
                      ellipsis={{ tooltip: command }}
                      style={{ maxWidth: 280, fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace' }}
                      onClick={() => setDetail(record)}
                    >
                      {truncateCommand(command, 80)}
                    </Typography.Text>
                  );
                }
              },
              { title: '申请人', dataIndex: 'requester_username', render: (value: string, record: WorkflowRequest) => value || record.requester_id },
              { title: '账号', dataIndex: 'account_id' },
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
                        <Alert type="error" showIcon message={HOST_KEY_CHANGED_TITLE} />
                      </div>
                    );
                  }
                  return <div className="jg-hostkey-unknown">{HOST_KEY_UNKNOWN_TITLE}</div>;
                }
              },
              { title: '状态', dataIndex: 'status', render: (status: string) => <Tag color={status === 'approved' ? 'green' : status === 'rejected' ? 'red' : 'blue'}>{status}</Tag> },
              { title: 'Grant', dataIndex: 'grant_id', ellipsis: true, render: (value: string) => value || '-' },
              {
                title: '操作',
                render: (_: unknown, record: WorkflowRequest) => {
                  const withFlow = hasTicketFlow(record);
                  const approveLabel = withFlow ? '通过' : '批准';
                  const rejectLabel = withFlow ? '拒绝' : '拒绝';
                  return (
                    <Space>
                      <Button disabled={record.status !== 'pending'} onClick={() => void decide(record, 'approve')}>
                        {approveLabel}
                      </Button>
                      <Button disabled={record.status !== 'pending'} onClick={() => void decide(record, 'reject')}>
                        {rejectLabel}
                      </Button>
                      <Button disabled={!['approved', 'pending'].includes(record.status)} danger onClick={() => void revoke(record)}>
                        撤销
                      </Button>
                    </Space>
                  );
                }
              }
            ]}
          />
        ) : null}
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
                    fontFamily: 'ui-monospace, SFMono-Regular, Menlo, monospace',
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
