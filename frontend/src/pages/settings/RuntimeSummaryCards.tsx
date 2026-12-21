import { DataState } from '../../ui';
import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { Card, Descriptions } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { useApiData } from '../pageUtils';

type Health = { status: string; version?: string };

export function RuntimeStatusCard() {
  const { t } = useI18n();
  const { api } = useAuth();
  const health = useApiData(() => api.get<Health>('/health'), []);

  return (
    <Card title={t('console.settings.aboutTitle')}>
      {health.loading ? <DataState variant="loading" /> : null}
      {health.error ? <DataState variant="error" message={health.error} requestId={health.requestId} onRetry={health.reload} /> : null}
      {health.data ? (
        <Descriptions column={1} size="small">
          <Descriptions.Item label={t('console.settings.version')}>{health.data.version ?? '—'}</Descriptions.Item>
          <Descriptions.Item label={t('console.settings.health')}><StatusBadge status={health.data.status} /></Descriptions.Item>
        </Descriptions>
      ) : null}
    </Card>
  );
}
