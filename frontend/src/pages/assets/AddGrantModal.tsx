import { DatePicker, Form, Input, Modal, Select } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { UserSelect } from '../../components/UserSelect';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';
import type { ListResponse, UserGroup } from '../types';

export function AddGrantModal({
  open,
  nodeId,
  assetId,
  onClose,
  onDone
}: {
  open: boolean;
  nodeId: string;
  assetId: number | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const { api } = useAuth();
  const notify = useApiMessage();
  const [form] = Form.useForm();
  const allGroups = useApiData(() => api.get<ListResponse<UserGroup>>('/api/v1/user-groups/'), []);
  const enabledOptions = (allGroups.data?.items ?? [])
    .filter((group) => group.enabled)
    .map((group) => ({
      value: group.id,
      label: `组 ${group.name}`
    }));

  return (
    <Modal
      title="谁能连接"
      open={open}
      onCancel={onClose}
      onOk={() => {
        form.submit();
      }}
    >
      <Form
        form={form}
        layout="vertical"
        onFinish={async (values: {
          subject_id: string;
          subject_type: 'user' | 'user_group';
          expires_at?: { toISOString?: () => string };
          from_ticket?: string;
        }) => {
          const body = {
            subject_id: String(values.subject_id),
            subject_type: values.subject_type,
            expires_at: values.expires_at?.toISOString?.() ?? null,
            from_ticket: values.from_ticket?.trim() || null
          };
          try {
            if (assetId != null) {
              await api.post(`/api/v1/asset-permissions/by-asset/${assetId}`, body);
            } else {
              await api.post(`/api/v1/asset-nodes/${nodeId}/permissions`, body);
            }
            form.resetFields();
            onDone();
          } catch (error) {
            notify.error(getErrorMessage(error));
          }
        }}
      >
        <Form.Item name="subject_type" label="主体" initialValue="user">
          <Select options={[{ value: 'user', label: '用户' }, { value: 'user_group', label: '用户组' }]} />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(prev, next) => prev.subject_type !== next.subject_type}>
          {({ getFieldValue }) =>
            getFieldValue('subject_type') === 'user_group' ? (
              <Form.Item name="subject_id" label="用户组" rules={[{ required: true, message: '请选择用户组' }]}>
                <Select
                  showSearch
                  optionFilterProp="label"
                  placeholder="只列启用组"
                  options={enabledOptions}
                  loading={allGroups.loading}
                />
              </Form.Item>
            ) : (
              <Form.Item name="subject_id" label="用户" rules={[{ required: true, message: '请选择用户' }]}>
                <UserSelect />
              </Form.Item>
            )
          }
        </Form.Item>
        <Form.Item name="expires_at" label="到期">
          <DatePicker showTime placeholder="长期" style={{ width: '100%' }} />
        </Form.Item>
        <Form.Item name="from_ticket" label="来源工单">
          <Input placeholder="可选，例如 ticket-64" />
        </Form.Item>
      </Form>
    </Modal>
  );
}