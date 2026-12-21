import { useConfirm } from '../../hooks/useConfirm';
import { tableState, useResource } from '../queries';
import { DataTable, RowActions } from '../../ui';
import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { Button, Card, Form, Input, InputNumber, Modal, Select, Space, Switch, Typography } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useApiData, useApiMessage } from '../pageUtils';
import type { ConnectorSummary, Endpoint, EndpointRule, ListResponse, Asset, Zone } from '../types';

export function EndpointRoutingPanel({ canWrite = true }: { canWrite?: boolean }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const messages = useApiMessage();
  const endpoints = useApiData(() => api.get<ListResponse<Endpoint>>('/api/v1/endpoints/'), []);
  const rules = useApiData(() => api.get<ListResponse<EndpointRule>>('/api/v1/endpoint-rules/'), []);
  const connectors = useApiData(() => api.get<ListResponse<ConnectorSummary>>('/api/v1/connectors/'), []);
  const [endpointOpen, setEndpointOpen] = useState(false);
  const [ruleOpen, setRuleOpen] = useState(false);
  const [endpointForm] = Form.useForm();
  const [ruleForm] = Form.useForm();

  const [editing, setEditing] = useState<Endpoint | EndpointRule>();
  const { confirmLocal } = useConfirm();
  const assets = useResource<Asset[]>(ruleOpen && '/api/v1/assets/');
  const zones = useResource<ListResponse<Zone>>(ruleOpen && '/api/v1/zones/');
  const protocols = ['ssh', 'rdp', 'vnc', 'sftp', 'mysql', 'postgresql', 'k8s'].map(value => ({ label: value.toUpperCase(), value }));
  const refresh = () => {
    endpoints.reload();
    rules.reload();
  };

  const actions = (row: Endpoint | EndpointRule) => {
    const rule = 'endpoint_id' in row;
    const base = rule ? '/api/v1/endpoint-rules/' : '/api/v1/endpoints/';
    return <RowActions actions={[
      { label: t('common.actions.edit'), onClick: () => {
        setEditing(row);
        const form = rule ? ruleForm : endpointForm;
        form.resetFields();
        form.setFieldsValue(row);
        if (rule) setRuleOpen(true);
        else setEndpointOpen(true);
      } },
      { label: t('common.actions.delete'), danger: true, onClick: () => void confirmLocal({
        title: t('common.actions.delete'), description: row.name,
        onConfirm: async () => { await api.delete(base + row.id); refresh(); }
      }) }
    ]} />;
  };
  const [busy, setBusy] = useState(false);
  const save = async (base: string, payload: object) => {
    setBusy(true);
    try {
      if (editing) await api.patch(base + editing.id, payload);
      else await api.post(base, payload);
      setEndpointOpen(false);
      setRuleOpen(false);
      messages.success(t('console.settings.saved'));
      refresh();
    } catch (error) { messages.error(error); }
    finally { setBusy(false); }
  };

  return (
    <Card
      title={t('console.zones.routing')}
      extra={canWrite &&
        <Space>
          <Button onClick={() => { setEditing(undefined); endpointForm.resetFields(); setEndpointOpen(true); }}>{t('console.zones.add')}</Button>
          <Button type="primary" onClick={() => { setEditing(undefined); ruleForm.resetFields(); setRuleOpen(true); }}>{t('console.zones.rule')}</Button>
        </Space>
      }
    >
      <Typography.Paragraph type="secondary">
        {t('console.zones.hint')}
      </Typography.Paragraph>
      <DataTable
        rowKey="id"
        size="small"
        pagination={false}
        {...tableState(endpoints)}
        dataSource={endpoints.data?.items ?? []}
        columns={[
          { title: t('console.zones.endpoint'), dataIndex: 'name' },
          { title: t('common.table.protocol'), dataIndex: 'protocol', render: (value: string) => value || t('console.zones.all') },
          { title: 'Connector', dataIndex: 'connector_id' },
          { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="tenancy" status={value} /> },
          {
            title: t('console.zones.rules'),
            render: (_: unknown, endpoint: Endpoint) =>
              (rules.data?.items ?? []).filter((rule) => rule.endpoint_id === endpoint.id).map((rule) => `${rule.name} (P${rule.priority})`).join(t('common.table.separator')) || '-'
          },
          ...(canWrite ? [{ title: t('common.table.action'), render: (_: unknown, row: Endpoint) => actions(row) }] : [])
        ]}
      />
      <DataTable rowKey="id" {...tableState(rules)} dataSource={rules.data?.items ?? []} columns={[
        { title: t('console.zones.rules'), dataIndex: 'name' },
        { title: t('console.zones.priority'), dataIndex: 'priority' },
        { title: t('common.table.status'), render: (_, row) => <StatusBadge status={row.enabled ? 'on' : 'off'} /> },
        ...(canWrite ? [{ title: t('common.table.action'), render: (_: unknown, row: EndpointRule) => actions(row) }] : [])
      ]} />
      <Modal confirmLoading={busy} title={t(editing ? 'common.actions.edit' : 'console.zones.newEndpoint')} open={endpointOpen} onCancel={() => setEndpointOpen(false)} onOk={() => endpointForm.submit()} destroyOnHidden>
        <Form
          form={endpointForm}
          layout="vertical"
          onFinish={values => save('/api/v1/endpoints/', { ...values, protocol: values.protocol ?? '' })}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}><Input /></Form.Item>
          <Form.Item label="Connector" name="connector_id" rules={[{ required: true, message: t('console.zones.connector') }]}>
            <Select options={(connectors.data?.items ?? []).filter((item) => item.status === 'active').map((item) => ({ value: item.id, label: `${item.name}（${item.environment}）` }))} />
          </Form.Item>
          <Form.Item label={t('console.zones.default')} name="protocol"><Select allowClear placeholder={t('console.zones.any')} options={protocols} /></Form.Item>
        </Form>
      </Modal>
      <Modal confirmLoading={busy} title={t(editing ? 'common.actions.edit' : 'console.zones.newRule')} open={ruleOpen} onCancel={() => setRuleOpen(false)} onOk={() => ruleForm.submit()} destroyOnHidden>
        <Form
          form={ruleForm}
          layout="vertical"
          onFinish={values => save('/api/v1/endpoint-rules/', { ...values, protocol: values.protocol ?? '',
            asset_ids: values.asset_ids ?? [], zone_ids: values.zone_ids ?? [] })}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}><Input /></Form.Item>
          <Form.Item label={t('console.zones.endpoint')} name="endpoint_id" rules={[{ required: true, message: t('console.zones.select') }]}>
            <Select options={(endpoints.data?.items ?? []).map((item) => ({ value: item.id, label: item.name }))} />
          </Form.Item>
          <Form.Item name="enabled" valuePropName="checked" initialValue={true} label={t('common.actions.enable')}><Switch /></Form.Item>
          <Form.Item label={t('console.zones.priority')} name="priority" initialValue={100}><InputNumber min={1} max={1000} /></Form.Item>
          <Form.Item label={t('common.table.protocol')} name="protocol"><Select allowClear placeholder={t('console.zones.any')} options={protocols} /></Form.Item>
          <Form.Item label={t('common.table.asset')} name="asset_ids"><Select mode="multiple" optionFilterProp="label" loading={assets.loading}
            options={(assets.data ?? []).map(item => ({ label: item.name, value: item.id }))} /></Form.Item>
          <Form.Item label={t('console.zones.zone')} name="zone_ids"><Select mode="multiple" optionFilterProp="label" loading={zones.loading}
            options={zones.data?.items.map(item => ({ label: item.name, value: item.id }))} /></Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
