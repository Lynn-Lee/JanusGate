import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Card, Empty, Form, Input, Modal, Select, Space, Table } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiMessage } from '../pageUtils';
import type { GatewayCandidate, ListResponse, Zone } from '../types';

export function ZonePanels({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmLocal } = useConfirm();
  const messages = useApiMessage();
  const zones = useApiData(() => api.get<ListResponse<Zone>>('/api/v1/zones/'), []);
  const candidates = useApiData(
    () => api.get<GatewayCandidate[]>('/api/v1/zones/gateway-candidates/'),
    []
  );
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<Zone | null>(null);
  const [form] = Form.useForm<{ name: string; gateway_asset_ids: number[] }>();

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ name: '', gateway_asset_ids: [] });
    setOpen(true);
  };

  const openEdit = (zone: Zone) => {
    setEditing(zone);
    form.setFieldsValue({
      name: zone.name,
      gateway_asset_ids: zone.gateway_asset_ids ?? []
    });
    setOpen(true);
  };

  const confirmDelete = (zone: Zone) => {
    void confirmLocal({
      title: t('console.zones.delete'),
      description: zone.name,
      okText: t('common.actions.delete'),
      onConfirm: async () => {
        await api.delete(`/api/v1/zones/${zone.id}`);
        messages.success(t('console.settings.deleted'));
        zones.reload();
      }
    });
  };

  const columns: ColumnsType<Zone> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    {
      title: t('console.zones.gateway'),
      dataIndex: 'gateway_count',
      render: (count: number) => t('console.zones.count', { count })
    },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: Zone) => (
              <Space>
                <Button type="link" onClick={() => openEdit(record)}>
                  {t('common.actions.edit')}
                </Button>
                <Button type="link" danger onClick={() => confirmDelete(record)}>
                  {t('common.actions.delete')}
                </Button>
              </Space>
            )
          } as ColumnsType<Zone>[number]
        ]
      : [])
  ];

  const items = zones.data?.items ?? [];

  return (
    <>
      <Card
        title={t('console.zones.zone')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.zones.create')}
            </Button>
          ) : null
        }
      >
        {zones.loading ? <LoadingState /> : null}
        {zones.error ? <ErrorState message={zones.error} requestId={zones.requestId} onRetry={zones.reload} /> : null}
        {!zones.loading && !zones.error && items.length === 0 ? (
          <Empty description={t('console.zones.none')}>
            {canWrite ? (
              <Button type="primary" onClick={openCreate}>
                {t('console.zones.create')}
              </Button>
            ) : null}
          </Empty>
        ) : null}
        {!zones.loading && !zones.error && items.length > 0 ? (
          <Table rowKey="id" pagination={false} dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <Modal
        title={editing ? t('console.zones.edit') : t('console.zones.create')}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={async (values) => {
            const payload = {
              name: values.name,
              gateway_asset_ids: values.gateway_asset_ids ?? []
            };
            if (editing) {
              await api.patch(`/api/v1/zones/${editing.id}`, payload);
            } else {
              await api.post('/api/v1/zones/', payload);
            }
            setOpen(false);
            messages.success(t('console.settings.saved'));
            zones.reload();
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('console.zones.members')} name="gateway_asset_ids">
            <Select
              mode="multiple"
              allowClear
              placeholder={t('console.zones.hosts')}
              options={(candidates.data ?? []).map((item) => ({
                value: item.id,
                label: `${item.name}（${item.address}）`
              }))}
            />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}
