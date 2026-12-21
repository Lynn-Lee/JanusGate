import { Button, Card, Typography } from 'antd';
import type { ColumnsType } from 'antd/es/table';
import { useMemo, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { DataState, DataTable } from '../../ui';
import { useApiData, useApiMessage } from '../pageUtils';

type ReportRecord = {
  id: number | null;
  name: string;
  template_key: string;
  description: string;
  builtin: boolean;
};
type ReportList = { items: ReportRecord[]; total: number };
type ReportRun = { template_key: string; result: Record<string, unknown> };

export function GovernanceReportCard() {
  const { t } = useI18n();
  const { api } = useAuth();
  const messages = useApiMessage();
  const reports = useApiData(() => api.get<ReportList>('/api/v1/governance/reports'), []);
  const [runningKey, setRunningKey] = useState<string | null>(null);
  const [lastRun, setLastRun] = useState<ReportRun | null>(null);
  const items = reports.data?.items ?? [];

  const columns = useMemo<ColumnsType<ReportRecord>>(
    () => [
      { title: t('common.table.name'), dataIndex: 'name' },
      { title: t('console.reports.template'), dataIndex: 'template_key' },
      {
        title: t('common.table.type'),
        render: (_: unknown, record: ReportRecord) => (record.builtin ? t('console.reports.builtin') : t('console.reports.saved'))
      },
      {
        title: t('common.table.action'),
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
                  messages.success(t('console.reports.generated'));
                })
                .catch((error: unknown) => messages.error(error))
                .finally(() => setRunningKey(null));
            }}
          >
            {t('console.reports.run')}
          </Button>
        )
      }
    ],
    [api, messages, runningKey, t]
  );

  return (
    <Card title={t('console.reports.title')}>
      {reports.loading ? <DataState variant="loading" /> : null}
      {reports.error ? <DataState variant="error" message={reports.error} requestId={reports.requestId} onRetry={reports.reload} /> : null}
      {!reports.loading && !reports.error ? (
        <DataTable rowKey={(row) => `${row.template_key}-${row.id ?? 'builtin'}`} pagination={false} dataSource={items} columns={columns} />
      ) : null}
      {lastRun ? (
        <Typography.Paragraph copyable className="jg-spaced">
          {String(lastRun.result.report_signature ?? lastRun.result.total ?? lastRun.template_key)}
        </Typography.Paragraph>
      ) : null}
    </Card>
  );
}
