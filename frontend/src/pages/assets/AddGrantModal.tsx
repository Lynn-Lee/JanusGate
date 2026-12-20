import { useI18n } from '../../i18n';
import { DatePicker, Form, Input, Modal, Select } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { UserSelect } from '../../components/UserSelect';
import { useApiData, useApiMessage } from '../pageUtils';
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
  const { t } = useI18n();
  const { api } = useAuth();
  const notify = useApiMessage();
  const [form] = Form.useForm();
  const allGroups = useApiData(() => api.get<ListResponse<UserGroup>>('/api/v1/user-groups/'), []);
  const enabledOptions = (allGroups.data?.items ?? [])
    .filter((group) => group.enabled)
    .map((group) => ({
      value: group.id,
      label: t('console.assets.groupName', { name: group.name })
    }));

  return (
    <Modal
      title={t('console.assets.addGrant')}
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
            notify.error(error);
          }
        }}
      >
        <Form.Item name="subject_type" label={t('console.audit.subject')} initialValue="user">
          <Select options={[{ value: 'user', label: t('common.table.user') }, { value: 'user_group', label: t('console.assets.group') }]} />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(prev, next) => prev.subject_type !== next.subject_type}>
          {({ getFieldValue }) =>
            getFieldValue('subject_type') === 'user_group' ? (
              <Form.Item name="subject_id" label={t('console.assets.group')} rules={[{ required: true, message: t('console.assets.selectGroup') }]}>
                <Select
                  showSearch
                  optionFilterProp="label"
                  placeholder={t('console.assets.enabledGroups')}
                  options={enabledOptions}
                  loading={allGroups.loading}
                />
              </Form.Item>
            ) : (
              <Form.Item name="subject_id" label={t('common.table.user')} rules={[{ required: true, message: t('common.form.user') }]}>
                <UserSelect />
              </Form.Item>
            )
          }
        </Form.Item>
        <Form.Item name="expires_at" label={t('console.assets.expires')}>
          <DatePicker showTime placeholder={t('console.assets.permanent')} style={{ width: '100%' }} />
        </Form.Item>
        <Form.Item name="from_ticket" label={t('console.assets.ticket')}>
          <Input placeholder={t('console.assets.optional')} />
        </Form.Item>
      </Form>
    </Modal>
  );
}
