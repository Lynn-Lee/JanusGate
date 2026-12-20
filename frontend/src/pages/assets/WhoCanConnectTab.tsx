import { useConfirm } from '../../hooks/useConfirm';
import { TimeText, StatusBadge } from '../../ui';
import { Button, Empty, Space, Table } from 'antd';
import { useMemo, useState, type ReactNode } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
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
  const { confirmLocal } = useConfirm();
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
            <span style={disabled ? { color: 'var(--jg-text-disabled)' } : undefined}>{`组 ${name}`}</span>
            {disabled ? <StatusBadge status="disabled" /> : null}
          </Space>
        ),
        disabled
      };
    }
    const label = userById.get(record.subject_id) ?? record.subject_id;
    return { text: `用户 ${label}`, disabled: false };
  };

  const remove = (grant: AssetGrant) => {
    if (grant.inherited) return;
    const group = groupById.get(grant.subject_id);
    const subject = grant.subject_type === 'user_group'
      ? `组 ${group?.name ?? grant.subject_id}（${group?.member_count ?? 0} 人）`
      : `用户 ${userById.get(grant.subject_id) ?? grant.subject_id}`;
    return confirmLocal({
      title: `确定移出 ${subject}？`, okText: '移出',
      description: `移除对 ${assetId ?? node.name} 的直接连接授权。`,
      onConfirm: async () => {
        await api.delete(`/api/v1/asset-permissions/${grant.id}`);
        onReload();
      }
    });
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <Button type="primary" onClick={() => setOpen(true)}>
        添加
      </Button>
      {loading ? <LoadingState /> : null}
      {error ? <ErrorState message={error} requestId={requestId} onRetry={onReload} /> : null}
      {!loading && !error && items.length === 0 ? <Empty description="还没有人能连" /> : null}
      {!loading && !error && items.length > 0 ? (
        <Table
          rowKey="id"
          dataSource={items}
          pagination={false}
          columns={[
            {
              title: '主体',
              render: (_: unknown, record: AssetGrant) => subjectLabel(record).text
            },
            {
              title: '来源',
              render: (_: unknown, record: AssetGrant) =>
                record.inherited && record.inherited_from_node_name
                  ? `来自节点 ${record.inherited_from_node_name}`
                  : '直接授权'
            },
            {
              title: '到期',
              render: (_: unknown, record: AssetGrant) =>
                record.expired ? <StatusBadge domain="grant" status="expired" /> : <TimeText value={record.expires_at} emptyText="长期" />
            },
            {
              title: '操作',
              render: (_: unknown, record: AssetGrant) =>
                record.inherited ? null : (
                  <Button type="link" danger onClick={() => void remove(record)}>
                    移出
                  </Button>
                )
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
