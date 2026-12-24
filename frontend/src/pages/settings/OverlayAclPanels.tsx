import { AssetSelect } from '../assets/AssetSelect';
import { DataState, DataTable } from '../../ui';
import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Card, Form, Input, Modal, Select, Space, Tabs, TimePicker, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import dayjs, { type Dayjs } from 'dayjs';
import { useMemo, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { UserSelect } from '../../components/UserSelect';
import { fetchAllDirectoryUsers } from '../../api/directory';
import { useApiData, useApiMessage } from '../pageUtils';
import type { AssetNode, ListResponse } from '../types';
import {
  ACTION_OPTIONS,
  LOGIN_OVERLAY_ACTION_OPTIONS,
  PROTOCOL_OPTIONS,
  actionLabel,
  loginAclUserLabel,
  type ConnectMethodAcl,
  type LoginAcl,
  type LoginAssetAcl,
  type OverlayAction
} from './overlayAclShared';

function AclActionFields({ allowReview = false }: { allowReview?: boolean }) {
  const { t } = useI18n();
  const actions = allowReview ? LOGIN_OVERLAY_ACTION_OPTIONS : ACTION_OPTIONS;
  return (
    <>
      <Form.Item label={t('console.acl.priority')} name="priority" rules={[{ required: true }]}>
        <Select options={Array.from({ length: 100 }, (_, index) => ({ value: index + 1, label: String(index + 1) }))} />
      </Form.Item>
      <Form.Item label={t('console.audit.action')} name="action" rules={[{ required: true }]}>
        <Select options={actions.map(({ value }) => ({ value, label: actionLabel(value, t) }))} />
      </Form.Item>
      {allowReview && (
        <Form.Item noStyle shouldUpdate={(prev, cur) => prev.action !== cur.action}>
          {({ getFieldValue }) => getFieldValue('action') === 'review' ? (
            <Form.Item label={t('console.acl.reviewer')} name="reviewer_subject_ids">
              <UserSelect mode="multiple" placeholder={t('console.acl.reviewHint')} />
            </Form.Item>
          ) : null}
        </Form.Item>
      )}
    </>
  );
}

export function OverlayAclPanels({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmAudited } = useConfirm();
  const messages = useApiMessage();
  const loginAcls = useApiData(() => api.get<ListResponse<LoginAcl>>('/api/v1/login-acls/'), []);
  const loginAssetAcls = useApiData(() => api.get<ListResponse<LoginAssetAcl>>('/api/v1/login-asset-acls/'), []);
  const connectMethodAcls = useApiData(() => api.get<ListResponse<ConnectMethodAcl>>('/api/v1/connect-method-acls/'), []);
  const directoryUsers = useApiData(() => fetchAllDirectoryUsers(api), []);
  const nodes = useApiData(() => api.get<ListResponse<AssetNode>>('/api/v1/asset-nodes/'), []);
  const [loginOpen, setLoginOpen] = useState(false);
  const [loginEditing, setLoginEditing] = useState<LoginAcl | null>(null);
  const [assetOpen, setAssetOpen] = useState(false);
  const [assetEditing, setAssetEditing] = useState<LoginAssetAcl | null>(null);
  const [methodOpen, setMethodOpen] = useState(false);
  const [methodEditing, setMethodEditing] = useState<ConnectMethodAcl | null>(null);
  const [loginForm] = Form.useForm();
  const [assetForm] = Form.useForm();
  const [methodForm] = Form.useForm();

  const nodeOptions = useMemo(
    () => (nodes.data?.items ?? []).filter((node) => !node.is_root).map((node) => ({ value: node.id, label: node.name })),
    [nodes.data]
  );

  const confirmDelete = (name: string, onOk: (payload: { reason: string }) => Promise<void>) => {
    void confirmAudited({
      title: t('console.acl.delete'),
      description: name,
      okText: t('common.actions.delete'),
      onConfirm: onOk
    });
  };

  const writeButtons = (onAdd: () => void) =>
    canWrite ? (
      <Button type="primary" onClick={onAdd}>
        {t('console.acl.add')}
      </Button>
    ) : null;

  const loginColumns: ColumnsType<LoginAcl> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    {
      title: t('common.table.user'),
      render: (_: unknown, record: LoginAcl) => loginAclUserLabel(record, directoryUsers.data?.items ?? [])
    },
    { title: t('console.acl.priority'), dataIndex: 'priority', width: 90 },
    { title: t('console.audit.action'), dataIndex: 'action', render: (value: OverlayAction) => actionLabel(value, t) },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: LoginAcl) => (
              <Space>
                <Button
                  type="link"
                  onClick={() => {
                    setLoginEditing(record);
                    loginForm.setFieldsValue(record);
                    setLoginOpen(true);
                  }}
                >
                  {t('common.actions.edit')}
                </Button>
                <Button
                  type="link"
                  danger
                  onClick={() =>
                    confirmDelete(String(record.id), async ({ reason }) => {
                      await api.delete(`/api/v1/login-acls/${record.id}`, reason);
                      messages.success(t('console.settings.deleted'));
                      loginAcls.reload();
                    })
                  }
                >
                  {t('common.actions.delete')}
                </Button>
              </Space>
            )
          }
        ]
      : [])
  ];

  const assetColumns: ColumnsType<LoginAssetAcl> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    { title: t('console.acl.target'), render: (_: unknown, record: LoginAssetAcl) => `${record.resource_type}:${record.resource_id}` },
    { title: 'CIDR', dataIndex: 'ip_cidr', render: (value: string | null) => value || t('console.acl.any') },
    {
      title: t('console.acl.time'),
      render: (_: unknown, record: LoginAssetAcl) =>
        record.time_start && record.time_end ? `${record.time_start}-${record.time_end}` : t('console.acl.allDay')
    },
    { title: t('console.acl.priority'), dataIndex: 'priority', width: 90 },
    { title: t('console.audit.action'), dataIndex: 'action', render: (value: OverlayAction) => actionLabel(value, t) },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: LoginAssetAcl) => (
              <Space>
                <Button
                  type="link"
                  onClick={() => {
                    setAssetEditing(record);
                    assetForm.setFieldsValue({
                      ...record,
                      time_window:
                        record.time_start && record.time_end
                          ? [dayjs(record.time_start, 'HH:mm'), dayjs(record.time_end, 'HH:mm')]
                          : undefined
                    });
                    setAssetOpen(true);
                  }}
                >
                  {t('common.actions.edit')}
                </Button>
                <Button
                  type="link"
                  danger
                  onClick={() =>
                    confirmDelete(String(record.id), async ({ reason }) => {
                      await api.delete(`/api/v1/login-asset-acls/${record.id}`, reason);
                      messages.success(t('console.settings.deleted'));
                      loginAssetAcls.reload();
                    })
                  }
                >
                  {t('common.actions.delete')}
                </Button>
              </Space>
            )
          }
        ]
      : [])
  ];

  const methodColumns: ColumnsType<ConnectMethodAcl> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    { title: t('common.table.protocol'), dataIndex: 'protocol' },
    {
      title: t('console.acl.target'),
      render: (_: unknown, record: ConnectMethodAcl) =>
        record.resource_type && record.resource_id ? `${record.resource_type}:${record.resource_id}` : t('console.acl.all')
    },
    { title: t('console.acl.priority'), dataIndex: 'priority', width: 90 },
    { title: t('console.audit.action'), dataIndex: 'action', render: (value: OverlayAction) => actionLabel(value, t) },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: ConnectMethodAcl) => (
              <Space>
                <Button
                  type="link"
                  onClick={() => {
                    setMethodEditing(record);
                    methodForm.setFieldsValue({
                      ...record,
                      apply_to: record.resource_type || 'all'
                    });
                    setMethodOpen(true);
                  }}
                >
                  {t('common.actions.edit')}
                </Button>
                <Button
                  type="link"
                  danger
                  onClick={() =>
                    confirmDelete(String(record.id), async ({ reason }) => {
                      await api.delete(`/api/v1/connect-method-acls/${record.id}`, reason);
                      messages.success(t('console.settings.deleted'));
                      connectMethodAcls.reload();
                    })
                  }
                >
                  {t('common.actions.delete')}
                </Button>
              </Space>
            )
          }
        ]
      : [])
  ];

  return (
    <>
      <Tabs items={[
        { key: 'login', label: t('console.acl.login'), children: <Card
        title={t('console.acl.login')}
        extra={writeButtons(() => {
          setLoginEditing(null);
          loginForm.resetFields();
          setLoginOpen(true);
        })}
      >
        <Typography.Paragraph type="secondary">
          {t('console.acl.hint')}
        </Typography.Paragraph>
        {loginAcls.loading ? <DataState variant="loading" /> : null}
        {loginAcls.error ? <DataState variant="error" message={loginAcls.error} requestId={loginAcls.requestId} onRetry={loginAcls.reload} /> : null}
        <DataTable rowKey="id" dataSource={loginAcls.data?.items ?? []} columns={loginColumns} />
      </Card> },
        { key: 'asset', label: t('console.acl.asset'), children: <Card
        title={t('console.acl.asset')}
        extra={writeButtons(() => {
          setAssetEditing(null);
          assetForm.resetFields();
          setAssetOpen(true);
        })}
      >
        {loginAssetAcls.loading ? <DataState variant="loading" /> : null}
        {loginAssetAcls.error ? <DataState variant="error" message={loginAssetAcls.error} requestId={loginAssetAcls.requestId} onRetry={loginAssetAcls.reload} /> : null}
        <DataTable rowKey="id" dataSource={loginAssetAcls.data?.items ?? []} columns={assetColumns} />
      </Card> },
        { key: 'method', label: t('console.acl.method'), children: <Card
        title={t('console.acl.method')}
        extra={writeButtons(() => {
          setMethodEditing(null);
          methodForm.resetFields();
          setMethodOpen(true);
        })}
      >
        {connectMethodAcls.loading ? <DataState variant="loading" /> : null}
        {connectMethodAcls.error ? <DataState variant="error" message={connectMethodAcls.error} requestId={connectMethodAcls.requestId} onRetry={connectMethodAcls.reload} /> : null}
        <DataTable rowKey="id" dataSource={connectMethodAcls.data?.items ?? []} columns={methodColumns} />
      </Card> }
      ]} />

      <Modal
        title={loginEditing ? t('console.acl.editLogin') : t('console.acl.addLogin')}
        open={loginOpen}
        onCancel={() => setLoginOpen(false)}
        onOk={() => loginForm.submit()}
        destroyOnHidden
      >
        <Form
          form={loginForm}
          layout="vertical"
          initialValues={{ action: 'reject', priority: 50 }}
          onFinish={async (values) => {
            const payload = {
              name: values.name,
              priority: values.priority,
              action: values.action,
              subject_id: String(values.subject_id),
              reviewer_subject_ids: values.action === 'review' ? values.reviewer_subject_ids || [] : []
            };
            await confirmAudited({ title: t('common.actions.save'), description: t('console.acl.target'),
              onConfirm: async ({ reason }) => {
                if (loginEditing) await api.patch(`/api/v1/login-acls/${loginEditing.id}`, payload, reason);
                else await api.post('/api/v1/login-acls/', payload, reason);
                setLoginOpen(false);
                messages.success(t('console.settings.saved'));
                loginAcls.reload();
              }
            });
          }}
        >
          <Form.Item label={t('common.table.name')} name="name">
            <Input />
          </Form.Item>
          <Form.Item label={t('common.table.user')} name="subject_id" rules={[{ required: true, message: t('common.form.user') }]}>
            <UserSelect />
          </Form.Item>
          <AclActionFields allowReview />
        </Form>
      </Modal>

      <Modal
        title={assetEditing ? t('console.acl.editAsset') : t('console.acl.addAsset')}
        open={assetOpen}
        onCancel={() => setAssetOpen(false)}
        onOk={() => assetForm.submit()}
        destroyOnHidden
      >
        <Form
          form={assetForm}
          layout="vertical"
          initialValues={{ action: 'reject', priority: 50, resource_type: 'asset' }}
          onFinish={async (values) => {
            const window = values.time_window as [Dayjs, Dayjs] | undefined;
            const payload = {
              name: values.name,
              priority: values.priority,
              action: values.action,
              resource_type: values.resource_type,
              resource_id: values.resource_id,
              ip_cidr: values.ip_cidr || null,
              time_start: window?.[0]?.format('HH:mm') ?? null,
              time_end: window?.[1]?.format('HH:mm') ?? null,
              reviewer_subject_ids: values.action === 'review' ? values.reviewer_subject_ids || [] : []
            };
            if (payload.time_start && payload.time_end && payload.time_start > payload.time_end) {
              messages.error(t('console.acl.midnight'));
              return;
            }
            await confirmAudited({ title: t('common.actions.save'), description: t('console.acl.target'),
              onConfirm: async ({ reason }) => {
                if (assetEditing) await api.patch(`/api/v1/login-asset-acls/${assetEditing.id}`, payload, reason);
                else await api.post('/api/v1/login-asset-acls/', payload, reason);
                setAssetOpen(false);
                messages.success(t('console.settings.saved'));
                loginAssetAcls.reload();
              }
            });
          }}
        >
          <Form.Item label={t('common.table.name')} name="name">
            <Input />
          </Form.Item>
          <Form.Item label={t('console.acl.type')} name="resource_type" rules={[{ required: true }]}>
            <Select options={[{ value: 'node', label: t('console.acl.node') }, { value: 'asset', label: t('common.table.asset') }]} />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.resource_type !== next.resource_type}>
            {({ getFieldValue }) => (
              <Form.Item label={t('console.acl.target')} name="resource_id" rules={[{ required: true, message: t('console.acl.select') }]}>
                {getFieldValue('resource_type') === 'node'
                    ? <Select options={nodeOptions} showSearch optionFilterProp="label" />
                    : <AssetSelect<string> stringIds />}
              </Form.Item>
            )}
          </Form.Item>
          <Form.Item label={t('console.acl.cidr')} name="ip_cidr">
            <Input placeholder={t('console.acl.example')} />
          </Form.Item>
          <Form.Item label={t('console.acl.daily')} name="time_window">
            <TimePicker.RangePicker format="HH:mm" />
          </Form.Item>
          <AclActionFields allowReview />
        </Form>
      </Modal>

      <Modal
        title={methodEditing ? t('console.acl.editMethod') : t('console.acl.addMethod')}
        open={methodOpen}
        onCancel={() => setMethodOpen(false)}
        onOk={() => methodForm.submit()}
        destroyOnHidden
      >
        <Form
          form={methodForm}
          layout="vertical"
          initialValues={{ action: 'reject', priority: 50, apply_to: 'all', protocol: 'ssh' }}
          onFinish={async (values) => {
            const applyTo = values.apply_to as string;
            const payload = {
              name: values.name,
              priority: values.priority,
              action: values.action,
              protocol: values.protocol,
              resource_type: applyTo === 'all' ? null : applyTo,
              resource_id: applyTo === 'all' ? null : values.resource_id
            };
            await confirmAudited({ title: t('common.actions.save'), description: t('console.acl.target'),
              onConfirm: async ({ reason }) => {
                if (methodEditing) await api.patch(`/api/v1/connect-method-acls/${methodEditing.id}`, payload, reason);
                else await api.post('/api/v1/connect-method-acls/', payload, reason);
                setMethodOpen(false);
                messages.success(t('console.settings.saved'));
                connectMethodAcls.reload();
              }
            });
          }}
        >
          <Form.Item label={t('common.table.name')} name="name">
            <Input />
          </Form.Item>
          <Form.Item label={t('common.table.protocol')} name="protocol" rules={[{ required: true }]}>
            <Select options={PROTOCOL_OPTIONS} />
          </Form.Item>
          <Form.Item label={t('console.acl.target')} name="apply_to" rules={[{ required: true }]}>
            <Select
              options={[
                { value: 'all', label: t('console.acl.all') },
                { value: 'node', label: t('console.acl.node') },
                { value: 'asset', label: t('common.table.asset') }
              ]}
            />
          </Form.Item>
          <Form.Item noStyle shouldUpdate={(prev, next) => prev.apply_to !== next.apply_to}>
            {({ getFieldValue }) =>
              getFieldValue('apply_to') === 'all' ? null : (
                <Form.Item label={t('console.acl.targetHint')} name="resource_id" rules={[{ required: true }]}>
                  {getFieldValue('apply_to') === 'node'
                    ? <Select options={nodeOptions} showSearch optionFilterProp="label" />
                    : <AssetSelect<string> stringIds />}
                </Form.Item>
              )
            }
          </Form.Item>
          <AclActionFields />
        </Form>
      </Modal>
    </>
  );
}
