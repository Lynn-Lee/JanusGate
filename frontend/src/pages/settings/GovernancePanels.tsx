import { DataState, DataTable } from '../../ui';
import { LIGHT_TOKENS } from '../../theme/tokens';
import { useConfirm } from '../../hooks/useConfirm';
import { TimeText } from '../../ui';
import { useI18n } from '../../i18n';
import { Button, Card, ColorPicker, Form, Input, InputNumber, Modal, Select, Space, Switch, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useApiData, useApiMessage } from '../pageUtils';

type SettingItem = { key: string; value: boolean | number | string };
type SettingList = { items: SettingItem[] };
type LabelBinding = { resource_type: string; resource_id: string };
type LabelRecord = { id: number; name: string; color: string; asset_ids: number[]; bindings?: LabelBinding[] };
type LabelList = { items: LabelRecord[]; total: number };
type LabelResourceType = 'asset' | 'account' | 'session';
type LeakRecord = { id: number; sha256: string; created_at: string };
type LeakList = { items: LeakRecord[]; total: number; builtin_count: number };
function settingValue(items: SettingItem[] | undefined, key: string): boolean | number | string | undefined {
  return items?.find((item) => item.key === key)?.value;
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
  const { t } = useI18n();
  const { api } = useAuth();
  const messages = useApiMessage();
  const { confirmAudited } = useConfirm();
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
      messages.success(t('console.governance.bindingsSaved'));
      setBindingLabel(null);
      labels.reload();
    } catch (error) {
      messages.error(error);
    } finally {
      setSavingBindings(false);
    }
  };

  const saveEdit = async (values: { name: string; color: string }) => {
    if (!editLabel) return;
    try {
      await api.patch(`/api/v1/governance/labels/${editLabel.id}`, values);
      messages.success(t('console.governance.updated'));
      setEditLabel(null);
      labels.reload();
    } catch (error) {
      messages.error(error);
    }
  };

  const removeLabel = (record: LabelRecord) => confirmAudited({
    title: t('console.governance.delete'), description: record.name, okText: t('common.actions.delete'),
    onConfirm: async ({ reason }) => {
      await api.delete(`/api/v1/governance/labels/${record.id}`, reason);
      messages.success(t('console.governance.deleted'));
      labels.reload();
    }
  });

  const columns: ColumnsType<LabelRecord> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    {
      title: t('console.governance.color'),
      dataIndex: 'color',
      render: (color: string) => <Tag color={color}>{color}</Tag>
    },
    { title: t('console.governance.assets'), render: (_: unknown, record: LabelRecord) => labelCountForType(record, 'asset') },
    { title: t('console.governance.accounts'), render: (_: unknown, record: LabelRecord) => labelCountForType(record, 'account') },
    { title: t('console.governance.sessions'), render: (_: unknown, record: LabelRecord) => labelCountForType(record, 'session') },
    ...(canWrite
      ? [
          {
            title: t('common.table.action'),
            render: (_: unknown, record: LabelRecord) => (
              <Space>
                <Button type="link" onClick={() => openBindings(record)}>
                  {t('console.governance.bind')}
                </Button>
                <Button
                  type="link"
                  onClick={() => {
                    setEditLabel(record);
                    editForm.setFieldsValue({ name: record.name, color: record.color });
                  }}
                >
                  {t('common.actions.edit')}
                </Button>
                <Button type="link" danger onClick={() => void removeLabel(record)}>{t('common.actions.delete')}</Button>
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
        title={t('console.governance.labels')}
        extra={
          canWrite ? (
            <Button type="primary" onClick={() => setOpen(true)}>
              {t('console.governance.create')}
            </Button>
          ) : null
        }
      >
        {labels.loading ? <DataState variant="loading" /> : null}
        {labels.error ? <DataState variant="error" message={labels.error} requestId={labels.requestId} onRetry={labels.reload} /> : null}
        {!labels.loading && !labels.error && items.length === 0 ? (
          <DataState variant="empty" title={t('console.governance.empty')} action={canWrite ? (
              <Button type="primary" onClick={() => setOpen(true)}>
                {t('console.governance.create')}
              </Button>
            ) : null} />
        ) : null}
        {!labels.loading && !labels.error && items.length > 0 ? (
          <DataTable rowKey="id" dataSource={items} columns={columns} />
        ) : null}
      </Card>
      <Modal
        title={t('console.governance.create')}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
      >
        <Form
          form={form}
          layout="vertical"
          initialValues={{ name: '', color: LIGHT_TOKENS.brand.primary }}
          onFinish={async (values) => {
            await api.post('/api/v1/governance/labels/', values);
            messages.success(t('console.governance.created'));
            setOpen(false);
            labels.reload();
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('console.governance.color')} name="color" getValueFromEvent={color => color.toHexString()} rules={[{ required: true }]}>
            <ColorPicker showText disabledAlpha presets={[{ label: t('console.governance.color'),
              colors: [LIGHT_TOKENS.brand.primary, ...Object.values(LIGHT_TOKENS.semantic).map(tone => tone.dot)] }]} />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title={t('console.governance.edit')}
        open={editLabel !== null}
        onCancel={() => setEditLabel(null)}
        onOk={() => editForm.submit()}
        destroyOnHidden
      >
        <Form form={editForm} layout="vertical" onFinish={(values) => void saveEdit(values)}>
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('console.governance.color')} name="color" getValueFromEvent={color => color.toHexString()} rules={[{ required: true }]}>
            <ColorPicker showText disabledAlpha presets={[{ label: t('console.governance.color'),
              colors: [LIGHT_TOKENS.brand.primary, ...Object.values(LIGHT_TOKENS.semantic).map(tone => tone.dot)] }]} />
          </Form.Item>
        </Form>
      </Modal>
      <Modal
        title={`${t('console.governance.bindings')}${bindingLabel ? ` · ${bindingLabel.name}` : ''}`}
        open={bindingLabel !== null}
        onCancel={() => setBindingLabel(null)}
        onOk={() => void saveBindings()}
        okText={t('console.governance.saveBindings')}
        confirmLoading={savingBindings}
        destroyOnHidden
      >
        <Form layout="vertical">
          <Form.Item label={t('console.governance.resource')}>
            <Select
              aria-label={t('console.governance.resource')}
              value={bindingType}
              onChange={(value) => changeBindingType(value as LabelResourceType)}
              options={[
                { value: 'asset', label: t('common.table.asset') },
                { value: 'account', label: t('common.table.account') },
                { value: 'session', label: t('console.audit.session') }
              ]}
            />
          </Form.Item>
          <Form.Item label={t('console.governance.ids')}>
            <Select
              mode="tags"
              aria-label={t('console.governance.id')}
              value={bindingIds}
              onChange={(values) => setBindingIds(values as string[])}
              tokenSeparators={[',', ' ']}
              placeholder={bindingType === 'session' ? t('common.table.sessionId') : t('console.governance.number')}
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
  const { t } = useI18n();
  const { api } = useAuth();
  const messages = useApiMessage();
  const { confirmAudited } = useConfirm();
  const settings = useApiData(() => api.get<SettingList>('/api/v1/governance/settings'), []);
  const [saving, setSaving] = useState(false);
  const items = settings.data?.items ?? [];

  const save = async (values: {
    session_idle_timeout_minutes: number;
    password_min_length: number;
    weak_password_check_enabled: boolean;
    terminal_watermark_enabled: boolean;
  }) => {
    const submit = async (reason?: string) => {
      await api.put('/api/v1/governance/settings', {
        items: [
          { key: 'session_idle_timeout_minutes', value: values.session_idle_timeout_minutes },
          { key: 'password_min_length', value: values.password_min_length },
          { key: 'weak_password_check_enabled', value: values.weak_password_check_enabled },
          { key: 'terminal_watermark_enabled', value: values.terminal_watermark_enabled },
        ]
      }, reason);
      messages.success(t('console.governance.saved'));
      settings.reload();
    };
    if (values.terminal_watermark_enabled !== (settingValue(items, 'terminal_watermark_enabled') ?? true)) {
      const onConfirm = ({ reason }: { reason: string }) => submit(reason);
      await confirmAudited(values.terminal_watermark_enabled ? {
        severity: 'standard',
        title: t('console.governance.watermarkOnTitle'),
        description: t('console.governance.watermarkOnDesc'),
        impacts: [t('console.governance.watermarkOnImpact')],
        okText: t('console.governance.watermarkOnOk'),
        onConfirm
      } : {
        title: t('console.governance.watermarkOffTitle'),
        description: t('console.governance.watermarkOffDesc'),
        impacts: [t('console.governance.watermarkOffTrace'), t('console.governance.watermarkOffScope')],
        okText: t('console.governance.watermarkOffOk'),
        onConfirm
      });
      return;
    }
    setSaving(true);
    try {
      await submit();
    } catch (error) {
      messages.error(error);
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card title={t('console.governance.system')}>
      {settings.loading ? <DataState variant="loading" /> : null}
      {settings.error ? <DataState variant="error" message={settings.error} requestId={settings.requestId} onRetry={settings.reload} /> : null}
      {!settings.loading && !settings.error ? (
        <Form
          layout="vertical"
          key={JSON.stringify(items)}
          initialValues={{
            session_idle_timeout_minutes: settingValue(items, 'session_idle_timeout_minutes') ?? 30,
            password_min_length: settingValue(items, 'password_min_length') ?? 8,
            weak_password_check_enabled: settingValue(items, 'weak_password_check_enabled') ?? true,
            terminal_watermark_enabled: settingValue(items, 'terminal_watermark_enabled') ?? true,
          }}
          onFinish={(values) =>
            void save(
              values as {
                session_idle_timeout_minutes: number;
                password_min_length: number;
                weak_password_check_enabled: boolean;
                terminal_watermark_enabled: boolean;
              }
            )
          }
        >
          <Form.Item label={t('console.governance.timeout')} name="session_idle_timeout_minutes">
            <InputNumber min={1} max={1440} />
          </Form.Item>
          <Form.Item label={t('console.governance.minLength')} name="password_min_length">
            <InputNumber min={8} max={128} />
          </Form.Item>
          <Form.Item label={t('console.governance.check')} name="weak_password_check_enabled" valuePropName="checked">
            <Switch />
          </Form.Item>
          <Form.Item label={t('console.governance.watermarkEnabled')} name="terminal_watermark_enabled" valuePropName="checked">
            <Switch data-testid="watermark-switch" />
          </Form.Item>
          <Button type="primary" htmlType="submit" loading={saving}>
            {t('console.governance.save')}
          </Button>
        </Form>
      ) : null}
    </Card>
  );
}

export function GovernanceLeakPasswordCard() {
  const { t } = useI18n();
  const { api } = useAuth();
  const messages = useApiMessage();
  const leaks = useApiData(() => api.get<LeakList>('/api/v1/governance/leak-passwords'), []);
  const [open, setOpen] = useState(false);
  const [form] = Form.useForm<{ password?: string; sha256?: string }>();
  const items = leaks.data?.items ?? [];

  return (
    <>
      <Card
        title={t('console.governance.breached')}
        extra={
          <Space>
            <Typography.Text type="secondary">{t('console.governance.builtin', { count: leaks.data?.builtin_count ?? 0 })}</Typography.Text>
            <Button type="primary" onClick={() => setOpen(true)}>
              {t('console.governance.add')}
            </Button>
          </Space>
        }
      >
        {leaks.loading ? <DataState variant="loading" /> : null}
        {leaks.error ? <DataState variant="error" message={leaks.error} requestId={leaks.requestId} onRetry={leaks.reload} /> : null}
        {!leaks.loading && !leaks.error && items.length === 0 ? <DataState variant="empty" title={t('console.governance.noHashes')} /> : null}
        {!leaks.loading && !leaks.error && items.length > 0 ? (
          <DataTable
            rowKey="id"
            pagination={false}
            dataSource={items}
            columns={[
              { title: 'SHA-256', dataIndex: 'sha256' },
              { title: t('console.governance.added'), dataIndex: 'created_at', render: value => <TimeText value={value} /> }
            ]}
          />
        ) : null}
      </Card>
      <Modal
        title={t('console.governance.addHash')}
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
            messages.success(t('console.governance.hashSaved'));
            setOpen(false);
            form.resetFields();
            leaks.reload();
          }}
        >
          <Form.Item label={t('console.governance.password')} name="password">
            <Input.Password autoComplete="off" />
          </Form.Item>
          <Form.Item label={t('console.governance.sha')} name="sha256">
            <Input />
          </Form.Item>
        </Form>
      </Modal>
    </>
  );
}
