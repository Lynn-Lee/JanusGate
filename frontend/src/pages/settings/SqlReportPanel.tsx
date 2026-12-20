import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Alert, Button, Card, Empty, Form, Input, Modal, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiMessage } from '../pageUtils';

type ReportRecord = {
  id: number | null;
  name: string;
  template_key: string;
  description: string;
  builtin: boolean;
  sql_text?: string | null;
  created_by?: string | null;
  created_at?: string | null;
};
type ReportList = { items: ReportRecord[]; total: number };
type SqlRunResult = {
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
};
type ReportRun = { template_key: string; result: SqlRunResult };
type SqlFormValues = { name: string; description?: string; sql: string };

export function SqlReportPanel({ canWrite }: { canWrite: boolean }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmLocal } = useConfirm();
  const messages = useApiMessage();
  const reports = useApiData(() => api.get<ReportList>('/api/v1/governance/reports'), []);
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState<ReportRecord | null>(null);
  const [runningId, setRunningId] = useState<number | null>(null);
  const [lastRun, setLastRun] = useState<{ name: string; result: SqlRunResult } | null>(null);
  const [form] = Form.useForm<SqlFormValues>();

  const items = (reports.data?.items ?? []).filter((row) => row.template_key === 'custom-sql' && row.id != null);

  const openCreate = () => {
    setEditing(null);
    form.resetFields();
    form.setFieldsValue({ name: '', description: '', sql: 'SELECT id, name FROM assets WHERE tenant_id = :tenant_id' });
    setOpen(true);
  };

  const openEdit = (row: ReportRecord) => {
    setEditing(row);
    form.setFieldsValue({ name: row.name, description: row.description, sql: row.sql_text ?? '' });
    setOpen(true);
  };

  const submit = async (values: SqlFormValues) => {
    try {
      if (editing && editing.id != null) {
        await api.patch(`/api/v1/governance/reports/${editing.id}`, values);
        messages.success(t('console.reports.updated'));
      } else {
        await api.post('/api/v1/governance/reports/sql', values);
        messages.success(t('console.reports.created'));
      }
      setOpen(false);
      reports.reload();
    } catch (error) {
      messages.error(error);
    }
  };

  const confirmDelete = (row: ReportRecord) => {
    void confirmLocal({
      title: t('console.reports.delete'),
      description: row.name,
      okText: t('common.actions.delete'),
      onConfirm: async () => {
        await api.delete(`/api/v1/governance/reports/${row.id}`);
        messages.success(t('console.reports.deleted'));
        reports.reload();
      }
    });
  };

  const run = async (row: ReportRecord) => {
    if (row.id == null) return;
    setRunningId(row.id);
    try {
      const result = await api.post<ReportRun>('/api/v1/governance/reports/run', { report_id: row.id });
      setLastRun({ name: row.name, result: result.result });
      messages.success(t('console.reports.generated'));
    } catch (error) {
      messages.error(error);
    } finally {
      setRunningId(null);
    }
  };

  const columns: ColumnsType<ReportRecord> = [
    { title: t('common.table.name'), dataIndex: 'name' },
    { title: t('common.table.description'), dataIndex: 'description' },
    { title: t('console.reports.creator'), dataIndex: 'created_by', render: (value: string | null) => value ?? '-' },
    {
      title: t('common.table.action'),
      render: (_: unknown, record: ReportRecord) => (
        <Space>
          <Button type="link" loading={runningId === record.id} onClick={() => void run(record)}>
            {t('console.reports.run')}
          </Button>
          {canWrite ? (
            <Button type="link" onClick={() => openEdit(record)}>
              {t('common.actions.edit')}
            </Button>
          ) : null}
          {canWrite ? (
            <Button type="link" danger onClick={() => confirmDelete(record)}>
              {t('common.actions.delete')}
            </Button>
          ) : null}
        </Space>
      )
    }
  ];

  const resultColumns: ColumnsType<Record<string, unknown>> = (lastRun?.result.columns ?? []).map((name) => ({
    title: name,
    dataIndex: name,
    render: (value: unknown) => (value == null ? '-' : String(value))
  }));
  const resultRows = (lastRun?.result.rows ?? []).map((row, index) => {
    const record: Record<string, unknown> = { __key: index };
    (lastRun?.result.columns ?? []).forEach((name, colIndex) => {
      record[name] = row[colIndex];
    });
    return record;
  });

  return (
    <Card
      title={t('console.reports.sql')}
      extra={
        canWrite ? (
          <Button type="primary" onClick={openCreate}>
            {t('console.reports.create')}
          </Button>
        ) : null
      }
    >
      <Alert type="info" showIcon style={{ marginBottom: 12 }} message={t('console.reports.rules')} description={t('console.reports.sqlHint')} />
      {reports.loading ? <LoadingState /> : null}
      {reports.error ? <ErrorState message={reports.error} requestId={reports.requestId} onRetry={reports.reload} /> : null}
      {!reports.loading && !reports.error && items.length === 0 ? (
        <Empty description={t('console.reports.empty')}>
          {canWrite ? (
            <Button type="primary" onClick={openCreate}>
              {t('console.reports.create')}
            </Button>
          ) : null}
        </Empty>
      ) : null}
      {!reports.loading && !reports.error && items.length > 0 ? (
        <Table rowKey="id" pagination={false} dataSource={items} columns={columns} />
      ) : null}
      {lastRun ? (
        <div style={{ marginTop: 16 }}>
          <Space style={{ marginBottom: 8 }}>
            <Typography.Text strong>{lastRun.name}</Typography.Text>
            <Tag>{t('console.reports.rows', { count: lastRun.result.row_count })}</Tag>
            {lastRun.result.truncated ? <Tag color="warning">{t('console.reports.truncated')}</Tag> : null}
          </Space>
          <Table
            rowKey="__key"
            size="small"
            pagination={false}
            dataSource={resultRows}
            columns={resultColumns}
            scroll={{ x: true }}
          />
        </div>
      ) : null}
      <Modal
        title={editing ? t('console.reports.edit') : t('console.reports.create')}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
        width={640}
      >
        <Form form={form} layout="vertical" onFinish={(values) => void submit(values)}>
          <Form.Item label={t('common.table.name')} name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input />
          </Form.Item>
          <Form.Item label={t('common.table.description')} name="description">
            <Input />
          </Form.Item>
          <Form.Item label={t('console.reports.readOnly')} name="sql" rules={[{ required: true, message: t('console.reports.required') }]}>
            <Input.TextArea rows={5} placeholder="SELECT id, name FROM assets WHERE tenant_id = :tenant_id" />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
