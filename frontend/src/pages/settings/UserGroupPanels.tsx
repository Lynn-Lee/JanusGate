import { StatusBadge } from '../../ui';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Card, Empty, Form, Input, Modal, Select, Space, Switch, Table, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { UserSelect } from '../../components/UserSelect';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';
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
  const { api } = useAuth();
  const { confirmLocal } = useConfirm();
  const messages = useApiMessage();
  const groups = useApiData(() => api.get<ListResponse<UserGroup>>('/api/v1/user-groups/'), []);
  const roles = useApiData(() => api.get<ListResponse<RoleOption>>('/api/v1/roles/'), []);
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<UserGroup | null>(null);
  const [form] = Form.useForm<FormValues>();

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ name: '', enabled: true, member_ids: [], role_ids: [] });
    setOpen(true);
  };

  const openEdit = (group: UserGroup) => {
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
      title: '确定删除这个用户组？该组上的资产授权将移除；成员账号保留。',
      description: group.name,
      okText: '删除',
      onConfirm: async () => {
        await api.delete(`/api/v1/user-groups/${group.id}`);
        messages.success('已删除');
        groups.reload();
      }
    });
  };

  const roleSummary = (group: UserGroup): string => {
    if (!group.roles?.length) {
      return '未绑角色';
    }
    return group.roles.map((role) => role.display_name || role.name).join('、');
  };

  const columns: ColumnsType<UserGroup> = [
    { title: '名称', dataIndex: 'name' },
    {
      title: '成员',
      dataIndex: 'member_count',
      render: (count: number) => `${count}`
    },
    {
      title: '角色',
      render: (_: unknown, record: UserGroup) => roleSummary(record)
    },
    {
      title: '状态',
      dataIndex: 'enabled',
      render: (enabled: boolean) =>
        <StatusBadge status={enabled ? 'on' : 'off'} />
    },
    ...(canWrite
      ? [
          {
            title: '操作',
            render: (_: unknown, record: UserGroup) => (
              <Space>
                <Button type="link" onClick={() => openEdit(record)}>
                  编辑
                </Button>
                <Button type="link" danger onClick={() => confirmDelete(record)}>
                  删除
                </Button>
              </Space>
            )
          } as ColumnsType<UserGroup>[number]
        ]
      : [])
  ];

  const items = groups.data?.items ?? [];

  return (
    <>
      <Card
        title="用户组"
        extra={
          canWrite ? (
            <Button type="primary" onClick={openCreate}>
              创建用户组
            </Button>
          ) : null
        }
      >
        <Typography.Paragraph type="secondary" style={{ marginTop: 0 }}>
          组内用户经由组获得绑定角色与资产授权；停用后授权保留但立即无效。
        </Typography.Paragraph>
        {groups.loading ? <LoadingState /> : null}
        {groups.error ? <ErrorState message={groups.error} requestId={groups.requestId} onRetry={groups.reload} /> : null}
        {!groups.loading && !groups.error && items.length === 0 ? (
          <Empty description="还没有用户组">
            {canWrite ? (
              <Button type="primary" onClick={openCreate}>
                创建用户组
              </Button>
            ) : null}
          </Empty>
        ) : null}
        {!groups.loading && !groups.error && items.length > 0 ? (
          <Table rowKey="id" pagination={false} dataSource={items} columns={columns} />
        ) : null}
      </Card>

      <Modal
        title={editing ? '编辑用户组' : '创建用户组'}
        open={open}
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
              if (editing) {
                await api.patch(`/api/v1/user-groups/${editing.id}`, payload);
              } else {
                await api.post('/api/v1/user-groups/', payload);
              }
              setOpen(false);
              messages.success('已保存');
              groups.reload();
            };
            if (editing && ((editing.enabled && !payload.enabled) ||
              editing.member_ids?.some(id => !payload.member_ids.includes(Number(id))) ||
              editing.role_ids?.some(id => !payload.role_ids.includes(id)))) {
              void confirmLocal({ title: '变更用户组权限', description: editing.name,
                impacts: ['停用用户组、移除成员或角色后，相应权限将立即失效。'], onConfirm: save });
              return;
            }
            try {
              await save();
            } catch (error) {
              messages.error(getErrorMessage(error));
            }
          }}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="用户组名称" />
          </Form.Item>
          <Form.Item label="启用" name="enabled" valuePropName="checked" initialValue={true}>
            <Switch checkedChildren="启用" unCheckedChildren="停用" />
          </Form.Item>
          <Form.Item label="成员" name="member_ids">
            <UserSelect mode="multiple" placeholder="可空，多选成员" />
          </Form.Item>
          <Form.Item
            label="角色"
            name="role_ids"
            extra="组内用户经由组获得这些角色"
          >
            <Select
              mode="multiple"
              allowClear
              placeholder="可空，多选角色"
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
