import { useConfirm } from '../../hooks/useConfirm';
import { Alert, Button, Card, Empty, Form, Input, Modal, Space, Table, Tag, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';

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

const SQL_HINT =
  '只读 SELECT 单表查询；仅白名单表 assets/accounts/sessions/audit_events 与白名单列；必须包含 tenant_id = :tenant_id；仅 COUNT/SUM/MIN/MAX/AVG 聚合；行数上限 1000。禁止 JOIN/子查询/UNION/多语句/注释/DML/DDL。';

export function SqlReportPanel({ canWrite }: { canWrite: boolean }) {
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
        messages.success('已更新报表');
      } else {
        await api.post('/api/v1/governance/reports/sql', values);
        messages.success('已创建报表');
      }
      setOpen(false);
      reports.reload();
    } catch (error) {
      messages.error(getErrorMessage(error));
    }
  };

  const confirmDelete = (row: ReportRecord) => {
    void confirmLocal({
      title: '确定删除这个 SQL 报表？',
      description: row.name,
      okText: '删除',
      onConfirm: async () => {
        await api.delete(`/api/v1/governance/reports/${row.id}`);
        messages.success('已删除报表');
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
      messages.success('报表已生成');
    } catch (error) {
      messages.error(getErrorMessage(error));
    } finally {
      setRunningId(null);
    }
  };

  const columns: ColumnsType<ReportRecord> = [
    { title: '名称', dataIndex: 'name' },
    { title: '描述', dataIndex: 'description' },
    { title: '创建者', dataIndex: 'created_by', render: (value: string | null) => value ?? '-' },
    {
      title: '操作',
      render: (_: unknown, record: ReportRecord) => (
        <Space>
          <Button type="link" loading={runningId === record.id} onClick={() => void run(record)}>
            运行
          </Button>
          {canWrite ? (
            <Button type="link" onClick={() => openEdit(record)}>
              编辑
            </Button>
          ) : null}
          {canWrite ? (
            <Button type="link" danger onClick={() => confirmDelete(record)}>
              删除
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
      title="自定义 SQL 报表"
      extra={
        canWrite ? (
          <Button type="primary" onClick={openCreate}>
            创建 SQL 报表
          </Button>
        ) : null
      }
    >
      <Alert type="info" showIcon style={{ marginBottom: 12 }} message="保守只读安全边界" description={SQL_HINT} />
      {reports.loading ? <LoadingState /> : null}
      {reports.error ? <ErrorState message={reports.error} requestId={reports.requestId} onRetry={reports.reload} /> : null}
      {!reports.loading && !reports.error && items.length === 0 ? (
        <Empty description="还没有自定义 SQL 报表">
          {canWrite ? (
            <Button type="primary" onClick={openCreate}>
              创建 SQL 报表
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
            <Tag>{lastRun.result.row_count} 行</Tag>
            {lastRun.result.truncated ? <Tag color="warning">已截断（上限 1000 行）</Tag> : null}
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
        title={editing ? '编辑 SQL 报表' : '创建 SQL 报表'}
        open={open}
        onCancel={() => setOpen(false)}
        onOk={() => form.submit()}
        destroyOnHidden
        width={640}
      >
        <Form form={form} layout="vertical" onFinish={(values) => void submit(values)}>
          <Form.Item label="名称" name="name" rules={[{ required: true, message: '请输入名称' }]}>
            <Input />
          </Form.Item>
          <Form.Item label="描述" name="description">
            <Input />
          </Form.Item>
          <Form.Item label="只读 SQL" name="sql" rules={[{ required: true, message: '请输入 SQL' }]}>
            <Input.TextArea rows={5} placeholder="SELECT id, name FROM assets WHERE tenant_id = :tenant_id" />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}
