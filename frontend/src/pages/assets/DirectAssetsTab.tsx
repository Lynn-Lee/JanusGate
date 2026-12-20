import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Empty, Form, Modal, Select, Space, Table } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiMessage } from '../pageUtils';
import type { AssetNode, ConnectImpact, TreeAsset, Zone } from '../types';
import { impactCopy } from './treeUtils';

export function DirectAssetsTab({
  node,
  items,
  loading,
  error,
  requestId,
  onReload,
  onWhoCanConnect
}: {
  node: AssetNode;
  items: TreeAsset[];
  loading: boolean;
  error: string;
  requestId?: string;
  onReload: () => void;
  onWhoCanConnect: (assetId: number) => void;
}) {
  const { confirm, confirmLocal } = useConfirm();
  const { t } = useI18n();
  const { api } = useAuth();
  const notify = useApiMessage();
  const zones = useApiData(() => api.get<{ items: Zone[]; total: number }>('/api/v1/zones/'), []);
  const [editOpen, setEditOpen] = useState(false);
  const [editing, setEditing] = useState<TreeAsset | null>(null);
  const [editForm] = Form.useForm<{ zone_id?: number | null }>();

  const hang = async () => {
    const picker = await api.get<{ items: TreeAsset[] }>('/api/v1/asset-nodes/ungrouped-assets');
    const options = picker.items
      .filter((item) => item.node_id !== node.id)
      .map((item) => ({ value: item.id, label: `${item.name}（${item.location_label}）` }));
    let assetId = options[0]?.value as number | undefined;
    void confirm({
      title: t('console.assets.assign'),
      description: (
        <Select
          style={{ width: '100%' }}
          defaultValue={assetId}
          options={options}
          onChange={(value) => {
            assetId = value;
          }}
        />
      ),
      onConfirm: async () => {
        if (assetId == null) {
          return;
        }
        const impact = await api.get<ConnectImpact>(
          `/api/v1/asset-nodes/${node.id}/hang-impact?asset_id=${assetId}`
        );
        void confirm({
          title: t('console.assets.confirmAssign'),
          description: <pre style={{ whiteSpace: 'pre-wrap' }}>{impactCopy(impact, t)}</pre>,
          onConfirm: async () => {
            await api.post(`/api/v1/asset-nodes/${node.id}/assets`, { asset_id: assetId });
            onReload();
          }
        });
      }
    });
  };

  const ungroup = async (assetId: number) => {
    const impact = await api.get<ConnectImpact>(
      `/api/v1/asset-nodes/ungroup-impact?asset_id=${assetId}`
    );
    void confirmLocal({
      title: t('common.actions.remove'), impacts: [String(assetId)],
      description: <pre style={{ whiteSpace: 'pre-wrap' }}>{impactCopy(impact, t)}</pre>,
      onConfirm: async () => {
        await api.post('/api/v1/asset-nodes/ungroup', { asset_id: assetId });
        onReload();
      }
    });
  };

  const openEdit = (record: TreeAsset) => {
    setEditing(record);
    editForm.setFieldsValue({
      zone_id: record.zone_id ?? undefined
    });
    setEditOpen(true);
  };

  const zoneName = (zoneId: number | null | undefined) => {
    if (zoneId == null) {
      return t('console.assets.directConnection');
    }
    const match = (zones.data?.items ?? []).find((item) => item.id === zoneId);
    return match?.name ?? t('console.assets.zoneId', { id: zoneId });
  };

  if (loading) {
    return <LoadingState />;
  }
  if (error) {
    return <ErrorState message={error} requestId={requestId} onRetry={onReload} />;
  }
  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <Button onClick={() => void hang().catch(err => notify.error(err))}>{t('console.assets.assign')}</Button>
      {items.length === 0 ? (
        <Empty description={t('console.assets.noAssets')} />
      ) : (
        <Table
          rowKey="id"
          dataSource={items}
          pagination={false}
          columns={[
            { title: t('common.table.asset'), dataIndex: 'name' },
            { title: t('workspace.assets.address'), dataIndex: 'address' },
            {
              title: t('console.assets.zone'),
              render: (_: unknown, record: TreeAsset) => zoneName(record.zone_id)
            },
            {
              title: t('common.table.action'),
              render: (_: unknown, record: TreeAsset) => (
                <Space>
                  <Button type="link" onClick={() => openEdit(record)}>
                    {t('common.actions.edit')}
                  </Button>
                  <Button type="link" onClick={() => onWhoCanConnect(record.id)}>
                    {t('console.assets.access')}
                  </Button>
                  <Button type="link" onClick={() => void ungroup(record.id).catch(err => notify.error(err))}>
                    {t('common.actions.remove')}
                  </Button>
                </Space>
              )
            }
          ]}
        />
      )}
      <Modal
        title={t('console.assets.edit')}
        open={editOpen}
        onCancel={() => setEditOpen(false)}
        onOk={() => editForm.submit()}
        destroyOnHidden
      >
        <Form
          form={editForm}
          layout="vertical"
          onFinish={async (values) => {
            if (!editing) {
              return;
            }
            try {
              await api.patch(`/api/v1/assets/${editing.id}`, {
                zone_id: values.zone_id ?? null
              });
              notify.success(t('console.assets.saved'));
              setEditOpen(false);
              onReload();
            } catch (err) {
              notify.error(err);
            }
          }}
        >
          <Form.Item label={t('console.assets.zone')} name="zone_id">
            <Select
              allowClear
              placeholder={t('console.assets.directConnection')}
              options={(zones.data?.items ?? []).map((item) => ({
                value: item.id,
                label: item.name
              }))}
            />
          </Form.Item>
        </Form>
      </Modal>
    </Space>
  );
}
