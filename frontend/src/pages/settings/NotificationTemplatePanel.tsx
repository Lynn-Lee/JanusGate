import { StatusBadge } from '../../ui';
import { useConfirm } from '../../hooks/useConfirm';
import { Alert, Button, Card, Empty, Form, Input, Modal, Select, Space, Table, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';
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

const CHANNEL_OPTIONS = [
  { value: '*', label: '全部渠道（*）' },
  { value: 'webhook', label: '通用 WebHook' },
  { value: 'dingtalk', label: '钉钉' },
  { value: 'feishu', label: '飞书' },
  { value: 'lark', label: 'Lark' },
  { value: 'wecom', label: '企业微信' },
  { value: 'slack', label: 'Slack' },
  { value: 'sms', label: '短信网关' },
  { value: 'email', label: '邮件网关' },
  { value: 'inbox', label: '站内信' }
];

const VARIABLE_HINT = '只允许白名单变量：{{ event_type }}、{{ tenant_id }}、{{ resource_name }}、{{ resource_id }}、{{ actor_username }}；缺失变量渲染为空串，其它占位符会被拒绝。';

export function NotificationTemplatePanel({ canWrite }: { canWrite: boolean }) {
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
  const [previewError, setPreviewError] = useState('');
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
      body_template: '事件 {{ event_type }}，资源 {{ resource_name }}（{{ resource_id }}）。',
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
      title: '确定删除这个通知模板？',
      description: row.name,
      okText: '删除',
      onConfirm: async () => {
        await api.delete(`/api/v1/notification-templates/${row.id}`);
        messages.success('已删除');
        templates.reload();
      }
    });
  };

  const toggleStatus = async (row: NotificationTemplate) => {
    try {
      await api.patch(`/api/v1/notification-templates/${row.id}`, {
        status: row.status === 'active' ? 'disabled' : 'active'
      });
      messages.success(row.status === 'active' ? '已停用' : '已启用');
      templates.reload();
    } catch (err) {
      if (row.status === 'active') throw err;
      messages.error(getErrorMessage(err));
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
      setPreviewError(getErrorMessage(err));
    }
  };

  const columns: ColumnsType<NotificationTemplate> = [
    { title: '名称', dataIndex: 'name' },
    {
      title: '事件',
      dataIndex: 'event_types',
      render: (types: string[]) => (types ?? []).join('、')
    },
    {
      title: '渠道',
      dataIndex: 'channel_types',
      render: (types: string[]) =>
        (types ?? []).map((item) => CHANNEL_OPTIONS.find((option) => option.value === item)?.label ?? item).join('、')
    },
    {
      title: '状态',
      dataIndex: 'status',
      render: (status: string) => (<StatusBadge status={status === 'active' ? 'on' : 'off'} />)
    },
    ...(canWrite
      ? [
          {
            title: '操作',
            render: (_: unknown, record: NotificationTemplate) => (
              <Space>
                <Button type="link" onClick={() => openEdit(record)}>
                  编辑
                </Button>
                <Button type="link" onClick={() => {
                    if (record.status === 'active') void confirmLocal({
                      title: '停用通知模板', description: record.name, onConfirm: () => toggleStatus(record)
                    });
                    else void toggleStatus(record);
                  }}>
                  {record.status === 'active' ? '停用' : '启用'}
                </Button>
                <Button type="link" danger onClick={() => confirmDelete(record)}>
                  删除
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
        title="通知消息模板"
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              创建模板
            </Button>
          ) : null
        }
      >
        <Typography.Paragraph type="secondary">
          按事件类型与渠道匹配（多个命中取最早创建）；命中后渲染标题/正文随投递发送，未命中保持原有内容。{VARIABLE_HINT}
        </Typography.Paragraph>
        {templates.loading ? <LoadingState /> : null}
        {templates.error ? <ErrorState message={templates.error} requestId={templates.requestId} onRetry={templates.reload} /> : null}
        {!templates.loading && !templates.error && items.length === 0 ? (
          <Empty description="还没有通知消息模板">
            {canWrite ? (
              <Button type="primary" onClick={openCreate}>
                创建模板
              </Button>
            ) : null}
          </Empty>
        ) : null}
        {!templates.loading && !templates.error && items.length > 0 ? (
          <Table rowKey="id" pagination={false} dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <Modal
        title={editing ? '编辑通知模板' : '创建通知模板'}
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
              messages.success('已保存');
              templates.reload();
            } catch (err) {
              messages.error(getErrorMessage(err));
            }
          }}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}>
            <Input maxLength={120} />
          </Form.Item>
          <Form.Item label="描述" name="description">
            <Input maxLength={240} />
          </Form.Item>
          <Form.Item label="事件类型" name="event_types" rules={[{ required: true, message: '请输入事件类型' }]}>
            <Select mode="tags" tokenSeparators={[',']} placeholder="例如 audit.event.created，* 表示全部" />
          </Form.Item>
          <Form.Item label="适用渠道" name="channel_types" rules={[{ required: true, message: '请选择渠道' }]}>
            <Select mode="multiple" options={CHANNEL_OPTIONS} />
          </Form.Item>
          <Form.Item
            label="标题模板"
            name="title_template"
            rules={[{ required: true, message: '请输入标题模板' }]}
          >
            <Input maxLength={240} placeholder="[{{ event_type }}] {{ resource_name }}" />
          </Form.Item>
          <Form.Item
            label="正文模板"
            name="body_template"
            rules={[{ required: true, message: '请输入正文模板' }]}
            extra={VARIABLE_HINT}
          >
            <Input.TextArea rows={3} maxLength={4000} />
          </Form.Item>
          <Space>
            <Form.Item label="预览事件类型" name="preview_event_type">
              <Input style={{ width: 220 }} />
            </Form.Item>
            <Form.Item label="预览资源名" name="preview_resource_name">
              <Input style={{ width: 180 }} />
            </Form.Item>
          </Space>
          <Button onClick={() => void runPreview()}>渲染预览</Button>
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
