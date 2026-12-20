import { notificationChannels } from './notificationChannels';
import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { useConfirm } from '../../hooks/useConfirm';
import { Alert, Button, Card, Empty, Form, Input, Modal, Select, Space, Table, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiError, useApiMessage } from '../pageUtils';
import type { ListResponse } from '../types';

type NotificationTemplate = {
  id: number;
  name: string;
  description: string;
  event_types: string[];
  channel_types: string[];
  title_template: string;
  body_template: string;
  status: string;
};

type TemplateFormValues = {
  name: string;
  description?: string;
  event_types: string[];
  channel_types: string[];
  title_template: string;
  body_template: string;
  preview_event_type?: string;
  preview_resource_name?: string;
};

export function NotificationTemplatePanel({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const channelOptions = [{ value: '*', label: t('console.templates.all') }, ...notificationChannels(t).options];
  const { api } = useAuth();
  const { confirmLocal } = useConfirm();
  const messages = useApiMessage();
  const templates = useApiData(
    () => api.get<ListResponse<NotificationTemplate>>('/api/v1/notification-templates/'),
    []
  );
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<NotificationTemplate | null>(null);
  const [preview, setPreview] = useState<{ title: string; body: string } | null>(null);
  const [previewError, setPreviewError] = useApiError();
  const [form] = Form.useForm<TemplateFormValues>();

  const openCreate = () => {
    setEditing(null);
    setPreview(null);
    setPreviewError('');
    form.resetFields();
    form.setFieldsValue({
      name: '',
      description: '',
      event_types: ['audit.event.created'],
      channel_types: ['*'],
      title_template: '[{{ event_type }}] {{ resource_name }}',
      body_template: t('console.templates.draft'),
      preview_event_type: 'audit.event.created',
      preview_resource_name: 'bastion'
    });
    setOpen(true);
  };

  const openEdit = (row: NotificationTemplate) => {
    setEditing(row);
    setPreview(null);
    setPreviewError('');
    form.setFieldsValue({
      name: row.name,
      description: row.description,
      event_types: row.event_types,
      channel_types: row.channel_types,
      title_template: row.title_template,
      body_template: row.body_template,
      preview_event_type: row.event_types[0] ?? 'audit.event.created',
      preview_resource_name: 'bastion'
    });
    setOpen(true);
  };

  const confirmDelete = (row: NotificationTemplate) => {
    void confirmLocal({
      title: t('console.templates.delete'),
      description: row.name,
      okText: t('common.actions.delete'),
      onConfirm: async () => {
        await api.delete(`/api/v1/notification-templates/${row.id}`);
        messages.success(t('console.settings.deleted'));
        templates.reload();
      }
    });
  };

  const toggleStatus = async (row: NotificationTemplate) => {
    try {
      await api.patch(`/api/v1/notification-templates/${row.id}`, {
        status: row.status === 'active' ? 'disabled' : 'active'
      });
      messages.success(row.status === 'active' ? t('status.job.disabled') : t('status.job.enabled'));
      templates.reload();
    } catch (err) {
      if (row.status === 'active') throw err;
      messages.error(err);
    }
  };

  const runPreview = async () => {
    const values = form.getFieldsValue();
    setPreview(null);
    setPreviewError('');
    try {
      const result = await api.post<{ title: string; body: string }>('/api/v1/notification-templates/preview', {
        title_template: values.title_template,
        body_template: values.body_template,
        event_type: values.preview_event_type || 'audit.event.created',
        payload: { resource_name: values.preview_resource_name || '' }
      });
      setPreview(result);
    } catch (err) {
      setPreviewError(err);
    }
  };

  const columns: ColumnsType<NotificationTemplate> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    {
      title: t('console.audit.event'),
      dataIndex: 'event_types',
      render: (types: string[]) => (types ?? []).join(t('common.table.separator'))
    },
    {
      title: t('console.channels.channel'),
      dataIndex: 'channel_types',
      render: (types: string[]) =>
        (types ?? []).map((item) => channelOptions.find((option) => option.value === item)?.label ?? item).join(t('common.table.separator'))
    },
    {
      title: t('common.table.status'),
      dataIndex: 'status',
      render: (status: string) => (<StatusBadge status={status === 'active' ? 'on' : 'off'} />)
    },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: NotificationTemplate) => (
              <Space>
                <Button type="link" onClick={() => openEdit(record)}>
                  {t('common.actions.edit')}
                </Button>
                <Button type="link" onClick={() => {
                    if (record.status === 'active') void confirmLocal({
                      title: t('console.templates.disable'), description: record.name, onConfirm: () => toggleStatus(record)
                    });
                    else void toggleStatus(record);
                  }}>
                  {record.status === 'active' ? t('common.actions.disable') : t('common.actions.enable')}
                </Button>
                <Button type="link" danger onClick={() => confirmDelete(record)}>
                  {t('common.actions.delete')}
                </Button>
              </Space>
            )
          } as ColumnsType<NotificationTemplate>[number]
        ]
      : [])
  ];

  const items = templates.data?.items ?? [];

  return (
    <>
      <Card
        title={t('console.templates.title')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.settings.newTemplate')}
            </Button>
          ) : null
        }
      >
        <Typography.Paragraph type="secondary">
          {t('console.templates.hint')}{t('console.templates.variables')}
        </Typography.Paragraph>
        {templates.loading ? <LoadingState /> : null}
        {templates.error ? <ErrorState message={templates.error} requestId={templates.requestId} onRetry={templates.reload} /> : null}
        {!templates.loading && !templates.error && items.length === 0 ? (
          <Empty description={t('console.templates.empty')}>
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
        title={editing ? t('console.templates.edit') : t('console.templates.create')}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
        width={640}
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={async (values) => {
            const payload = {
              name: values.name,
              description: values.description || '',
              event_types: values.event_types,
              channel_types: values.channel_types,
              title_template: values.title_template,
              body_template: values.body_template
            };
            try {
              if (editing) {
                await api.patch(`/api/v1/notification-templates/${editing.id}`, payload);
              } else {
                await api.post('/api/v1/notification-templates/', payload);
              }
              setOpen(false);
              messages.success(t('console.settings.saved'));
              templates.reload();
            } catch (err) {
              messages.error(err);
            }
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input maxLength={120} />
          </Form.Item>
          <Form.Item label={t('common.table.description')} name="description">
            <Input maxLength={240} />
          </Form.Item>
          <Form.Item label={t('console.audit.type')} name="event_types" rules={[{ required: true, message: t('console.channels.required') }]}>
            <Select mode="tags" tokenSeparators={[',']} placeholder={t('console.templates.example')} />
          </Form.Item>
          <Form.Item label={t('console.templates.channels')} name="channel_types" rules={[{ required: true, message: t('console.channels.select') }]}>
            <Select mode="multiple" options={channelOptions} />
          </Form.Item>
          <Form.Item
            label={t('console.templates.subject')}
            name="title_template"
            rules={[{ required: true, message: t('console.templates.subjectRequired') }]}
          >
            <Input maxLength={240} placeholder="[{{ event_type }}] {{ resource_name }}" />
          </Form.Item>
          <Form.Item
            label={t('console.templates.body')}
            name="body_template"
            rules={[{ required: true, message: t('console.templates.bodyRequired') }]}
            extra={t('console.templates.variables')}
          >
            <Input.TextArea rows={3} maxLength={4000} />
          </Form.Item>
          <Space>
            <Form.Item label={t('console.templates.event')} name="preview_event_type">
              <Input style={{ width: 220 }} />
            </Form.Item>
            <Form.Item label={t('console.templates.resource')} name="preview_resource_name">
              <Input style={{ width: 180 }} />
            </Form.Item>
          </Space>
          <Button onClick={() => void runPreview()}>{t('console.templates.preview')}</Button>
          {preview ? (
            <Alert
              style={{ marginTop: 12 }}
              type="success"
              role="status"
              message={preview.title}
              description={preview.body}
            />
          ) : null}
          {previewError ? (
            <Alert style={{ marginTop: 12 }} type="error" role="alert" message={previewError} />
          ) : null}
        </Form>
      </Modal>
    </>
  );
}
