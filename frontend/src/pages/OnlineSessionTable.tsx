import { useI18n } from '../i18n';
import { DataTable, EntityRef, StatusBadge, TimeText } from '../ui';
import type { useApiData } from './pageUtils';
import type { OnlineSessionListResponse } from './types';

export function OnlineSessionTable({ source }: { source: ReturnType<typeof useApiData<OnlineSessionListResponse>> }) {
  const { t } = useI18n();
  return (
    <DataTable rowKey="id" dataSource={source.data?.items ?? []}
      loading={source.loading} error={source.error} errorRequestId={source.requestId} onRefresh={source.reload}
      empty={{ title: t('console.audit.none') }}
      columns={[
        { title: t('console.audit.session'), dataIndex: 'id', render: id => <EntityRef kind="session" id={id} /> },
        { title: t('console.audit.subject'), dataIndex: 'subject_id' },
        { title: t('common.table.asset'), dataIndex: 'asset_id' },
        { title: t('common.table.account'), dataIndex: 'account_id' },
        { title: t('common.table.protocol'), dataIndex: 'protocol' },
        { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="session" status={value} /> },
        { title: t('console.audit.ip'), dataIndex: 'client_ip' },
        { title: t('console.audit.rangeStart'), dataIndex: 'created_at', render: value => <TimeText value={value} /> }
      ]}
    />
  );
}
