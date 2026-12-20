import { useConfirm } from '../../hooks/useConfirm';
import { TimeText } from '../../ui';
import { usePreferences } from '../../theme/Preferences';
import { useI18n } from '../../i18n';
import { Button, Card, Empty, Form, Input, InputNumber, Modal, Select, Space, Switch, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useMemo, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';

type SettingItem = { key: string; value: boolean | number | string };
type SettingList = { items: SettingItem[] };
type LabelBinding = { resource_type: string; resource_id: string };
type LabelRecord = { id: number; name: string; color: string; asset_ids: number[]; bindings?: LabelBinding[] };
type LabelList = { items: LabelRecord[]; total: number };
type LabelResourceType = 'asset' | 'account' | 'session';
const LABEL_RESOURCE_OPTIONS: { value: LabelResourceType; label: string }[] = [
  { value: 'asset', label: '资产' },
  { value: 'account', label: '账号' },
  { value: 'session', label: '会话' }
];
type LeakRecord = { id: number; sha256: string; created_at: string };
type LeakList = { items: LeakRecord[]; total: number; builtin_count: number };
type ReportRecord = {
  id: number | null;
  name: string;
  template_key: string;
  description: string;
  builtin: boolean;
};
type ReportList = { items: ReportRecord[]; total: number };
type ReportRun = { template_key: string; result: Record<string, unknown> };

const SETTING_LABELS: Record<string, string> = {
  session_idle_timeout_minutes: '会话空闲超时（分钟）',
  password_min_length: '密码最小长度',
  weak_password_check_enabled: '启用泄露密码检查',
};

function settingValue(items: SettingItem[] | undefined, key: string): boolean | number | string | undefined {
  return items?.find((item) => item.key === key)?.value;
}

export function GovernancePreferenceCard() {
  const { t, locale, setLocale } = useI18n();
  const { theme, setTheme, density, setDensity } = usePreferences();
  return (
    <Card title={t('nav.preferences.title')}>
      <Form layout="vertical">
        <Form.Item label={t('nav.preferences.language')}>
          <Select aria-label={t('nav.preferences.language')} value={locale} onChange={setLocale}
            options={[{ value: 'zh-CN', label: '中文' }, { value: 'en-US', label: 'English' }]} />
        </Form.Item>
        <Form.Item label={t('nav.preferences.theme')}>
          <Select aria-label={t('nav.preferences.theme')} value={theme} onChange={setTheme}
            options={(['light', 'dark', 'system'] as const).map(value => ({ value, label: t(`nav.preferences.${value}`) }))} />
        </Form.Item>
        <Form.Item label={t('nav.preferences.density')}>
          <Select aria-label={t('nav.preferences.density')} value={density} onChange={setDensity}
            options={(['default', 'compact'] as const).map(value => ({ value, label: t(`nav.preferences.${value}`) }))} />
        </Form.Item>
      </Form>
    </Card>
  );
}

function labelIdsForType(record: LabelRecord, type: LabelResourceType): string[] {
  const bindings = record.bindings ?? [];
  const fromBindings = bindings.filter((b) => b.resource_type === type).map((b) => b.resource_id);
  if (type === 'asset' && fromBindings.length === 0 && record.asset_ids.length > 0) {
    return record.asset_ids.map((id) => String(id));
  }
  return fromBindings;
}

function labelCountForType(record: LabelRecord, type: LabelResourceType): number {
  if (type === 'asset') return record.asset_ids.length;
  return (record.bindings ?? []).filter((b) => b.resource_type === type).length;
}

export function GovernanceLabelPanels({ canWrite }: { canWrite: boolean }) {
  const { api } = useAuth();
  const messages = useApiMessage();
  const { confirmLocal } = useConfirm();
  const labels = useApiData(() => api.get<LabelList>('/api/v1/governance/labels/'), []);
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<{ name: string; color: string }>();
  const [editLabel, setEditLabel] = useState<LabelRecord | null>(null);
  const [editForm] = Form.useForm<{ name: string; color: string }>();
  const [bindingLabel, setBindingLabel] = useState<LabelRecord | null>(null);
  const [bindingType, setBindingType] = useState<LabelResourceType>('asset');
  const [bindingIds, setBindingIds] = useState<string[]>([]);
  const [savingBindings, setSavingBindings] = useState(false);

  const openBindings = (record: LabelRecord) => {
    setBindingLabel(record);
    setBindingType('asset');
    setBindingIds(labelIdsForType(record, 'asset'));
  };

  const changeBindingType = (type: LabelResourceType) => {
    setBindingType(type);
    if (bindingLabel) setBindingIds(labelIdsForType(bindingLabel, type));
  };

  const saveBindings = async () => {
    if (!bindingLabel) return;
    setSavingBindings(true);
    try {
      if (bindingType === 'asset') {
        const assetIds = bindingIds.map((value) => Number(value)).filter((n) => Number.isInteger(n));
        await api.put(`/api/v1/governance/labels/${bindingLabel.id}/assets`, { asset_ids: assetIds });
      } else {
        await api.put(`/api/v1/governance/labels/${bindingLabel.id}/bindings/${bindingType}`, {
          resource_ids: bindingIds
        });
      }
      messages.success('已保存绑定');
      setBindingLabel(null);
      labels.reload();
    } catch (error) {
      messages.error(getErrorMessage(error));
    } finally {
      setSavingBindings(false);
    }
  };

  const saveEdit = async (values: { name: string; color: string }) => {
    if (!editLabel) return;
    try {
      await api.patch(`/api/v1/governance/labels/${editLabel.id}`, values);
      messages.success('已更新标签');
      setEditLabel(null);
      labels.reload();
    } catch (error) {
      messages.error(getErrorMessage(error));
    }
  };

  const removeLabel = (record: LabelRecord) => confirmLocal({
    title: '删除该标签及其全部绑定？', description: record.name, okText: '删除',
    onConfirm: async () => {
      await api.delete(`/api/v1/governance/labels/${record.id}`);
      messages.success('已删除标签');
      labels.reload();
    }
  });

  const columns: ColumnsType<LabelRecord> = [
    { title: '名称', dataIndex: 'name' },
    {
      title: '颜色',
      dataIndex: 'color',
      render: (color: string) => <Tag color={color}>{color}</Tag>
    },
    { title: '资产数', render: (_: unknown, record: LabelRecord) => labelCountForType(record, 'asset') },
    { title: '账号数', render: (_: unknown, record: LabelRecord) => labelCountForType(record, 'account') },
    { title: '会话数', render: (_: unknown, record: LabelRecord) => labelCountForType(record, 'session') },
    ...(canWrite
      ? [
          {
            title: '操作',
            render: (_: unknown, record: LabelRecord) => (
              <Space>
                <Button type="link" onClick={() => openBindings(record)}>
                  绑定
                </Button>
                <Button
                  type="link"
                  onClick={() => {
                    setEditLabel(record);
                    editForm.setFieldsValue({ name: record.name, color: record.color });
                  }}
                >
                  编辑
                </Button>
                <Button type="link" danger onClick={() => void removeLabel(record)}>删除</Button>
              </Space>
            )
          } as ColumnsType<LabelRecord>[number]
        ]
      : [])
  ];

  const items = labels.data?.items ?? [];

  return (
    <>
      <Card
        title="资源标签"
        extra={
          canWrite ? (
            <Button type="primary" onClick={() => setOpen(true)}>
              创建标签
            </Button>
          ) : null
        }
      >
        {labels.loading ? <LoadingState /> : null}
        {labels.error ? <ErrorState message={labels.error} requestId={labels.requestId} onRetry={labels.reload} /> : null}
        {!labels.loading && !labels.error && items.length === 0 ? (
          <Empty description="还没有资源标签">
            {canWrite ? (
              <Button type="primary" onClick={() => setOpen(true)}>
                创建标签
              </Button>
            ) : null}
          </Empty>
        ) : null}
        {!labels.loading && !labels.error && items.length > 0 ? (
          <Table rowKey="id" pagination={false} dataSource={items} columns={columns} />
        ) : null}
      </Card>
      <Modal
        title="创建标签"
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          initialValues={{ name: '', color: '#2563eb' }}
          onFinish={async (values) => {
            await api.post('/api/v1/governance/labels/', values);
            messages.success('已创建标签');
            setOpen(false);
            labels.reload();
          }}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}>
            <Input />
          </Form.Item>
          <Form.Item label="颜色" name="color" rules={[{ required: true }]}>
            <Input placeholder="#2563eb" />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title="编辑标签"
        open={editLabel !== null}
        onCancel={() => setEditLabel(null)}
        onOk={() => editForm.submit()}
        destroyOnHidden
      >
        <Form form={editForm} layout="vertical" onFinish={(values) => void saveEdit(values)}>
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}>
            <Input />
          </Form.Item>
          <Form.Item label="颜色" name="color" rules={[{ required: true }]}>
            <Input placeholder="#2563eb" />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title={`维护绑定${bindingLabel ? ` · ${bindingLabel.name}` : ''}`}
        open={bindingLabel !== null}
        onCancel={() => setBindingLabel(null)}
        onOk={() => void saveBindings()}
        okText="保存绑定"
        confirmLoading={savingBindings}
        destroyOnHidden
      >
        <Form layout="vertical">
          <Form.Item label="资源类型">
            <Select
              aria-label="资源类型"
              value={bindingType}
              onChange={(value) => changeBindingType(value as LabelResourceType)}
              options={LABEL_RESOURCE_OPTIONS}
            />
          </Form.Item>
          <Form.Item label="资源 ID（回车或逗号分隔，按类型整体替换）">
            <Select
              mode="tags"
              aria-label="资源 ID"
              value={bindingIds}
              onChange={(values) => setBindingIds(values as string[])}
              tokenSeparators={[',', ' ']}
              placeholder={bindingType === 'session' ? '会话 ID' : '数字 ID'}
              open={false}
              suffixIcon={null}
            />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}

export function GovernanceSettingCard() {
  const { api } = useAuth();
  const messages = useApiMessage();
  const settings = useApiData(() => api.get<SettingList>('/api/v1/governance/settings'), []);
  const [saving, setSaving] = useState(false);
  const items = settings.data?.items ?? [];

  const save = async (values: {
    session_idle_timeout_minutes: number;
    password_min_length: number;
    weak_password_check_enabled: boolean;
  }) => {
    setSaving(true);
    try {
      await api.put('/api/v1/governance/settings', {
        items: [
          { key: 'session_idle_timeout_minutes', value: values.session_idle_timeout_minutes },
          { key: 'password_min_length', value: values.password_min_length },
          { key: 'weak_password_check_enabled', value: values.weak_password_check_enabled },
        ]
      });
      messages.success('已保存系统配置');
      settings.reload();
    } catch (error) {
      messages.error(getErrorMessage(error));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card title="系统配置">
      {settings.loading ? <LoadingState /> : null}
      {settings.error ? <ErrorState message={settings.error} requestId={settings.requestId} onRetry={settings.reload} /> : null}
      {!settings.loading && !settings.error ? (
        <Form
          layout="vertical"
          key={JSON.stringify(items)}
          initialValues={{
            session_idle_timeout_minutes: settingValue(items, 'session_idle_timeout_minutes') ?? 30,
            password_min_length: settingValue(items, 'password_min_length') ?? 8,
            weak_password_check_enabled: settingValue(items, 'weak_password_check_enabled') ?? true,
          }}
          onFinish={(values) =>
            void save(
              values as {
                session_idle_timeout_minutes: number;
                password_min_length: number;
                weak_password_check_enabled: boolean;
              }
            )
          }
        >
          <Form.Item label={SETTING_LABELS.session_idle_timeout_minutes} name="session_idle_timeout_minutes">
            <InputNumber min={1} max={1440} />
          </Form.Item>
          <Form.Item label={SETTING_LABELS.password_min_length} name="password_min_length">
            <InputNumber min={8} max={128} />
          </Form.Item>
          <Form.Item label={SETTING_LABELS.weak_password_check_enabled} name="weak_password_check_enabled" valuePropName="checked">
            <Switch />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={saving}>
            保存系统配置
          </Button>
        </Form>
      ) : null}
    </Card>
  );
}

export function GovernanceLeakPasswordCard() {
  const { api } = useAuth();
  const messages = useApiMessage();
  const leaks = useApiData(() => api.get<LeakList>('/api/v1/governance/leak-passwords'), []);
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<{ password?: string; sha256?: string }>();
  const items = leaks.data?.items ?? [];

  return (
    <>
      <Card
        title="泄露密码库"
        extra={
          <Space>
            <Typography.Text type="secondary">内置 {leaks.data?.builtin_count ?? 0} 条</Typography.Text>
            <Button type="primary" onClick={() => setOpen(true)}>
              添加哈希
            </Button>
          </Space>
        }
      >
        {leaks.loading ? <LoadingState /> : null}
        {leaks.error ? <ErrorState message={leaks.error} requestId={leaks.requestId} onRetry={leaks.reload} /> : null}
        {!leaks.loading && !leaks.error && items.length === 0 ? <Empty description="还没有租户哈希" /> : null}
        {!leaks.loading && !leaks.error && items.length > 0 ? (
          <Table
            rowKey="id"
            pagination={false}
            dataSource={items}
            columns={[
              { title: 'SHA-256', dataIndex: 'sha256' },
              { title: '添加时间', dataIndex: 'created_at', render: value => <TimeText value={value} /> }
            ]}
          />
        ) : null}
      </Card>
      <Modal
        title="添加泄露密码哈希"
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          onFinish={async (values) => {
            await api.post('/api/v1/governance/leak-passwords', values);
            messages.success('已写入哈希，未保存明文');
            setOpen(false);
            form.resetFields();
            leaks.reload();
          }}
        >
          <Form.Item label="明文（仅用于计算哈希，不会回显）" name="password">
            <Input.Password autoComplete="off" />
          </Form.Item>
          <Form.Item label="或直接填写 SHA-256" name="sha256">
            <Input />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}

export function GovernanceReportCard() {
  const { api } = useAuth();
  const messages = useApiMessage();
  const reports = useApiData(() => api.get<ReportList>('/api/v1/governance/reports'), []);
  const [runningKey, setRunningKey] = useState<string | null>(null);
  const [lastRun, setLastRun] = useState<ReportRun | null>(null);
  const items = reports.data?.items ?? [];

  const columns = useMemo<ColumnsType<ReportRecord>>(
    () => [
      { title: '名称', dataIndex: 'name' },
      { title: '模板', dataIndex: 'template_key' },
      {
        title: '类型',
        render: (_: unknown, record: ReportRecord) => (record.builtin ? '内置' : '已保存')
      },
      {
        title: '操作',
        render: (_: unknown, record: ReportRecord) => (
          <Button
            type="link"
            loading={runningKey === record.template_key + String(record.id)}
            onClick={() => {
              const key = record.template_key + String(record.id);
              setRunningKey(key);
              const body = record.id == null ? { template_key: record.template_key } : { report_id: record.id };
              void api
                .post<ReportRun>('/api/v1/governance/reports/run', body)
                .then((result) => {
                  setLastRun(result);
                  messages.success('报表已生成');
                })
                .catch((error: unknown) => messages.error(getErrorMessage(error)))
                .finally(() => setRunningKey(null));
            }}
          >
            运行
          </Button>
        )
      }
    ],
    [api, messages, runningKey]
  );

  return (
    <Card title="报表中心">
      {reports.loading ? <LoadingState /> : null}
      {reports.error ? <ErrorState message={reports.error} requestId={reports.requestId} onRetry={reports.reload} /> : null}
      {!reports.loading && !reports.error ? (
        <Table rowKey={(row) => `${row.template_key}-${row.id ?? 'builtin'}`} pagination={false} dataSource={items} columns={columns} />
      ) : null}
      {lastRun ? (
        <Typography.Paragraph copyable style={{ marginTop: 12 }}>
          {String(lastRun.result.report_signature ?? lastRun.result.total ?? lastRun.template_key)}
        </Typography.Paragraph>
      ) : null}
    </Card>
  );
}
