import { DataState, DataTable } from '../../ui';
import { notificationChannels } from './notificationChannels';
import { useI18n } from '../../i18n';
import { StatusBadge, TimeText } from '../../ui';
import { Button, Card, DatePicker, Form, Input, Select, Space, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import type { Dayjs } from 'dayjs';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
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

const deliveryLabels = { pending: 'await_delivery', delivered: 'delivered', failed: 'await_retry', dead_letter: 'dead_letter' } as const;

const PAGE_SIZE = 20;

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
  const { t } = useI18n();
  const statusOptions = Object.entries(deliveryLabels).map(([value, name]) => ({
    value, label: t(`status.generic.${name}`)
  }));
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
    { title: t('console.audit.event'), dataIndex: 'event_type' },
    { title: t('console.delivery.rule'), dataIndex: 'notification_rule_id', render: (value: number | null) => value ?? '—' },
    { title: t('common.table.status'), dataIndex: 'status', render: (status: string) => <StatusBadge status={deliveryLabels[status as keyof typeof deliveryLabels] ?? status} /> },
    { title: t('console.delivery.attempts'), dataIndex: 'attempts' },
    { title: t('console.delivery.lastError'), dataIndex: 'last_error', render: (value: string | null) => value || '—' },
    { title: t('console.delivery.created'), dataIndex: 'created_at', render: value => <TimeText value={value} /> }
  ];
  const failureColumns: ColumnsType<FailureItem> = [
    { title: 'ID', dataIndex: 'id' },
    { title: t('console.audit.event'), dataIndex: 'event_type' },
    { title: t('common.table.status'), dataIndex: 'status', render: (status: string) => <StatusBadge status={deliveryLabels[status as keyof typeof deliveryLabels] ?? status} /> },
    { title: t('console.delivery.attempts'), dataIndex: 'attempts' },
    { title: t('console.jobs.error'), dataIndex: 'last_error', render: (value: string | null) => value || '—' },
    { title: t('console.delivery.updated'), dataIndex: 'updated_at', render: value => <TimeText value={value} /> }
  ];

  return (
    <Card title={t('console.delivery.title')}>
      <Typography.Paragraph type="secondary">
        {t('console.delivery.hint')}
      </Typography.Paragraph>
      <Form form={form} layout="inline" onFinish={applyFilters} className="jg-block">
        <Form.Item name="status" label={t('common.table.status')}>
          <Select allowClear options={statusOptions} className="jg-filter-field" />
        </Form.Item>
        <Form.Item name="channel_type" label={t('console.channels.channel')}>
          <Select allowClear options={notificationChannels(t).options} className="jg-filter-field" />
        </Form.Item>
        <Form.Item name="event_type" label={t('console.audit.type')}>
          <Input allowClear placeholder="audit.event.created" className="jg-filter-field" />
        </Form.Item>
        <Form.Item name="rule_id" label={t('console.delivery.ruleId')}>
          <Input allowClear placeholder={t('console.delivery.number')} className="jg-filter-field" />
        </Form.Item>
        <Form.Item name="created_from" label={t('console.delivery.from')}>
          <DatePicker showTime />
        </Form.Item>
        <Form.Item name="created_to" label={t('console.delivery.to')}>
          <DatePicker showTime />
        </Form.Item>
        <Form.Item>
          <Space>
            <Button type="primary" htmlType="submit">
              {t('console.delivery.query')}
            </Button>
            <Button
              onClick={() => {
                form.resetFields();
                setFilters({});
                setPage(1);
              }}
            >
              {t('common.actions.reset')}
            </Button>
          </Space>
        </Form.Item>
      </Form>
      {report.loading ? <DataState variant="loading" /> : null}
      {report.error ? <DataState variant="error" message={report.error} requestId={report.requestId} onRetry={report.reload} /> : null}
      {!report.loading && !report.error && data ? (
        <>
          <Space wrap className="jg-block">
            <Tag>{t('console.delivery.total', { count: data.total ?? 0 })}</Tag>
            {statusOptions.map((option) => (
              <Tag key={option.value}>
                {option.label} {(data.status_counts?.[option.value] ?? 0)}
              </Tag>
            ))}
            <Tag color="orange">{t('console.delivery.failed', { count: data.failed_count ?? 0 })}</Tag>
            <Tag color="red">{t('console.delivery.dead', { count: data.dead_letter_count ?? 0 })}</Tag>
            {(['0', '1', '2', '3+'] as const).map(attempts => (
              <Tag key={attempts}>{t('console.delivery.distribution', {
                attempts, count: data.attempts_distribution?.[attempts] ?? 0
              })}</Tag>
            ))}
          </Space>
          {(data.recent_failures?.length ?? 0) > 0 ? (
            <>
              <Typography.Title level={5}>{t('console.delivery.recent')}</Typography.Title>
              <DataTable
                rowKey="id"
                size="small"
                pagination={false}
                dataSource={data.recent_failures ?? []}
                columns={failureColumns}
                className="jg-block"
              />
            </>
          ) : null}
          {(data.items?.length ?? 0) === 0 ? (
            <DataState variant="empty" title={t('console.delivery.empty')} />
          ) : (
            <DataTable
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
