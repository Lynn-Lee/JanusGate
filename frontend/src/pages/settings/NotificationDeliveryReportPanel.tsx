import { Button, Card, DatePicker, Empty, Form, Input, Select, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { Dayjs } from 'dayjs';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData } from '../pageUtils';

type DeliveryItem = {
  id: number;
  notification_rule_id: number | null;
  webhook_endpoint_id: number;
  event_type: string;
  status: string;
  attempts: number;
  last_error: string | null;
  created_at: string | null;
  updated_at: string | null;
};

type FailureItem = {
  id: number;
  event_type: string;
  status: string;
  attempts: number;
  last_error: string | null;
  updated_at: string | null;
};

type DeliveryReport = {
  total: number;
  limit: number;
  offset: number;
  status_counts: Record<string, number>;
  failed_count: number;
  dead_letter_count: number;
  attempts_distribution: Record<string, number>;
  recent_failures: FailureItem[];
  items: DeliveryItem[];
};

type ReportFilters = {
  status?: string;
  channel_type?: string;
  event_type?: string;
  rule_id?: string;
  created_from?: Dayjs;
  created_to?: Dayjs;
};

const STATUS_OPTIONS = [
  { value: 'pending', label: '待投递' },
  { value: 'delivered', label: '已送达' },
  { value: 'failed', label: '失败待重试' },
  { value: 'dead_letter', label: '死信' }
];

const CHANNEL_OPTIONS = [
  { value: 'webhook', label: '通用 WebHook' },
  { value: 'dingtalk', label: '钉钉' },
  { value: 'feishu', label: '飞书' },
  { value: 'lark', label: 'Lark' },
  { value: 'wecom', label: '企业微信' },
  { value: 'slack', label: 'Slack' },
  { value: 'sms', label: '短信网关' },
  { value: 'email', label: '邮件网关' },
  { value: 'inbox', label: '站内信' }
];

const PAGE_SIZE = 20;

function statusLabel(status: string): string {
  return STATUS_OPTIONS.find((item) => item.value === status)?.label ?? status;
}

function statusTag(status: string) {
  if (status === 'delivered') return <Tag color="green">{statusLabel(status)}</Tag>;
  if (status === 'dead_letter') return <Tag color="red">{statusLabel(status)}</Tag>;
  if (status === 'failed') return <Tag color="orange">{statusLabel(status)}</Tag>;
  return <Tag>{statusLabel(status)}</Tag>;
}

function buildQuery(filters: ReportFilters, page: number): string {
  const params = new URLSearchParams();
  if (filters.status) params.set('status', filters.status);
  if (filters.channel_type) params.set('channel_type', filters.channel_type);
  if (filters.event_type) params.set('event_type', filters.event_type);
  if (filters.rule_id) params.set('rule_id', filters.rule_id);
  if (filters.created_from) params.set('created_from', filters.created_from.toISOString());
  if (filters.created_to) params.set('created_to', filters.created_to.toISOString());
  params.set('limit', String(PAGE_SIZE));
  params.set('offset', String((page - 1) * PAGE_SIZE));
  return params.toString();
}

export function NotificationDeliveryReportPanel() {
  const { api } = useAuth();
  const [filters, setFilters] = useState<ReportFilters>({});
  const [page, setPage] = useState(1);
  const [form] = Form.useForm<ReportFilters>();
  const query = buildQuery(filters, page);
  const report = useApiData(
    () => api.get<DeliveryReport>(`/api/v1/notification-deliveries/report?${query}`),
    [query]
  );

  const applyFilters = (values: ReportFilters) => {
    setFilters({
      status: values.status,
      channel_type: values.channel_type,
      event_type: values.event_type?.trim() || undefined,
      rule_id: values.rule_id?.trim() || undefined,
      created_from: values.created_from,
      created_to: values.created_to
    });
    setPage(1);
  };

  const data = report.data;
  const columns: ColumnsType<DeliveryItem> = [
    { title: 'ID', dataIndex: 'id' },
    { title: '事件', dataIndex: 'event_type' },
    { title: '规则', dataIndex: 'notification_rule_id', render: (value: number | null) => value ?? '—' },
    { title: '状态', dataIndex: 'status', render: (status: string) => statusTag(status) },
    { title: '尝试次数', dataIndex: 'attempts' },
    { title: '最近错误码', dataIndex: 'last_error', render: (value: string | null) => value || '—' },
    { title: '创建时间', dataIndex: 'created_at', render: (value: string | null) => value || '—' }
  ];
  const failureColumns: ColumnsType<FailureItem> = [
    { title: 'ID', dataIndex: 'id' },
    { title: '事件', dataIndex: 'event_type' },
    { title: '状态', dataIndex: 'status', render: (status: string) => statusTag(status) },
    { title: '尝试次数', dataIndex: 'attempts' },
    { title: '错误码', dataIndex: 'last_error', render: (value: string | null) => value || '—' },
    { title: '更新时间', dataIndex: 'updated_at', render: (value: string | null) => value || '—' }
  ];

  return (
    <Card title="通知投递报表">
      <Typography.Paragraph type="secondary">
        按状态/渠道/事件/规则/时间窗口筛选当前租户投递；状态计数不受状态筛选影响。只展示稳定错误码，不回显投递内容、凭据或收件人。
      </Typography.Paragraph>
      <Form form={form} layout="inline" onFinish={applyFilters} style={{ marginBottom: 16 }}>
        <Form.Item name="status" label="状态">
          <Select allowClear options={STATUS_OPTIONS} style={{ width: 140 }} />
        </Form.Item>
        <Form.Item name="channel_type" label="渠道">
          <Select allowClear options={CHANNEL_OPTIONS} style={{ width: 150 }} />
        </Form.Item>
        <Form.Item name="event_type" label="事件类型">
          <Input allowClear placeholder="audit.event.created" style={{ width: 190 }} />
        </Form.Item>
        <Form.Item name="rule_id" label="规则 ID">
          <Input allowClear placeholder="数字" style={{ width: 100 }} />
        </Form.Item>
        <Form.Item name="created_from" label="起始时间">
          <DatePicker showTime />
        </Form.Item>
        <Form.Item name="created_to" label="截止时间">
          <DatePicker showTime />
        </Form.Item>
        <Form.Item>
          <Space>
            <Button type="primary" htmlType="submit">
              查询
            </Button>
            <Button
              onClick={() => {
                form.resetFields();
                setFilters({});
                setPage(1);
              }}
            >
              重置
            </Button>
          </Space>
        </Form.Item>
      </Form>
      {report.loading ? <LoadingState /> : null}
      {report.error ? <ErrorState message={report.error} onRetry={report.reload} /> : null}
      {!report.loading && !report.error && data ? (
        <>
          <Space wrap style={{ marginBottom: 12 }}>
            <Tag>总量 {data.total ?? 0}</Tag>
            {STATUS_OPTIONS.map((option) => (
              <Tag key={option.value}>
                {option.label} {(data.status_counts?.[option.value] ?? 0)}
              </Tag>
            ))}
            <Tag color="orange">失败合计 {data.failed_count ?? 0}</Tag>
            <Tag color="red">死信合计 {data.dead_letter_count ?? 0}</Tag>
            <Tag>尝试 0 次 {(data.attempts_distribution?.['0'] ?? 0)}</Tag>
            <Tag>尝试 1 次 {(data.attempts_distribution?.['1'] ?? 0)}</Tag>
            <Tag>尝试 2 次 {(data.attempts_distribution?.['2'] ?? 0)}</Tag>
            <Tag>尝试 3+ 次 {(data.attempts_distribution?.['3+'] ?? 0)}</Tag>
          </Space>
          {(data.recent_failures?.length ?? 0) > 0 ? (
            <>
              <Typography.Title level={5}>最近失败</Typography.Title>
              <Table
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={data.recent_failures ?? []}
                columns={failureColumns}
                style={{ marginBottom: 16 }}
              />
            </>
          ) : null}
          {(data.items?.length ?? 0) === 0 ? (
            <Empty description="没有符合条件的投递记录" />
          ) : (
            <Table
              rowKey="id"
              dataSource={data.items ?? []}
              columns={columns}
              pagination={{
                current: page,
                pageSize: PAGE_SIZE,
                total: data.total ?? 0,
                showSizeChanger: false,
                onChange: (next) => setPage(next)
              }}
            />
          )}
        </>
      ) : null}
    </Card>
  );
}