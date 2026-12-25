import { useUrlFilters } from '../../hooks/useUrlFilters';
import { DataState } from '../../ui';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { useConfirm } from '../../hooks/useConfirm';
import { TimeText, StatusBadge, DataTable, RowActions } from '../../ui';
import { Button, Space } from 'antd';
import { useMemo, useState, type ReactNode } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { fetchAllDirectoryUsers } from '../../api/directory';
import { useApiData } from '../pageUtils';
import type { AssetGrant, AssetNode, ListResponse, UserGroup } from '../types';
import { AddGrantModal } from './AddGrantModal';

export function WhoCanConnectTab({
  node,
  assetId,
  items,
  loading,
  error,
  requestId,
  onReload
}: {
  node: AssetNode;
  assetId: number | null;
  items: AssetGrant[];
  loading: boolean;
  error: string;
  requestId?: string;
  onReload: () => void;
}) {
  const { q, filter, pagination } = useUrlFilters();
  const mobile = useMedia('(max-width: 767px)');
  const { confirmAudited } = useConfirm();
  const { t } = useI18n();
  const { api } = useAuth();
  const [open, setOpen] = useState(false);
  const groups = useApiData(() => api.get<ListResponse<UserGroup>>('/api/v1/user-groups/'), []);
  const directoryUsers = useApiData(() => fetchAllDirectoryUsers(api), []);
  const groupById = useMemo(() => {
    const map = new Map<string, UserGroup>();
    for (const group of groups.data?.items ?? []) {
      map.set(group.id, group);
    }
    return map;
  }, [groups.data]);
  const userById = useMemo(() => {
    const map = new Map<string, string>();
    for (const user of directoryUsers.data?.items ?? []) {
      map.set(String(user.id), user.display_name ? `${user.username}（${user.display_name}）` : user.username);
    }
    return map;
  }, [directoryUsers.data]);

  const subjectLabel = (record: AssetGrant): { text: ReactNode; disabled: boolean } => {
    if (record.subject_type === 'user_group') {
      const group = groupById.get(record.subject_id);
      const name = group?.name ?? record.subject_id;
      const disabled = group ? !group.enabled : false;
      return {
        text: (
          <Space>
            <span className={disabled ? 'jg-muted' : undefined}>{t('console.assets.groupName', { name })}</span>
            {disabled ? <StatusBadge status="disabled" /> : null}
          </Space>
        ),
        disabled
      };
    }
    const label = userById.get(record.subject_id) ?? record.subject_id;
    return { text: t('console.assets.userName', { name: label }), disabled: false };
  };

  const remove = (grant: AssetGrant) => {
    if (grant.inherited) return;
    const group = groupById.get(grant.subject_id);
    const subject = grant.subject_type === 'user_group'
      ? t('console.assets.members', { name: group?.name ?? grant.subject_id, count: group?.member_count ?? 0 })
      : t('console.assets.userName', { name: userById.get(grant.subject_id) ?? grant.subject_id });
    return confirmAudited({
      title: t('console.assets.confirmRemove', { subject }), okText: t('common.actions.remove'),
      description: t('console.assets.removeImpact', { target: assetId ?? node.name }),
      onConfirm: async ({ reason }) => {
        await api.delete(`/api/v1/asset-permissions/${grant.id}`, reason);
        onReload();
      }
    });
  };

  return (
    <Space direction="vertical" className="jg-wide">
      <Button type="primary" onClick={() => setOpen(true)}>
        {t('common.actions.add')}
      </Button>
      {loading ? <DataState variant="loading" /> : null}
      {error ? <DataState variant="error" message={error} requestId={requestId} onRetry={onReload} /> : null}
      {!loading && !error && items.length === 0 ? <DataState variant="empty" title={t('console.assets.noAccess')} /> : null}
      {!loading && !error && items.length > 0 ? (
        <DataTable
          rowKey="id"
          search={{ value: q, onChange: filter('q') }} pagination={pagination}
          dataSource={items.filter(g => [g.account_id, g.protocol, g.subject_id].join(' ').toLowerCase().includes(q.toLowerCase()))}
          onRefresh={onReload}
          columns={[
            {
              title: t('console.audit.subject'),
              render: (_: unknown, record: AssetGrant) => subjectLabel(record).text
            },
            { title: t('common.table.account'), render: (_, grant) => grant.account_id || t('console.grants.all') },
            { title: t('common.table.protocol'), render: (_, grant) => grant.protocol?.toUpperCase() || t('console.grants.allProtocols') },
            {
              title: t('console.assets.source'),
              render: (_: unknown, record: AssetGrant) =>
                record.inherited && record.inherited_from_node_name
                  ? t('console.assets.inherited', { name: record.inherited_from_node_name })
                  : t('console.assets.directGrant')
            },
            {
              title: t('console.assets.expires'),
              render: (_: unknown, record: AssetGrant) =>
                record.expired ? <StatusBadge domain="grant" status="expired" /> : <TimeText value={record.expires_at} emptyText={t('console.assets.permanent')} />
            },
            {
              title: t('common.table.action'), fixed: mobile ? false : 'right',
              render: (_: unknown, record: AssetGrant) =>
                record.inherited ? null : <RowActions actions={[{ label: t('common.actions.remove'), danger: true,
                  onClick: () => void remove(record) }]} />
            }
          ]}
        />
      ) : null}
      <AddGrantModal
        open={open}
        nodeId={node.id}
        assetId={assetId}
        onClose={() => setOpen(false)}
        onDone={() => {
          setOpen(false);
          onReload();
        }}
      />
    </Space>
  );
}
