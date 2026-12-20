import { StatusBadge } from '../../ui';
import { Card, Descriptions, Space, Tag } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData } from '../pageUtils';

type Health = { status: string; version?: string };

export function RuntimeStatusCard() {
  const { api } = useAuth();
  const health = useApiData(() => api.get<Health>('/health'), []);
  const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || '同源 / Vite 代理';

  return (
    <Card title="运行时状态">
      {health.loading ? <LoadingState /> : null}
      {health.error ? <ErrorState message={health.error} requestId={health.requestId} onRetry={health.reload} /> : null}
      {health.data ? (
        <Descriptions column={1} size="small">
          <Descriptions.Item label="当前版本">{health.data.version ?? '0.1.0'}</Descriptions.Item>
          <Descriptions.Item label="健康状态"><StatusBadge status={health.data.status} /></Descriptions.Item>
          <Descriptions.Item label="API base URL">{apiBaseUrl}</Descriptions.Item>
        </Descriptions>
      ) : null}
    </Card>
  );
}

export function SecuritySummaryCard() {
  const { user } = useAuth();
  return (
    <Card title="安全配置摘要">
      <Space direction="vertical">
        <Tag color={user?.totp_enabled ? 'green' : 'gold'}>{user?.totp_enabled ? 'MFA 已启用' : 'MFA 未启用'}</Tag>
        <Tag color="blue">JWT Bearer 访问令牌</Tag>
        <Tag color="blue">统一 ErrorResponse / request_id 追踪</Tag>
        <Tag color="purple">Secret 通过环境变量 / SecretProvider 注入</Tag>
      </Space>
    </Card>
  );
}

export function DeploymentSummaryCard() {
  return (
    <Card title="部署信息摘要">
      <Descriptions column={1} size="small">
        <Descriptions.Item label="环境">Docker Compose / Helm 均有基线</Descriptions.Item>
        <Descriptions.Item label="数据库">PostgreSQL / SQLAlchemy async</Descriptions.Item>
        <Descriptions.Item label="缓存">Redis 用于 MFA / Token 状态</Descriptions.Item>
        <Descriptions.Item label="边界">不展示或编辑真实密钥、Token、连接串</Descriptions.Item>
      </Descriptions>
    </Card>
  );
}
