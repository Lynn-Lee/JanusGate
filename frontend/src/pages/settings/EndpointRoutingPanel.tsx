import { StatusBadge } from '../../ui';
import { Button, Card, Form, Input, InputNumber, Modal, Select, Space, Table, Typography } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useApiData, useApiMessage } from '../pageUtils';
import type { ConnectorSummary, Endpoint, EndpointRule, ListResponse } from '../types';

export function EndpointRoutingPanel() {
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
      title="连接端点路由"
      extra={
        <Space>
          <Button onClick={() => { endpointForm.resetFields(); setEndpointOpen(true); }}>新增端点</Button>
          <Button type="primary" onClick={() => { ruleForm.resetFields(); setRuleOpen(true); }}>新增路由规则</Button>
        </Space>
      }
    >
      <Typography.Paragraph type="secondary">
        规则按优先级匹配协议、资产和网域；命中但 Connector 不可用时会 fail-closed，不回退到默认连接器。
      </Typography.Paragraph>
      <Table
        rowKey="id"
        size="small"
        pagination={false}
        loading={endpoints.loading || rules.loading}
        dataSource={endpoints.data?.items ?? []}
        columns={[
          { title: '端点', dataIndex: 'name' },
          { title: '协议', dataIndex: 'protocol', render: (value: string) => value || '全部' },
          { title: 'Connector', dataIndex: 'connector_id' },
          { title: '状态', dataIndex: 'status', render: value => <StatusBadge domain="tenancy" status={value} /> },
          {
            title: '路由规则',
            render: (_: unknown, endpoint: Endpoint) =>
              (rules.data?.items ?? []).filter((rule) => rule.endpoint_id === endpoint.id).map((rule) => `${rule.name} (P${rule.priority})`).join('、') || '-'
          }
        ]}
      />
      <Modal title="新增连接端点" open={endpointOpen} onCancel={() => setEndpointOpen(false)} onOk={() => endpointForm.submit()} destroyOnHidden>
        <Form
          form={endpointForm}
          layout="vertical"
          onFinish={async (values) => {
            await api.post('/api/v1/endpoints/', values);
            setEndpointOpen(false);
            messages.success('端点已创建');
            refresh();
          }}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}><Input /></Form.Item>
          <Form.Item label="Connector" name="connector_id" rules={[{ required: true, message: '请选择 Connector' }]}>
            <Select options={(connectors.data?.items ?? []).filter((item) => item.status === 'active').map((item) => ({ value: item.id, label: `${item.name}（${item.environment}）` }))} />
          </Form.Item>
          <Form.Item label="默认协议" name="protocol"><Input placeholder="留空表示全部协议" /></Form.Item>
        </Form>
      </Modal>
      <Modal title="新增端点路由规则" open={ruleOpen} onCancel={() => setRuleOpen(false)} onOk={() => ruleForm.submit()} destroyOnHidden>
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
            messages.success('路由规则已创建');
            refresh();
          }}
        >
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}><Input /></Form.Item>
          <Form.Item label="端点" name="endpoint_id" rules={[{ required: true, message: '请选择端点' }]}>
            <Select options={(endpoints.data?.items ?? []).map((item) => ({ value: item.id, label: item.name }))} />
          </Form.Item>
          <Form.Item label="优先级（小者优先）" name="priority" initialValue={100}><InputNumber min={1} max={1000} /></Form.Item>
          <Form.Item label="协议" name="protocol"><Input placeholder="留空表示全部协议" /></Form.Item>
          <Form.Item label="资产 ID（逗号分隔）" name="asset_ids"><Input placeholder="例如：10,11；留空表示不限制" /></Form.Item>
          <Form.Item label="网域 ID（逗号分隔）" name="zone_ids"><Input placeholder="例如：7；留空表示不限制" /></Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
