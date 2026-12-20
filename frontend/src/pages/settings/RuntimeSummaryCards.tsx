import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { Card, Descriptions, Space, Tag } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData } from '../pageUtils';

type Health = { status: string; version?: string };

export function RuntimeStatusCard() {
  const { t } = useI18n();
  const { api } = useAuth();
  const health = useApiData(() => api.get<Health>('/health'), []);
  const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || t('console.settings.sameOrigin');

  return (
    <Card title={t('console.settings.runtime')}>
      {health.loading ? <LoadingState /> : null}
      {health.error ? <ErrorState message={health.error} requestId={health.requestId} onRetry={health.reload} /> : null}
      {health.data ? (
        <Descriptions column={1} size="small">
          <Descriptions.Item label={t('console.settings.version')}>{health.data.version ?? '0.1.0'}</Descriptions.Item>
          <Descriptions.Item label={t('console.settings.health')}><StatusBadge status={health.data.status} /></Descriptions.Item>
          <Descriptions.Item label="API base URL">{apiBaseUrl}</Descriptions.Item>
        </Descriptions>
      ) : null}
    </Card>
  );
}

export function SecuritySummaryCard() {
  const { t } = useI18n();
  const { user } = useAuth();
  return (
    <Card title={t('console.settings.security')}>
      <Space direction="vertical">
        <Tag color={user?.totp_enabled ? 'green' : 'gold'}>{user?.totp_enabled ? t('console.settings.mfaOn') : t('console.settings.mfaOff')}</Tag>
        <Tag color="blue">{t('console.settings.bearer')}</Tag>
        <Tag color="blue">{t('console.settings.tracking')}</Tag>
        <Tag color="purple">{t('console.settings.secret')}</Tag>
      </Space>
    </Card>
  );
}

export function DeploymentSummaryCard() {
  const { t } = useI18n();
  return (
    <Card title={t('console.settings.deployInfo')}>
      <Descriptions column={1} size="small">
        <Descriptions.Item label={t('console.settings.environment')}>{t('console.settings.baseline')}</Descriptions.Item>
        <Descriptions.Item label={t('console.settings.database')}>PostgreSQL / SQLAlchemy async</Descriptions.Item>
        <Descriptions.Item label={t('console.settings.cache')}>{t('console.settings.redis')}</Descriptions.Item>
        <Descriptions.Item label={t('console.settings.limits')}>{t('console.settings.limitsHint')}</Descriptions.Item>
      </Descriptions>
    </Card>
  );
}
