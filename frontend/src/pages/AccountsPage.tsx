import { translator, useI18n } from '../i18n';
import { useConfirm } from '../hooks/useConfirm';
import { DataTable, PageHeader, RowActions, StatusBadge, TimeText } from '../ui';
import { Button, Card, Form, Input, InputNumber, Modal, Select, Switch, Tag } from 'antd';
import { EditOutlined, KeyOutlined, PlusOutlined } from '@ant-design/icons';
import { useEffect, useMemo, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { useApiData, useApiMessage } from './pageUtils';
import type { Account, AccountBackup, AccountTemplate, AutomationJobRun, CredentialRotation, ListResponse } from './types';

const TOKEN_TTL_DEFAULT = 900;
const TOKEN_TTL_MIN = 60;
const TOKEN_TTL_MAX = 3600;

function isK8sProtocol(protocol: string): boolean {
  const value = protocol.toLowerCase();
  return value === 'k8s' || value === 'kubernetes';
}

function isSshProtocol(protocol: string): boolean {
  return protocol.toLowerCase() === 'ssh';
}

function isKeyTypeSshAccount(account: Account): boolean {
  if (!isSshProtocol(account.protocol)) return false;
  // 口令账号隐藏「推送」；未标注时按 key-type 展示（worker 仍 fail-closed）
  return (account.credential_type || 'private_key').toLowerCase() !== 'password';
}

type AccountEditValues = {
  secret_id: string;
  status: string;
  rotation_policy: string;
  use_token_request: boolean;
  token_ttl_seconds?: number | null;
};

type AccountCreateValues = {
  asset_id: number;
  username: string;
  protocol: string;
  secret_id: string;
  template_id?: number | null;
};

export function AccountsPage() {
  const { api } = useAuth();
  const { confirm, confirmLocal } = useConfirm();
  const { t } = useI18n();
  const toast = useApiMessage();
  const [selectedAccountId, setSelectedAccountId] = useState<number | null>(null);
  const [editOpen, setEditOpen] = useState(false);
  const [createOpen, setCreateOpen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [creating, setCreating] = useState(false);
  const [verifyingIds, setVerifyingIds] = useState<Set<number>>(new Set());
  const [pushingIds, setPushingIds] = useState<Set<number>>(new Set());
  const [gatewayVerifyingIds, setGatewayVerifyingIds] = useState<Set<number>>(new Set());
  const [backingUpIds, setBackingUpIds] = useState<Set<number>>(new Set());
  const [editForm] = Form.useForm<AccountEditValues>();
  const [createForm] = Form.useForm<AccountCreateValues>();
  const useTokenRequest = Form.useWatch('use_token_request', editForm);
  const accounts = useApiData(() => api.get<ListResponse<Account>>('/api/v1/accounts/'), []);
  const templates = useApiData(() => api.get<ListResponse<AccountTemplate>>('/api/v1/account-templates/'), []);
  const runs = useApiData(() => api.get<ListResponse<AutomationJobRun>>('/api/v1/automation/jobs/runs'), []);
  const rotations = useApiData(
    () =>
      selectedAccountId
        ? api.get<ListResponse<CredentialRotation>>(`/api/v1/accounts/${selectedAccountId}/rotations`)
        : Promise.resolve({ items: [], total: 0 }),
    [selectedAccountId]
  );
  const backups = useApiData(
    () =>
      selectedAccountId
        ? api.get<ListResponse<AccountBackup>>(`/api/v1/accounts/${selectedAccountId}/backups`)
        : Promise.resolve({ items: [], total: 0 }),
    [selectedAccountId]
  );

  const selectedAccount = useMemo(
    () => accounts.data?.items.find((item) => item.id === selectedAccountId) ?? null,
    [accounts.data, selectedAccountId]
  );

  const verifyRuns = useMemo(
    () => (runs.data?.items ?? []).filter((run) => run.job_type === 'account.verify'),
    [runs.data]
  );

  const pushRuns = useMemo(
    () => (runs.data?.items ?? []).filter((run) => run.job_type === 'account.push'),
    [runs.data]
  );

  useEffect(() => {
    if (!selectedAccountId && accounts.data?.items[0]) {
      setSelectedAccountId(accounts.data.items[0].id);
    }
  }, [accounts.data, selectedAccountId]);

  const scheduleRotation = () => {
    if (!selectedAccount) return;
    void confirm({
      title: t('console.accounts.rotate'), severity: 'danger', reasonMode: 'required',
      description: t('console.accounts.rotateImpact', { name: selectedAccount.username }),
      impacts: [String(selectedAccount.id)],
      onConfirm: async ({ reason }) => {
        await api.post<CredentialRotation>(`/api/v1/accounts/${selectedAccount.id}/rotations`, { reason });
        toast.success(t('console.accounts.scheduled'));
        rotations.reload();
      }
    });
  };

  const triggerVerify = async (account: Account) => {
    if (!isSshProtocol(account.protocol)) return;
    setVerifyingIds((prev) => new Set(prev).add(account.id));
    try {
      await api.post(`/api/v1/accounts/${account.id}/verify`, {});
      toast.success(t('console.accounts.verifying'));
      accounts.reload();
      runs.reload();
    } catch (error) {
      toast.error(error);
    } finally {
      setVerifyingIds((prev) => {
        const next = new Set(prev);
        next.delete(account.id);
        return next;
      });
    }
  };

  const confirmAndPush = (account: Account) => {
    if (!isKeyTypeSshAccount(account)) return;
    void confirm({
      title: t('console.accounts.pushKey'),
      description: t('console.accounts.pushImpact'),
      okText: t('console.accounts.push'),
      cancelText: t('common.actions.cancel'),
      onConfirm: () => triggerPush(account)
    });
  };

  const confirmAndVerifyGateway = (account: Account) => {
    if (!isSshProtocol(account.protocol)) return;
    void confirm({
      title: t('console.accounts.gatewayAccount'),
      description: t('console.accounts.gatewayImpact'),
      okText: t('console.accounts.verify'),
      cancelText: t('common.actions.cancel'),
      onConfirm: () => triggerGatewayVerify(account)
    });
  };

  const triggerGatewayVerify = async (account: Account) => {
    if (!isSshProtocol(account.protocol)) return;
    setGatewayVerifyingIds((prev) => new Set(prev).add(account.id));
    try {
      await api.post(`/api/v1/accounts/${account.id}/verify-gateway`, {});
      toast.success(t('console.accounts.gatewayStarted'));
      accounts.reload();
      runs.reload();
    } finally {
      setGatewayVerifyingIds((prev) => {
        const next = new Set(prev);
        next.delete(account.id);
        return next;
      });
    }
  };

  const confirmAndBackup = (account: Account) => {
    void confirm({
      title: t('console.accounts.backupAccount'),
      description: t('console.accounts.backupImpact'),
      okText: t('console.accounts.backup'),
      cancelText: t('common.actions.cancel'),
      onConfirm: () => triggerBackup(account)
    });
  };

  const triggerBackup = async (account: Account) => {
    setBackingUpIds((prev) => new Set(prev).add(account.id));
    try {
      await api.post(`/api/v1/accounts/${account.id}/backups`, {});
      toast.success(t('console.accounts.backupStarted'));
      backups.reload();
      runs.reload();
    } finally {
      setBackingUpIds((prev) => {
        const next = new Set(prev);
        next.delete(account.id);
        return next;
      });
    }
  };

  const triggerPush = async (account: Account) => {
    if (!isKeyTypeSshAccount(account)) return;
    setPushingIds((prev) => new Set(prev).add(account.id));
    try {
      await api.post(`/api/v1/accounts/${account.id}/push`, {});
      toast.success(t('console.accounts.pushed'));
      accounts.reload();
      runs.reload();
    } catch (error) {
      const blocked = error instanceof Error && error.message.includes(translator('zh-CN')('console.accounts.cannotPush'));
      throw new Error(t(blocked ? 'console.accounts.cannotPush' : 'console.accounts.pushFailed'));
    } finally {
      setPushingIds((prev) => {
        const next = new Set(prev);
        next.delete(account.id);
        return next;
      });
    }
  };

  const openEdit = () => {
    if (!selectedAccount) return;
    editForm.setFieldsValue({
      secret_id: selectedAccount.secret_id,
      status: selectedAccount.status,
      rotation_policy: selectedAccount.rotation_policy,
      use_token_request: Boolean(selectedAccount.use_token_request),
      token_ttl_seconds: selectedAccount.token_ttl_seconds ?? TOKEN_TTL_DEFAULT
    });
    setEditOpen(true);
  };

  const openCreate = () => {
    createForm.resetFields();
    createForm.setFieldsValue({
      asset_id: undefined as unknown as number,
      username: '',
      protocol: 'ssh',
      secret_id: '',
      template_id: null
    });
    setCreateOpen(true);
  };

  const onTemplateSelect = (templateId: number | null | undefined) => {
    if (!templateId) return;
    const template = templates.data?.items.find((item) => item.id === templateId);
    if (template) {
      createForm.setFieldsValue({
        username: template.default_username,
        protocol: 'ssh',
        template_id: template.id
      });
    }
  };

  const normalizeTtlOnBlur = () => {
    const raw = editForm.getFieldValue('token_ttl_seconds');
    const numeric = typeof raw === 'number' ? raw : Number(raw);
    if (!Number.isFinite(numeric) || numeric < TOKEN_TTL_MIN || numeric > TOKEN_TTL_MAX) {
      editForm.setFieldValue('token_ttl_seconds', TOKEN_TTL_DEFAULT);
    }
  };

  const saveEdit = async (values: AccountEditValues, confirmed = false): Promise<void> => {
    if (!selectedAccount) return;
    if (!confirmed && ((selectedAccount.status === 'active' && values.status !== 'active') ||
      selectedAccount.secret_id !== values.secret_id || (selectedAccount.use_token_request && !values.use_token_request))) {
      void confirmLocal({ title: t('console.accounts.changeAccess'), description: selectedAccount.username,
        impacts: [t('console.accounts.changeImpact')], onConfirm: () => saveEdit(values, true) });
      return;
    }
    setSaving(true);
    try {
      const payload: Record<string, unknown> = {
        secret_id: values.secret_id,
        status: values.status,
        rotation_policy: values.rotation_policy
      };
      if (isK8sProtocol(selectedAccount.protocol)) {
        payload.use_token_request = Boolean(values.use_token_request);
        if (values.use_token_request) {
          let ttl = typeof values.token_ttl_seconds === 'number' ? values.token_ttl_seconds : Number(values.token_ttl_seconds);
          if (!Number.isFinite(ttl) || ttl < TOKEN_TTL_MIN || ttl > TOKEN_TTL_MAX) {
            ttl = TOKEN_TTL_DEFAULT;
          }
          payload.token_ttl_seconds = ttl;
        }
      }
      await api.patch<Account>(`/api/v1/accounts/${selectedAccount.id}`, payload);
      toast.success(t('console.accounts.updated'));
      setEditOpen(false);
      accounts.reload();
    } catch (error) {
      if (confirmed) throw error;
      toast.error(error);
    } finally {
      setSaving(false);
    }
  };

  const saveCreate = async (values: AccountCreateValues) => {
    setCreating(true);
    try {
      const payload: Record<string, unknown> = {
        asset_id: values.asset_id,
        username: values.username,
        protocol: values.protocol || 'ssh',
        secret_id: values.secret_id
      };
      if (values.template_id) {
        payload.template_id = values.template_id;
      }
      const created = await api.post<Account>('/api/v1/accounts/', payload);
      toast.success(t('console.accounts.created'));
      setCreateOpen(false);
      accounts.reload();
      setSelectedAccountId(created.id);
    } catch (error) {
      toast.error(error);
    } finally {
      setCreating(false);
    }
  };


  return (
    <section className="jg-page">
      <PageHeader title={t('nav.menu.accounts')} subtitle={t('console.accounts.subtitle')}
        tags={<>
          <Tag>{t('console.accounts.count', { total: accounts.data?.total ?? 0 })}</Tag>
          <Tag>{t('console.accounts.rotationCount', { total: rotations.data?.total ?? 0 })}</Tag>
        </>}
        actions={<>
          <Button icon={<PlusOutlined aria-hidden />} aria-label={t('console.accounts.create')} onClick={openCreate}>
            {t('console.accounts.create')}
          </Button>
          <Button
            icon={<EditOutlined aria-hidden />}
            aria-label={t('console.accounts.edit')}
            disabled={!selectedAccount}
            onClick={openEdit}
          >
            {t('console.accounts.edit')}
          </Button>
          <Button
            type="primary"
            icon={<KeyOutlined aria-hidden />}
            aria-label={t('console.accounts.rotate')}
            disabled={!selectedAccountId}
            onClick={scheduleRotation}
          >
            {t('console.accounts.rotate')}
          </Button>
        </>} />

      <div className="jg-card-grid">
        <Card title={t('console.accounts.title')}>
          <DataTable
            rowKey="id"
            dataSource={accounts.data?.items ?? []}
            loading={accounts.loading} error={accounts.error} errorRequestId={accounts.requestId} onRefresh={accounts.reload}
            rowSelection={{
              type: 'radio',
              selectedRowKeys: selectedAccountId ? [selectedAccountId] : [],
              onChange: (keys) => setSelectedAccountId(Number(keys[0]))
            }}
            columns={[
              { title: t('common.table.account'), dataIndex: 'username' },
              { title: t('common.table.asset'), dataIndex: 'asset_id' },
              { title: t('common.table.protocol'), dataIndex: 'protocol' },
              { title: t('console.accounts.secret'), dataIndex: 'secret_id' },
              { title: 'Project', dataIndex: 'project_id', render: (value: string | null) => value ?? t('common.table.unbound') },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="account" status={value} /> },
              {
                title: t('console.accounts.verify'), dataIndex: 'verify_status',
                render: value => <StatusBadge domain="verify" status={value} />
              },
              { title: t('console.accounts.policy'), dataIndex: 'rotation_policy' },
              {
                title: t('common.table.action'), fixed: 'right',
                render: (_: unknown, record: Account) => <RowActions actions={[
                  ...(isSshProtocol(record.protocol) ? [{
                    label: t('console.accounts.verify'), loading: verifyingIds.has(record.id) || record.verify_status === 'verifying',
                    onClick: () => void triggerVerify(record)
                  }] : []),
                  ...(isKeyTypeSshAccount(record) ? [{
                    label: t('console.accounts.push'), loading: pushingIds.has(record.id), onClick: () => confirmAndPush(record)
                  }] : []),
                  ...(isSshProtocol(record.protocol) ? [{
                    label: t('console.accounts.gateway'), loading: gatewayVerifyingIds.has(record.id), onClick: () => confirmAndVerifyGateway(record)
                  }] : []),
                  { label: t('console.accounts.backup'), loading: backingUpIds.has(record.id), onClick: () => confirmAndBackup(record) }
                ]} />
              }
            ]}
          />
        </Card>

        <Card title={t('console.accounts.rotations')}>
          <DataTable
            rowKey="id"
            dataSource={rotations.data?.items ?? []}
            loading={rotations.loading} error={rotations.error} errorRequestId={rotations.requestId} onRefresh={rotations.reload}
            columns={[
              { title: 'ID', dataIndex: 'id' },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="account" status={value} /> },
              { title: t('console.accounts.reason'), dataIndex: 'reason' },
              { title: t('console.accounts.requester'), dataIndex: 'requested_by' },
              { title: t('console.accounts.scheduledAt'), dataIndex: 'scheduled_at', render: (value: string | null) => <TimeText value={value} emptyText={t('console.accounts.now')} /> }
            ]}
          />
        </Card>

        <Card title={t('console.accounts.backups')}>
          <DataTable
            rowKey="id"
            dataSource={backups.data?.items ?? []}
            loading={backups.loading} error={backups.error} errorRequestId={backups.requestId} onRefresh={backups.reload}
            columns={[
              { title: 'ID', dataIndex: 'id' },
              { title: t('console.accounts.secret'), dataIndex: 'secret_id' },
              { title: t('console.accounts.job'), dataIndex: 'message_id' },
              { title: t('console.audit.time'), dataIndex: 'created_at', render: value => <TimeText value={value} /> },
              {
                title: t('common.table.action'),
                render: (_value: unknown, record: AccountBackup) => (
                  <Button
                    type="link"
                    size="small"
                    aria-label={t('console.accounts.restoreId', { id: record.message_id })}
                    onClick={() => {
                      void confirmLocal({
                        title: t('console.accounts.restoreTitle'), impacts: [record.message_id],
                        description: t('console.accounts.restoreImpact'),
                        okText: t('console.accounts.restore'),
                        cancelText: t('common.actions.cancel'),
                        onConfirm: async () => {
                          await api.post(`/api/v1/accounts/${record.account_id}/backups/${record.id}/restore`);
                          toast.success(t('console.accounts.restored'));
                          accounts.reload();
                          backups.reload();
                        }
                      });
                    }}
                  >
                    {t('console.accounts.restore')}
                  </Button>
                )
              }
            ]}
          />
        </Card>

        <Card title={t('console.accounts.verifyTasks')}>
          <DataTable
            rowKey="message_id"
            dataSource={verifyRuns}
            loading={runs.loading} error={runs.error} errorRequestId={runs.requestId} onRefresh={runs.reload}
            columns={[
              { title: t('common.table.type'), dataIndex: 'job_type' },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="job" status={value} /> },
              {
                title: t('console.accounts.reason'),
                dataIndex: 'reason',
                render: (value: string | null | undefined, record: AutomationJobRun) =>
                  value || record.error_code || '—'
              },
              { title: t('console.accounts.requester'), dataIndex: 'requested_by' }
            ]}
          />
        </Card>

        <Card title={t('console.accounts.pushTasks')}>
          <DataTable
            rowKey="message_id"
            dataSource={pushRuns}
            loading={runs.loading} error={runs.error} errorRequestId={runs.requestId} onRefresh={runs.reload}
            columns={[
              { title: t('common.table.type'), dataIndex: 'job_type' },
              {
                title: t('common.table.summary'),
                dataIndex: 'playbook_name',
                render: (value: string | null | undefined, record: AutomationJobRun) =>
                  value || (record.status === 'completed' ? t('console.accounts.success') : record.reason || <StatusBadge domain="job" status={record.status} />)
              },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="job" status={value} /> },
              {
                title: t('console.accounts.reason'),
                dataIndex: 'reason',
                render: (value: string | null | undefined, record: AutomationJobRun) =>
                  value || record.error_code || '—'
              },
              { title: t('console.accounts.requester'), dataIndex: 'requested_by' }
            ]}
          />
        </Card>
      </div>

      <Modal
        title={t('console.accounts.create')}
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => createForm.submit()}
        confirmLoading={creating}
        destroyOnHidden
      >
        <Form form={createForm} layout="vertical" onFinish={(values) => void saveCreate(values)}>
          <Form.Item label={t('console.accounts.template')} name="template_id">
            <Select
              allowClear
              placeholder={t('console.accounts.noTemplate')}
              options={(templates.data?.items ?? []).map((item) => ({
                value: item.id,
                label: `${item.name}（${item.default_username}）`
              }))}
              onChange={(value) => onTemplateSelect(value ?? null)}
            />
          </Form.Item>
          <Form.Item label={t('common.table.assetId')} name="asset_id" rules={[{ required: true, message: t('common.form.assetId') }]}>
            <InputNumber style={{ width: '100%' }} min={1} />
          </Form.Item>
          <Form.Item label={t('common.table.username')} name="username" rules={[{ required: true, message: t('console.accounts.usernameRequired') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('common.table.protocol')} name="protocol" initialValue="ssh" rules={[{ required: true, message: t('common.form.protocol') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('console.accounts.secret')} name="secret_id" rules={[{ required: true, message: t('console.accounts.secretRequired') }]}>
            <Input />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title={t('console.accounts.edit')}
        open={editOpen}
        onCancel={() => setEditOpen(false)}
        onOk={() => editForm.submit()}
        confirmLoading={saving}
        destroyOnHidden
      >
        <Form form={editForm} layout="vertical" onFinish={(values) => void saveEdit(values)}>
          <Form.Item label={t('console.accounts.secret')} name="secret_id" rules={[{ required: true, message: t('console.accounts.secretRequired') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('common.table.status')} name="status" rules={[{ required: true, message: t('console.accounts.statusRequired') }]}>
            <Select options={['active', selectedAccount?.status === 'inactive' ? 'inactive' : 'disabled'].map(value => ({
              value, label: <StatusBadge domain="account" status={value} />
            }))} />
          </Form.Item>
          <Form.Item label={t('console.accounts.policy')} name="rotation_policy" rules={[{ required: true, message: t('console.accounts.policyRequired') }]}>
            <Input />
          </Form.Item>
          {selectedAccount && isK8sProtocol(selectedAccount.protocol) ? (
            <>
              <Form.Item
                label={t('console.accounts.shortTokens')}
                name="use_token_request"
                valuePropName="checked"
                extra={t('console.accounts.tokenHint')}
              >
                <Switch />
              </Form.Item>
              {useTokenRequest ? (
                <Form.Item label={t('console.accounts.lifetime')} name="token_ttl_seconds">
                  <InputNumber
                    min={TOKEN_TTL_MIN}
                    max={TOKEN_TTL_MAX}
                    style={{ width: '100%' }}
                    onBlur={normalizeTtlOnBlur}
                  />
                </Form.Item>
              ) : null}
            </>
          ) : null}
        </Form>
      </Modal>
    </section>
  );
}
