import { useConfirm } from '../../hooks/useConfirm';
import { DataState, DataTable, DetailDrawer, RowActions } from '../../ui';
import { notificationChannels } from './notificationChannels';
import { useI18n } from '../../i18n';
import { StatusBadge, TimeText } from '../../ui';
import { Button, Card, Form, Input, Modal, Select, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { UserSelect } from '../../components/UserSelect';
import { useApiData, useApiMessage } from '../pageUtils';
import type { ListResponse } from '../types';

type ChannelType =
  | 'webhook'
  | 'dingtalk'
  | 'feishu'
  | 'lark'
  | 'wecom'
  | 'slack'
  | 'sms'
  | 'email'
  | 'inbox';

type NotificationChannel = {
  id: number;
  name: string;
  url: string;
  channel_type: ChannelType;
  event_types: string[];
  status: 'active' | 'disabled';
  credential_configured: boolean;
};

type SystemMessageSubscription = {
  id: number;
  name: string;
  event_types: string[];
  webhook_endpoint_id: number;
  webhook_endpoint_name: string;
  channel_type: ChannelType;
  recipient_user_id: string | null;
  status: string;
};

import { events, type InAppMessage } from '../../components/shell/useNotifications';

const CREDENTIAL_CHANNELS = new Set<ChannelType>([
  'dingtalk',
  'feishu',
  'lark',
  'wecom',
  'slack',
  'sms',
  'email'
]);

export function NotificationChannelPanel({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const { options, channelLabel } = notificationChannels(t);
  const { api } = useAuth();
  const messages = useApiMessage();
  const { confirmAudited, confirm } = useConfirm();
  const [editing, setEditing] = useState<NotificationChannel>();
  const [busy, setBusy] = useState(false);
  const channels = useApiData(() => api.get<ListResponse<NotificationChannel>>('/api/v1/webhook-endpoints/'), []);
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<{
    name: string;
    channel_type: ChannelType;
    url?: string;
    credential?: string;
    status?: 'active' | 'disabled';
    event_types: string[];
  }>();

  const openCreate = () => {
    setEditing(undefined);
    form.resetFields();
    form.setFieldsValue({
      name: '',
      channel_type: 'webhook',
      url: '',
      credential: '',
      event_types: ['audit.event.created']
    });
    setOpen(true);
  };

  const columns: ColumnsType<NotificationChannel> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    { title: t('common.table.status'), dataIndex: 'status', render: v => <StatusBadge status={v === 'active' ? 'on' : 'off'} /> },
    {
      title: t('console.channels.channel'),
      dataIndex: 'channel_type',
      render: (value: ChannelType) => channelLabel(value)
    },
    {
      title: t('console.jobs.targets'),
      dataIndex: 'url',
      render: (url: string, record) => (record.channel_type === 'inbox' ? t('console.channels.tenantInbox') : url)
    },
    {
      title: t('console.channels.credential'),
      dataIndex: 'credential_configured',
      render: (configured: boolean) => (<StatusBadge status={configured ? 'configured' : 'not_configured'} />)
    },
    {
      title: t('console.audit.event'),
      dataIndex: 'event_types',
      render: (types: string[]) => (types ?? []).join(t('common.table.separator'))
    }
  ];

  if (canWrite) columns.push({
    title: t('common.table.action'), render: (_, row) => {
      const path = '/api/v1/webhook-endpoints/' + row.id;
      return <RowActions actions={[
        { label: t('common.actions.edit'), onClick: () => {
          setEditing(row);
          form.resetFields();
          form.setFieldsValue({ ...row, credential: '' });
          setOpen(true);
        } },
        { label: t('console.channels.test'), disabled: row.status === 'disabled', onClick: () => void confirm({
          title: t('console.channels.test'), description: row.name, onConfirm: async () => {
            await api.post(path + '/test', {});
            messages.success(t('console.channels.enqueued'));
          }
        }) },
        { label: t('common.actions.delete'), danger: true, onClick: () => void confirmAudited({
          title: t('common.actions.delete'), description: row.name, onConfirm: async ({ reason }) => {
            await api.delete(path, reason);
            channels.reload();
          }
        }) }
      ]} />;
    }
  });
  const items = channels.data?.items ?? [];

  return (
    <>
      <Card
        title={t('console.channels.title')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.channels.create')}
            </Button>
          ) : null
        }
      >
        <Typography.Paragraph type="secondary">
          {t('console.channels.hint')}
        </Typography.Paragraph>
        {channels.loading ? <DataState variant="loading" /> : null}
        {channels.error ? <DataState variant="error" message={channels.error} requestId={channels.requestId} onRetry={channels.reload} /> : null}
        {!channels.loading && !channels.error && items.length === 0 ? (
          <DataState variant="empty" title={t('console.channels.empty')} action={canWrite ? (
              <Button type="primary" onClick={openCreate}>
                {t('console.channels.create')}
              </Button>
            ) : null} />
        ) : null}
        {!channels.loading && !channels.error && items.length > 0 ? (
          <DataTable rowKey="id" dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <DetailDrawer title={t(editing ? 'common.actions.edit' : 'console.channels.createTitle')} open={open}
        onClose={() => setOpen(false)} footer={<Button type="primary" loading={busy} onClick={form.submit}>{t('common.actions.save')}</Button>}>
        <Form
          form={form}
          layout="vertical"
          onFinish={async (values) => {
            try {
              setBusy(true);
              if (editing) await api.patch('/api/v1/webhook-endpoints/' + editing.id, {
                name: values.name, event_types: values.event_types, status: values.status,
                url: values.url !== editing.url ? values.url : undefined,
                credential: values.credential || undefined
              });
              else await api.post('/api/v1/webhook-endpoints/', {
                name: values.name,
                channel_type: values.channel_type,
                url: values.channel_type === 'inbox' ? undefined : values.url,
                credential: values.credential || undefined,
                event_types: values.event_types
              });
              setOpen(false);
              messages.success(t('console.settings.saved'));
              channels.reload();
            } catch (err) {
              messages.error(err);
            } finally { setBusy(false); }
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          {editing && <Form.Item label={t('common.table.status')} name="status">
            <Select options={[{ value: 'active', label: t('common.actions.enable') }, { value: 'disabled', label: t('common.actions.disable') }]} />
          </Form.Item>}
          <Form.Item label={t('console.channels.type')} name="channel_type" rules={[{ required: true }]}>
            <Select disabled={!!editing} options={options} />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.channel_type !== next.channel_type}>
            {({ getFieldValue }) =>
              getFieldValue('channel_type') === 'inbox' ? null : (
                <Form.Item label="HTTPS URL" name="url" rules={[{ required: true, message: t('console.channels.url') }]}>
                  <Input placeholder="https://..." autoComplete="off" />
                </Form.Item>
              )
            }
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.channel_type !== next.channel_type}>
            {({ getFieldValue }) =>
              CREDENTIAL_CHANNELS.has(getFieldValue('channel_type')) ? (
                <Form.Item label={t('console.channels.secret')} name="credential">
                  <Input.Password autoComplete="new-password" />
                </Form.Item>
              ) : null
            }
          </Form.Item>
          <Form.Item label={t('console.audit.type')} name="event_types" rules={[{ required: true, message: t('console.channels.required') }]}>
            <Select mode="tags" tokenSeparators={[',']} placeholder={t('console.channels.example')} />
          </Form.Item>
        </Form>
      </DetailDrawer>
    </>
  );
}

export function SystemMessageSubscriptionPanel({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const { channelLabel } = notificationChannels(t);
  const { api } = useAuth();
  const messages = useApiMessage();
  const subscriptions = useApiData(
    () => api.get<ListResponse<SystemMessageSubscription>>('/api/v1/notification-subscriptions/'),
    []
  );
  const channels = useApiData(() => api.get<ListResponse<NotificationChannel>>('/api/v1/webhook-endpoints/'), []);
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<{
    name: string;
    webhook_endpoint_id: number;
    event_types: string[];
    recipient_user_id?: string;
  }>();

  const openCreate = () => {
    form.resetFields();
    form.setFieldsValue({
      name: '',
      event_types: ['audit.event.created']
    });
    setOpen(true);
  };

  const columns: ColumnsType<SystemMessageSubscription> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    {
      title: t('console.channels.channel'),
      render: (_: unknown, record) => `${record.webhook_endpoint_name}（${channelLabel(record.channel_type)}）`
    },
    {
      title: t('console.audit.event'),
      dataIndex: 'event_types',
      render: (types: string[]) => (types ?? []).join(t('common.table.separator'))
    },
    {
      title: t('console.channels.recipient'),
      dataIndex: 'recipient_user_id',
      render: (value: string | null) => value || '—'
    },
    {
      title: t('common.table.status'),
      dataIndex: 'status',
      render: (status: string) => (<StatusBadge status={status === 'active' ? 'on' : 'off'} />)
    }
  ];

  const { confirmAudited, confirm } = useConfirm();
  if (canWrite) columns.push({
    title: t('common.table.action'), render: (_, row) => {
      const path = '/api/v1/notification-subscriptions/' + row.id;
      const active = row.status === 'active';
      const label = t(active ? 'common.actions.disable' : 'common.actions.enable');
      return <RowActions actions={[
        { label, onClick: () => void confirm({ title: label, description: row.name, onConfirm: async () => {
          await api.patch(path, { status: active ? 'disabled' : 'active' });
          subscriptions.reload();
        } }) },
        { label: t('common.actions.delete'), danger: true, onClick: () => void confirmAudited({
          title: t('common.actions.delete'), description: row.name, onConfirm: async ({ reason }) => {
            await api.delete(path, reason);
            subscriptions.reload();
          }
        }) }
      ]} />;
    }
  });
  const items = subscriptions.data?.items ?? [];
  const channelOptions = (channels.data?.items ?? []).map((item) => ({
    value: item.id,
    label: `${item.name}（${channelLabel(item.channel_type)}）`,
    channel_type: item.channel_type
  }));

  return (
    <>
      <Card
        title={t('console.channels.subscriptions')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.channels.subscribe')}
            </Button>
          ) : null
        }
      >
        <Typography.Paragraph type="secondary">{t('console.channels.rules')}</Typography.Paragraph>
        {subscriptions.loading ? <DataState variant="loading" /> : null}
        {subscriptions.error ? (
          <DataState variant="error" message={subscriptions.error} requestId={subscriptions.requestId} onRetry={subscriptions.reload} />
        ) : null}
        {!subscriptions.loading && !subscriptions.error && items.length === 0 ? (
          <DataState variant="empty" title={t('console.channels.noSubscriptions')} action={canWrite ? (
              <Button type="primary" onClick={openCreate}>
                {t('console.channels.subscribe')}
              </Button>
            ) : null} />
        ) : null}
        {!subscriptions.loading && !subscriptions.error && items.length > 0 ? (
          <DataTable rowKey="id" dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <Modal title={t('console.channels.createSubscription')} open={open} onCancel={() => setOpen(false)} onOk={() => form.submit()} destroyOnHidden>
        <Form
          form={form}
          layout="vertical"
          onFinish={async (values) => {
            const selected = channelOptions.find((item) => item.value === values.webhook_endpoint_id);
            if (selected?.channel_type === 'inbox' && !values.recipient_user_id) {
              messages.error(t('console.channels.recipientRequired'));
              return;
            }
            try {
              await api.post('/api/v1/notification-subscriptions/', {
                name: values.name,
                event_types: values.event_types,
                webhook_endpoint_id: values.webhook_endpoint_id,
                recipient_user_id: values.recipient_user_id || undefined
              });
              setOpen(false);
              messages.success(t('console.settings.saved'));
              subscriptions.reload();
            } catch (err) {
              messages.error(err);
            }
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('console.channels.title')} name="webhook_endpoint_id" rules={[{ required: true, message: t('console.channels.select') }]}>
            <Select options={channelOptions} />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.webhook_endpoint_id !== next.webhook_endpoint_id}>
            {({ getFieldValue }) => {
              const selected = channelOptions.find((item) => item.value === getFieldValue('webhook_endpoint_id'));
              const inbox = selected?.channel_type === 'inbox';
              return (
                <Form.Item
                  label={inbox ? t('console.channels.recipient') : t('console.channels.forInbox')}
                  name="recipient_user_id"
                  rules={inbox ? [{ required: true, message: t('console.channels.recipientRequired') }] : undefined}
                >
                  <UserSelect />
                </Form.Item>
              );
            }}
          </Form.Item>
          <Form.Item label={t('console.audit.type')} name="event_types" rules={[{ required: true, message: t('console.channels.required') }]}>
            <Select mode="tags" tokenSeparators={[',']} placeholder={t('console.channels.example')} />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}

export function InAppMessagePanel() {
  const { t } = useI18n();
  const { api } = useAuth();
  const inbox = useApiData(() => api.get<ListResponse<InAppMessage>>('/api/v1/in-app-messages/'), []);
  const items = inbox.data?.items ?? [];
  const columns: ColumnsType<InAppMessage> = [
    { title: t('console.channels.subject'), render: (_, item) => {
      const label = events[item.event_type as keyof typeof events];
      return label ? t(label) : item.title;
    } },
    { title: t('common.table.status'), render: (_, item) => item.is_read || item.read_at ? t('nav.notifications.read') :
      <Button type="link" onClick={async () => {
        try {
          await api.post('/api/v1/in-app-messages/' + item.id + '/read');
          window.dispatchEvent(new Event('jg-inbox'));
          inbox.reload();
        } catch { inbox.reload(); }
      }}>{t('nav.notifications.markRead')}</Button> },
    { title: t('console.audit.event'), dataIndex: 'event_type' },
    { title: t('console.audit.time'), dataIndex: 'created_at', render: value => <TimeText value={value} /> }
  ];

  return (
    <Card title={t('console.channels.inbox')}>
      <Typography.Paragraph type="secondary">{t('console.channels.inboxHint')}</Typography.Paragraph>
      {inbox.loading ? <DataState variant="loading" /> : null}
      {inbox.error ? <DataState variant="error" message={inbox.error} requestId={inbox.requestId} onRetry={inbox.reload} /> : null}
      {!inbox.loading && !inbox.error && items.length === 0 ? <DataState variant="empty" title={t('console.channels.noMessages')} /> : null}
      {!inbox.loading && !inbox.error && items.length > 0 ? (
        <DataTable rowKey="id" dataSource={items} columns={columns} />
      ) : null}
    </Card>
  );
}
