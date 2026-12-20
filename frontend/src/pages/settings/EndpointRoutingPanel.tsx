import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { Button, Card, Form, Input, InputNumber, Modal, Select, Space, Table, Typography } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useApiData, useApiMessage } from '../pageUtils';
import type { ConnectorSummary, Endpoint, EndpointRule, ListResponse } from '../types';

export function EndpointRoutingPanel() {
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

  const refresh = () => {
    endpoints.reload();
    rules.reload();
  };

  return (
    <Card
      title={t('console.zones.routing')}
      extra={
        <Space>
          <Button onClick={() => { endpointForm.resetFields(); setEndpointOpen(true); }}>{t('console.zones.add')}</Button>
          <Button type="primary" onClick={() => { ruleForm.resetFields(); setRuleOpen(true); }}>{t('console.zones.rule')}</Button>
        </Space>
      }
    >
      <Typography.Paragraph type="secondary">
        {t('console.zones.hint')}
      </Typography.Paragraph>
      <Table
        rowKey="id"
        size="small"
        pagination={false}
        loading={endpoints.loading || rules.loading}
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
          }
        ]}
      />
      <Modal title={t('console.zones.newEndpoint')} open={endpointOpen} onCancel={() => setEndpointOpen(false)} onOk={() => endpointForm.submit()} destroyOnHidden>
        <Form
          form={endpointForm}
          layout="vertical"
          onFinish={async (values) => {
            await api.post('/api/v1/endpoints/', values);
            setEndpointOpen(false);
            messages.success(t('console.zones.created'));
            refresh();
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}><Input /></Form.Item>
          <Form.Item label="Connector" name="connector_id" rules={[{ required: true, message: t('console.zones.connector') }]}>
            <Select options={(connectors.data?.items ?? []).filter((item) => item.status === 'active').map((item) => ({ value: item.id, label: `${item.name}（${item.environment}）` }))} />
          </Form.Item>
          <Form.Item label={t('console.zones.default')} name="protocol"><Input placeholder={t('console.zones.any')} /></Form.Item>
        </Form>
      </Modal>
      <Modal title={t('console.zones.newRule')} open={ruleOpen} onCancel={() => setRuleOpen(false)} onOk={() => ruleForm.submit()} destroyOnHidden>
        <Form
          form={ruleForm}
          layout="vertical"
          onFinish={async (values) => {
            const parseIds = (value: string | undefined) => (value ?? '').split(',').map((item) => Number(item.trim())).filter((item) => Number.isInteger(item) && item > 0);
            await api.post('/api/v1/endpoint-rules/', {
              ...values,
              priority: Number(values.priority),
              asset_ids: parseIds(values.asset_ids),
              zone_ids: parseIds(values.zone_ids)
            });
            setRuleOpen(false);
            messages.success(t('console.zones.ruleCreated'));
            refresh();
          }}
        >
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}><Input /></Form.Item>
          <Form.Item label={t('console.zones.endpoint')} name="endpoint_id" rules={[{ required: true, message: t('console.zones.select') }]}>
            <Select options={(endpoints.data?.items ?? []).map((item) => ({ value: item.id, label: item.name }))} />
          </Form.Item>
          <Form.Item label={t('console.zones.priority')} name="priority" initialValue={100}><InputNumber min={1} max={1000} /></Form.Item>
          <Form.Item label={t('common.table.protocol')} name="protocol"><Input placeholder={t('console.zones.any')} /></Form.Item>
          <Form.Item label={t('console.zones.assetIds')} name="asset_ids"><Input placeholder={t('console.zones.example')} /></Form.Item>
          <Form.Item label={t('console.zones.ids')} name="zone_ids"><Input placeholder={t('console.zones.zoneExample')} /></Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
