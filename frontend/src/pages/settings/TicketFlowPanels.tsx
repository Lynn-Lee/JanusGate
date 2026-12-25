import { DataState, DataTable, DetailDrawer } from '../../ui';
import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Card, Form, Input, Select, Space, Switch, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { UserSelect } from '../../components/UserSelect';
import { useApiData, useApiMessage } from '../pageUtils';
import type { ListResponse, TicketFlow } from '../types';

export function TicketFlowPanels({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmAudited } = useConfirm();
  const messages = useApiMessage();
  const flows = useApiData(() => api.get<ListResponse<TicketFlow>>('/api/v1/workflows/ticket-flows'), []);
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<TicketFlow | null>(null);
  const [form] = Form.useForm<{
    name: string;
    flow_type: string;
    enabled: boolean;
    levels: Array<{ approver_user_ids: string[] }>;
  }>();

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({
      name: '',
      flow_type: 'asset_grant',
      enabled: false,
      levels: [{ approver_user_ids: [] }]
    });
    setOpen(true);
  };

  const openEdit = (row: TicketFlow) => {
    setEditing(row);
    form.setFieldsValue({
      name: row.name,
      flow_type: row.flow_type || 'asset_grant',
      enabled: row.enabled,
      levels: (row.levels ?? []).map((level) => ({
        approver_user_ids: level.approver_user_ids ?? []
      }))
    });
    setOpen(true);
  };

  const confirmDelete = (row: TicketFlow) => {
    void confirmAudited({
      title: t('console.flows.delete'),
      description: row.name,
      okText: t('common.actions.delete'),
      onConfirm: async ({ reason }) => {
        await api.delete(`/api/v1/workflows/ticket-flows/${row.id}`, reason);
        messages.success(t('console.settings.deleted'));
        flows.reload();
      }
    });
  };

  const flowTypeLabel = (flowType: string) => {
    if (flowType === 'command_review') return t('workspace.requests.commandReview');
    if (flowType === 'login_request') return t('workspace.requests.login');
    if (flowType === 'asset_login_review') return t('workspace.requests.assetLogin');
    return t('workspace.requests.assetGrant');
  };

  const columns: ColumnsType<TicketFlow> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    {
      title: t('common.table.type'),
      dataIndex: 'flow_type',
      render: (flowType: string) => flowTypeLabel(flowType)
    },
    { title: t('console.flows.levels'), dataIndex: 'level_count', render: (count: number) => t('console.flows.levelCount', { count }) },
    {
      title: t('common.table.status'),
      dataIndex: 'enabled',
      render: (enabled: boolean) => (<StatusBadge status={enabled ? 'on' : 'off'} />)
    },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: TicketFlow) => (
              <Space>
                <Button type="link" onClick={() => openEdit(record)}>
                  {t('common.actions.edit')}
                </Button>
                <Button type="link" danger onClick={() => confirmDelete(record)}>
                  {t('common.actions.delete')}
                </Button>
              </Space>
            )
          } as ColumnsType<TicketFlow>[number]
        ]
      : [])
  ];

  const items = flows.data?.items ?? [];

  const saveFlow = async (values: {
    name: string;
    flow_type: string;
    enabled: boolean;
    levels: Array<{ approver_user_ids: string[] }>;
  }) => {
    const levels = (values.levels ?? [])
      .map((level) => ({
        approver_user_ids: (level.approver_user_ids ?? []).map(String).filter(Boolean)
      }))
      .filter((level) => level.approver_user_ids.length > 0);
    if (
      levels.length < 1 ||
      levels.length > 3 ||
      levels.some((level) => level.approver_user_ids.length < 1 || level.approver_user_ids.length > 3)
    ) {
      messages.error(t('console.flows.invalid'));
      return;
    }
    const flowType = editing?.flow_type || values.flow_type || 'asset_grant';
    const enabledOther = items.find(
      (item) => item.enabled && item.id !== editing?.id && (item.flow_type || 'asset_grant') === flowType
    );
    const payload = {
      name: values.name.trim(),
      enabled: Boolean(values.enabled),
      levels,
      ...(editing ? {} : { flow_type: flowType })
    };
    const doSave = async ({ reason }: { reason: string }) => {
      if (editing) {
        await api.patch(`/api/v1/workflows/ticket-flows/${editing.id}`, {
          name: payload.name,
          enabled: payload.enabled,
          levels: payload.levels
        }, reason);
      } else {
        await api.post('/api/v1/workflows/ticket-flows', payload, reason);
      }
      setOpen(false);
      messages.success(t('console.settings.saved'));
      flows.reload();
    };
    if (editing?.enabled && !payload.enabled) {
      void confirmAudited({ title: t('console.flows.disable'), description: editing.name, onConfirm: doSave });
      return;
    }
    if (payload.enabled && enabledOther) {
      void confirmAudited({
        title: t('console.flows.impact'),
        okText: t('console.flows.continue'),
        description: enabledOther.name,
        onConfirm: doSave
      });
      return;
    }
    await confirmAudited({ title: t('common.actions.save'), description: payload.name, onConfirm: doSave });
  };

  return (
    <>
      <Card
        title={t('console.flows.title')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.flows.create')}
            </Button>
          ) : null
        }
      >
        {flows.loading ? <DataState variant="loading" /> : null}
        {flows.error ? <DataState variant="error" message={flows.error} requestId={flows.requestId} onRetry={flows.reload} /> : null}
        {!flows.loading && !flows.error && items.length === 0 ? (
          <DataState variant="empty" title={t('console.flows.none')} action={canWrite ? (
              <Button type="primary" onClick={openCreate}>
                {t('console.flows.create')}
              </Button>
            ) : null} />
        ) : null}
        {!flows.loading && !flows.error && items.length > 0 ? (
          <DataTable rowKey="id" dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <DetailDrawer
        title={editing ? t('console.flows.edit') : t('console.flows.create')}
        open={open}
        onClose={() => setOpen(false)}
        footer={<Button type="primary" onClick={form.submit}>{t('common.actions.save')}</Button>}
        destroyOnHidden
        width={640}
      >
        <Form form={form} layout="vertical" onFinish={(values) => void saveFlow(values)}>
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          <Form.Item
            label={t('common.table.type')}
            name="flow_type"
            rules={[{ required: true, message: t('console.flows.type') }]}
            initialValue="asset_grant"
          >
            <Select
              disabled={Boolean(editing)}
              options={[
                { value: 'asset_grant', label: t('workspace.requests.assetGrant') },
                { value: 'command_review', label: t('workspace.requests.commandReview') },
                { value: 'login_request', label: t('workspace.requests.login') },
                { value: 'asset_login_review', label: t('workspace.requests.assetLogin') }
              ]}
            />
          </Form.Item>
          <Form.Item label={t('console.jobs.enabled')} name="enabled" valuePropName="checked">
            <Switch />
          </Form.Item>
          <Typography.Paragraph type="secondary" className="jg-flush">
            {t('console.flows.hint')}
          </Typography.Paragraph>
          <Form.List name="levels">
            {(fields, { add, remove }) => (
              <>
                {fields.map(({ key, ...field }, index) => (
                  <Space key={key} align="baseline" className="jg-row jg-block">
                    <Form.Item
                      {...field}
                      label={t('console.flows.approvers', { level: index + 1 })}
                      name={[field.name, 'approver_user_ids']}
                      rules={[{ required: true, message: t('console.flows.required') }]}
                    >
                      <UserSelect mode="multiple" maxCount={3} placeholder={t('console.flows.users')} />
                    </Form.Item>
                    {fields.length > 1 ? (
                      <Button type="link" danger onClick={() => remove(field.name)}>
                        {t('console.flows.remove')}
                      </Button>
                    ) : null}
                  </Space>
                ))}
                {fields.length < 3 ? (
                  <Button type="dashed" onClick={() => add({ approver_user_ids: [] })} block>
                    {t('console.flows.add')}
                  </Button>
                ) : null}
              </>
            )}
          </Form.List>
        </Form>
      </DetailDrawer>
    </>
  );
}
