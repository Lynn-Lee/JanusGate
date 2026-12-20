import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Card, Empty, Form, Input, Modal, Space, Table } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiMessage } from '../pageUtils';
import type { AccountTemplate, ListResponse } from '../types';

export function AccountTemplatePanels({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmLocal } = useConfirm();
  const messages = useApiMessage();
  const templates = useApiData(() => api.get<ListResponse<AccountTemplate>>('/api/v1/account-templates/'), []);
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<AccountTemplate | null>(null);
  const [form] = Form.useForm<{ name: string; default_username: string }>();

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ name: '', default_username: '' });
    setOpen(true);
  };

  const openEdit = (row: AccountTemplate) => {
    setEditing(row);
    form.setFieldsValue({ name: row.name, default_username: row.default_username });
    setOpen(true);
  };

  const confirmDelete = (row: AccountTemplate) => {
    void confirmLocal({
      title: t('console.settings.deleteTemplate'),
      description: row.name,
      okText: t('common.actions.delete'),
      onConfirm: async () => {
        await api.delete(`/api/v1/account-templates/${row.id}`);
        messages.success(t('console.settings.deleted'));
        templates.reload();
      }
    });
  };

  const columns: ColumnsType<AccountTemplate> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    { title: t('common.table.protocol'), dataIndex: 'protocol' },
    { title: t('console.settings.defaultUser'), dataIndex: 'default_username' },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: AccountTemplate) => (
              <Space>
                <Button type="link" onClick={() => openEdit(record)}>
                  {t('common.actions.edit')}
                </Button>
                <Button type="link" danger onClick={() => confirmDelete(record)}>
                  {t('common.actions.delete')}
                </Button>
              </Space>
            )
          } as ColumnsType<AccountTemplate>[number]
        ]
      : [])
  ];

  const items = templates.data?.items ?? [];

  return (
    <>
      <Card
        title={t('console.accounts.template')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.settings.newTemplate')}
            </Button>
          ) : null
        }
      >
        {templates.loading ? <LoadingState /> : null}
        {templates.error ? <ErrorState message={templates.error} requestId={templates.requestId} onRetry={templates.reload} /> : null}
        {!templates.loading && !templates.error && items.length === 0 ? (
          <Empty description={t('console.settings.noTemplates')}>
            {canWrite ? (
              <Button type="primary" onClick={openCreate}>
                {t('console.settings.newTemplate')}
              </Button>
            ) : null}
          </Empty>
        ) : null}
        {!templates.loading && !templates.error && items.length > 0 ? (
          <Table rowKey="id" pagination={false} dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <Modal
        title={editing ? t('console.settings.editTemplate') : t('console.settings.createTemplate')}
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
              default_username: values.default_username
            };
            if (editing) {
              await api.patch(`/api/v1/account-templates/${editing.id}`, payload);
            } else {
              await api.post('/api/v1/account-templates/', payload);
            }
            setOpen(false);
            messages.success(t('console.settings.saved'));
            templates.reload();
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('common.table.protocol')}>
            <Input value="ssh" disabled />
          </Form.Item>
          <Form.Item
            label={t('console.settings.defaultUser')}
            name="default_username"
            rules={[{ required: true, message: t('console.settings.defaultRequired') }]}
          >
            <Input />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}
