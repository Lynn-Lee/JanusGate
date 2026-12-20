import { useI18n } from '../../i18n';
import { StatusBadge, RowActions, DataTable, DataState, EntityRef } from '../../ui';
import type { ApiError } from '../../api/client';
import { errorText } from '../../i18n/errors';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Card, Form, Input, Modal, Select, Switch, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { UserSelect } from '../../components/UserSelect';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiMessage } from '../pageUtils';
import type { ListResponse, UserGroup } from '../types';

type RoleOption = {
  id: string;
  name: string;
  display_name: string;
};

type FormValues = {
  name: string;
  enabled: boolean;
  member_ids: string[];
  role_ids: string[];
};

export function UserGroupPanels({ canWrite }: { canWrite: boolean }) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const { confirmLocal } = useConfirm();
  const messages = useApiMessage();
  const groups = useApiData(() => api.get<ListResponse<UserGroup>>('/api/v1/user-groups/'), []);
  const roles = useApiData(() => api.get<ListResponse<RoleOption>>('/api/v1/roles/'), []);
  const [open, setOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<ApiError>();
  const [editing, setEditing] = useState<UserGroup | null>(null);
  const [form] = Form.useForm<FormValues>();

  const openCreate = () => {
    setFailure(undefined);
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ name: '', enabled: true, member_ids: [], role_ids: [] });
    setOpen(true);
  };

  const openEdit = (group: UserGroup) => {
    setFailure(undefined);
    setEditing(group);
    form.setFieldsValue({
      name: group.name,
      enabled: group.enabled,
      member_ids: (group.member_ids ?? []).map(String),
      role_ids: group.role_ids ?? []
    });
    setOpen(true);
  };

  const confirmDelete = (group: UserGroup) => {
    void confirmLocal({
      title: t('console.users.deleteGroup'),
      description: group.name,
      okText: t('common.actions.delete'),
      onConfirm: async () => {
        await api.delete(`/api/v1/user-groups/${group.id}`);
        messages.success(t('console.settings.deleted'));
        groups.reload();
      }
    });
  };

  const roleSummary = (group: UserGroup): string => {
    if (!group.roles?.length) {
      return t('console.users.noRole');
    }
    return group.roles.map((role) => role.display_name || role.name).join(t('common.table.separator'));
  };

  const columns: ColumnsType<UserGroup> = [
    { title: t('common.table.name'), render: (_, g) => <EntityRef kind="user_group" id={g.id} name={g.name} /> },
    {
      title: t('console.users.members'),
      dataIndex: 'member_count',
      render: (count: number) => `${count}`
    },
    {
      title: t('console.users.role'),
      render: (_: unknown, record: UserGroup) => roleSummary(record)
    },
    {
      title: t('common.table.status'),
      dataIndex: 'enabled',
      render: (enabled: boolean) =>
        <StatusBadge status={enabled ? 'on' : 'off'} />
    },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'), fixed: 'right',
            render: (_: unknown, record: UserGroup) => (
              <RowActions actions={[
                { label: t('common.actions.edit'), onClick: () => openEdit(record) },
                { label: t('common.actions.delete'), danger: true, onClick: () => confirmDelete(record) }
              ]} />
            )
          } as ColumnsType<UserGroup>[number]
        ]
      : [])
  ];

  const items = groups.data?.items ?? [];

  return (
    <>
      <Card
        title={t('console.assets.group')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.users.createGroup')}
            </Button>
          ) : null
        }
      >
        <Typography.Paragraph type="secondary" style={{ marginTop: 0 }}>
          {t('console.users.groupHint')}
        </Typography.Paragraph>
        {groups.loading && !groups.data ? <LoadingState /> : null}
        {groups.error ? <ErrorState message={groups.error} requestId={groups.requestId} onRetry={groups.reload} /> : null}
        {!groups.loading && !groups.error && items.length === 0 ? (
          <DataState variant="empty" title={t('console.users.noGroups')}
            action={canWrite && <Button onClick={openCreate}>{t('console.users.createGroup')}</Button>} />
        ) : null}
        {!groups.error && items.length > 0 ? (
          <DataTable rowKey="id" onRefresh={groups.reload} loading={groups.loading} dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <Modal
        title={editing ? t('console.users.editGroup') : t('console.users.createGroup')}
        open={open}
        keyboard={!saving}
        maskClosable={!saving}
        closable={!saving}
        confirmLoading={saving}
        cancelButtonProps={{ disabled: saving }}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
        width={560}
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={async (values) => {
            const payload = {
              name: values.name.trim(),
              enabled: values.enabled !== false,
              member_ids: (values.member_ids ?? []).map((id) => Number(id)),
              role_ids: values.role_ids ?? []
            };
            const save = async () => {
              setSaving(true);
              try {
                if (editing) await api.patch(`/api/v1/user-groups/${editing.id}`, payload);
                else await api.post('/api/v1/user-groups/', payload);
              } finally {
                setSaving(false);
              }
              setOpen(false);
              messages.success(t('console.settings.saved'));
              groups.reload();
            };
            if (editing && ((editing.enabled && !payload.enabled) ||
              editing.member_ids?.some(id => !payload.member_ids.includes(Number(id))) ||
              editing.role_ids?.some(id => !payload.role_ids.includes(id)))) {
              void confirmLocal({ title: t('console.users.changeGroup'), description: editing.name,
                impacts: [t('console.users.impact')], onConfirm: save });
              return;
            }
            try {
              await save();
            } catch (error) {
              setFailure(error as ApiError);
            }
          }}
        >
          {failure && <DataState variant="error" message={errorText(failure, locale)} requestId={failure.requestId} />}
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, whitespace: true, message: t('common.form.name') }]}>
            <Input maxLength={100} placeholder={t('console.users.groupName')} />
          </Form.Item>
          <Form.Item label={t('console.jobs.enabled')} name="enabled" valuePropName="checked" initialValue={true}>
            <Switch checkedChildren={t('console.jobs.enabled')} unCheckedChildren={t('console.jobs.disabled')} />
          </Form.Item>
          <Form.Item label={t('console.users.members')} name="member_ids">
            <UserSelect mode="multiple" placeholder={t('console.users.selectMembers')} />
          </Form.Item>
          <Form.Item
            label={t('console.users.role')}
            name="role_ids"
            extra={t('console.users.roleHint')}
          >
            <Select
              mode="multiple"
              allowClear
              placeholder={t('console.users.selectRoles')}
              options={(roles.data?.items ?? []).map((role) => ({
                value: role.id,
                label: role.display_name || role.name
              }))}
            />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}
