import { useI18n } from '../i18n';
import { useConfirm } from '../hooks/useConfirm';
import { DataTable, PageHeader, RowActions, StatusBadge, TimeText } from '../ui';
import { Button, Card, Form, Input, InputNumber, Modal, Select, Switch, Tag } from 'antd';
import { EditOutlined, KeyOutlined, PlusOutlined } from '@ant-design/icons';
import { useEffect, useMemo, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { getErrorMessage, useApiData, useApiMessage } from './pageUtils';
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
        toast.success('已调度凭据轮换');
        rotations.reload();
      }
    });
  };

  const triggerVerify = async (account: Account) => {
    if (!isSshProtocol(account.protocol)) return;
    setVerifyingIds((prev) => new Set(prev).add(account.id));
    try {
      await api.post(`/api/v1/accounts/${account.id}/verify`, {});
      toast.success('已开始校验');
      accounts.reload();
      runs.reload();
    } catch (error) {
      toast.error(getErrorMessage(error));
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
      title: '推送公钥',
      description: '将把该账号公钥写入目标主机的 authorized_keys。确定推送？',
      okText: '推送',
      cancelText: '取消',
      onConfirm: () => triggerPush(account)
    });
  };

  const confirmAndVerifyGateway = (account: Account) => {
    if (!isSshProtocol(account.protocol)) return;
    void confirm({
      title: '校验网关账号',
      description: '将校验该账号能否作为网域网关登录。需要已批准主机密钥，未批准不会发起连接。确定校验？',
      okText: '校验',
      cancelText: '取消',
      onConfirm: () => triggerGatewayVerify(account)
    });
  };

  const triggerGatewayVerify = async (account: Account) => {
    if (!isSshProtocol(account.protocol)) return;
    setGatewayVerifyingIds((prev) => new Set(prev).add(account.id));
    try {
      await api.post(`/api/v1/accounts/${account.id}/verify-gateway`, {});
      toast.success('已开始网关校验');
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
      title: '备份账号',
      description: '将把该账号凭据封存为租户内加密备份。控制台只显示 Vault 引用，不展示明文。确定备份？',
      okText: '备份',
      cancelText: '取消',
      onConfirm: () => triggerBackup(account)
    });
  };

  const triggerBackup = async (account: Account) => {
    setBackingUpIds((prev) => new Set(prev).add(account.id));
    try {
      await api.post(`/api/v1/accounts/${account.id}/backups`, {});
      toast.success('已开始备份');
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
      toast.success('公钥已推送');
      accounts.reload();
      runs.reload();
    } catch (error) {
      const message = getErrorMessage(error);
      throw new Error(message.includes('无法推送') ? '无法推送' : '推送失败');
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
      void confirmLocal({ title: '更改账号访问配置', description: selectedAccount.username,
        impacts: ['停用账号或修改凭据可能影响后续连接。'], onConfirm: () => saveEdit(values, true) });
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
      toast.success('账号已更新');
      setEditOpen(false);
      accounts.reload();
    } catch (error) {
      if (confirmed) throw error;
      toast.error(getErrorMessage(error));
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
      toast.success('账号已创建');
      setCreateOpen(false);
      accounts.reload();
      setSelectedAccountId(created.id);
    } catch (error) {
      toast.error(getErrorMessage(error));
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
          <Button icon={<PlusOutlined aria-hidden />} aria-label="创建账号" onClick={openCreate}>
            创建账号
          </Button>
          <Button
            icon={<EditOutlined aria-hidden />}
            aria-label="编辑账号"
            disabled={!selectedAccount}
            onClick={openEdit}
          >
            编辑账号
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
                title: '校验', dataIndex: 'verify_status',
                render: value => <StatusBadge domain="verify" status={value} />
              },
              { title: '轮换策略', dataIndex: 'rotation_policy' },
              {
                title: t('common.table.action'), fixed: 'right',
                render: (_: unknown, record: Account) => <RowActions actions={[
                  ...(isSshProtocol(record.protocol) ? [{
                    label: '校验', loading: verifyingIds.has(record.id) || record.verify_status === 'verifying',
                    onClick: () => void triggerVerify(record)
                  }] : []),
                  ...(isKeyTypeSshAccount(record) ? [{
                    label: '推送', loading: pushingIds.has(record.id), onClick: () => confirmAndPush(record)
                  }] : []),
                  ...(isSshProtocol(record.protocol) ? [{
                    label: '网关校验', loading: gatewayVerifyingIds.has(record.id), onClick: () => confirmAndVerifyGateway(record)
                  }] : []),
                  { label: '备份', loading: backingUpIds.has(record.id), onClick: () => confirmAndBackup(record) }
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
              { title: '原因', dataIndex: 'reason' },
              { title: '请求人', dataIndex: 'requested_by' },
              { title: '计划时间', dataIndex: 'scheduled_at', render: (value: string | null) => <TimeText value={value} emptyText="立即" /> }
            ]}
          />
        </Card>

        <Card title="账号备份">
          <DataTable
            rowKey="id"
            dataSource={backups.data?.items ?? []}
            loading={backups.loading} error={backups.error} errorRequestId={backups.requestId} onRefresh={backups.reload}
            columns={[
              { title: 'ID', dataIndex: 'id' },
              { title: t('console.accounts.secret'), dataIndex: 'secret_id' },
              { title: '作业', dataIndex: 'message_id' },
              { title: '时间', dataIndex: 'created_at', render: value => <TimeText value={value} /> },
              {
                title: t('common.table.action'),
                render: (_value: unknown, record: AccountBackup) => (
                  <Button
                    type="link"
                    size="small"
                    aria-label={`恢复 ${record.message_id}`}
                    onClick={() => {
                      void confirmLocal({
                        title: '恢复账号备份', impacts: [record.message_id],
                        description: '将把该封存备份写回 Vault，并更新账号的 凭据引用。页面不会显示明文。确定恢复？',
                        okText: '恢复',
                        cancelText: '取消',
                        onConfirm: async () => {
                          await api.post(`/api/v1/accounts/${record.account_id}/backups/${record.id}/restore`);
                          toast.success('备份已恢复');
                          accounts.reload();
                          backups.reload();
                        }
                      });
                    }}
                  >
                    恢复
                  </Button>
                )
              }
            ]}
          />
        </Card>

        <Card title="校验任务">
          <DataTable
            rowKey="message_id"
            dataSource={verifyRuns}
            loading={runs.loading} error={runs.error} errorRequestId={runs.requestId} onRefresh={runs.reload}
            columns={[
              { title: '类型', dataIndex: 'job_type' },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="job" status={value} /> },
              {
                title: '原因',
                dataIndex: 'reason',
                render: (value: string | null | undefined, record: AutomationJobRun) =>
                  value || record.error_code || '—'
              },
              { title: '请求人', dataIndex: 'requested_by' }
            ]}
          />
        </Card>

        <Card title="推送任务">
          <DataTable
            rowKey="message_id"
            dataSource={pushRuns}
            loading={runs.loading} error={runs.error} errorRequestId={runs.requestId} onRefresh={runs.reload}
            columns={[
              { title: '类型', dataIndex: 'job_type' },
              {
                title: '摘要',
                dataIndex: 'playbook_name',
                render: (value: string | null | undefined, record: AutomationJobRun) =>
                  value || (record.status === 'completed' ? '成功' : record.reason || <StatusBadge domain="job" status={record.status} />)
              },
              { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="job" status={value} /> },
              {
                title: '原因',
                dataIndex: 'reason',
                render: (value: string | null | undefined, record: AutomationJobRun) =>
                  value || record.error_code || '—'
              },
              { title: '请求人', dataIndex: 'requested_by' }
            ]}
          />
        </Card>
      </div>

      <Modal
        title="创建账号"
        open={createOpen}
        onCancel={() => setCreateOpen(false)}
        onOk={() => createForm.submit()}
        confirmLoading={creating}
        destroyOnHidden
      >
        <Form form={createForm} layout="vertical" onFinish={(values) => void saveCreate(values)}>
          <Form.Item label="账号模板" name="template_id">
            <Select
              allowClear
              placeholder="空=不套用"
              options={(templates.data?.items ?? []).map((item) => ({
                value: item.id,
                label: `${item.name}（${item.default_username}）`
              }))}
              onChange={(value) => onTemplateSelect(value ?? null)}
            />
          </Form.Item>
          <Form.Item label="资产 ID" name="asset_id" rules={[{ required: true, message: '请输入资产 ID' }]}>
            <InputNumber style={{ width: '100%' }} min={1} />
          </Form.Item>
          <Form.Item label="用户名" name="username" rules={[{ required: true, message: '请输入用户名' }]}>
            <Input />
          </Form.Item>
          <Form.Item label="协议" name="protocol" initialValue="ssh" rules={[{ required: true, message: '请输入协议' }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('console.accounts.secret')} name="secret_id" rules={[{ required: true, message: '请输入凭据引用' }]}>
            <Input />
          </Form.Item>
        </Form>
      </Modal>

      <Modal
        title="编辑账号"
        open={editOpen}
        onCancel={() => setEditOpen(false)}
        onOk={() => editForm.submit()}
        confirmLoading={saving}
        destroyOnHidden
      >
        <Form form={editForm} layout="vertical" onFinish={(values) => void saveEdit(values)}>
          <Form.Item label={t('console.accounts.secret')} name="secret_id" rules={[{ required: true, message: '请输入凭据引用' }]}>
            <Input />
          </Form.Item>
          <Form.Item label="状态" name="status" rules={[{ required: true, message: '请输入状态' }]}>
            <Select options={['active', selectedAccount?.status === 'inactive' ? 'inactive' : 'disabled'].map(value => ({
              value, label: <StatusBadge domain="account" status={value} />
            }))} />
          </Form.Item>
          <Form.Item label="轮换策略" name="rotation_policy" rules={[{ required: true, message: '请输入轮换策略' }]}>
            <Input />
          </Form.Item>
          {selectedAccount && isK8sProtocol(selectedAccount.protocol) ? (
            <>
              <Form.Item
                label="开启短期令牌"
                name="use_token_request"
                valuePropName="checked"
                extra="开启后，连接使用短期令牌，过期需重新建连。"
              >
                <Switch />
              </Form.Item>
              {useTokenRequest ? (
                <Form.Item label="令牌有效期（秒）" name="token_ttl_seconds">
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
