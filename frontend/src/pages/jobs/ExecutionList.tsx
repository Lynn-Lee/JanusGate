import { Button, Descriptions, Select, Switch, Typography } from 'antd';
import { useState } from 'react';
import { Link } from 'react-router-dom';
import { fetchAllDirectoryUsers } from '../../api/directory';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { CopyId, DataState, DataTable, DetailDrawer, EntityRef, FilterBar, Overlay, StatusBadge, TimeText } from '../../ui';
import { useApiData } from '../pageUtils';
import { tableState, useResource, type QueryState } from '../queries';
import { QueryBlock } from '../QueryBlock';
import type { JobDefinition, JobExecution } from '../types';

type Detail = JobExecution & {
  stdout: string | null; stderr: string | null; started_at: string | null;
  finished_at: string | null; exit_code: number | null
};

function Output({ id }: { id: number }) {
  const { t } = useI18n();
  const query = useResource<Detail>('/api/v1/job-center/executions/' + id);
  const row = query.data;
  const text = '[stdout]\n' + (row?.stdout ?? '') + '\n[stderr]\n' + (row?.stderr ?? '');
  const download = () => {
    const url = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }));
    const link = document.createElement('a');
    link.href = url;
    link.download = 'execution-' + id + '.log';
    link.click();
    URL.revokeObjectURL(url);
  };
  return <QueryBlock query={query}>
    {row && <>
      <Descriptions column={1}>
        <Descriptions.Item label={t('common.table.status')}><StatusBadge domain="job" status={row.status} /></Descriptions.Item>
        <Descriptions.Item label={t('common.table.startedAt')}><TimeText value={row.started_at} /></Descriptions.Item>
        <Descriptions.Item label={t('common.table.finishedAt')}><TimeText value={row.finished_at} /></Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.exitCode')}>{row.exit_code ?? '—'}</Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.error')}>{row.error_code || '—'}</Descriptions.Item>
      </Descriptions>
      {row.stdout || row.stderr ? <>
        <div className="jg-row">
          <Typography.Text copyable={{ text }}>stdout / stderr</Typography.Text>
          <Button onClick={download}>{t('common.actions.download')}</Button>
        </div>
        <pre className="jg-job-output jg-mono">{row.stdout}<span className="jg-job-output-error">{'\n'}{row.stderr}</span></pre>
      </> : <DataState variant="empty" compact title={t('console.jobs.noOutput')}
        action={<Link to="/console/audits?tab=job">{t('console.jobs.openAuditLogs')}</Link>} />}
    </>}
  </QueryBlock>;
}

export function ExecutionList({ jobs, items, query, auto, setAuto }: {
  jobs: JobDefinition[]; items: JobExecution[]; query: QueryState; auto?: boolean; setAuto?: (enabled: boolean) => void
}) {
  const { t } = useI18n();
  const { api } = useAuth();
  const directory = useApiData(() => fetchAllDirectoryUsers(api), []);
  const [selected, select] = useState<JobExecution>();
  const [job, choose] = useState<number>();
  const [status, filter] = useState<string>();
  const name = (id: number) => <EntityRef kind="job" id={id} name={jobs.find(item => item.id === id)?.name} />;
  const actor = (id: string) => <EntityRef kind="user" id={id} name={directory.data?.items.find(item => String(item.id) === id)?.username} />;
  const message = (id: string) => <span className="jg-mono">{id}<CopyId id={id} /></span>;
  return <>
    <DataTable rowKey="id" {...tableState(query)} empty={{ title: t('console.jobs.executionsEmpty') }}
      dataSource={items.filter(row => (!job || row.job_id === job) && (!status || row.status === status))}
      filters={setAuto && <FilterBar label={t('console.jobs.executions')}>
        <Select allowClear className="jg-filter-field" aria-label={t('console.jobs.name')} placeholder={t('console.jobs.name')}
          options={jobs.map(item => ({ value: item.id, label: item.name }))} onChange={choose} />
        <Select allowClear className="jg-filter-field" aria-label={t('common.table.status')} placeholder={t('common.table.status')}
          options={(['queued', 'running', 'completed', 'failed'] as const).map(value => ({ value, label: t(`status.job.${value}`) }))}
          onChange={filter} />
        <Switch aria-label={t('console.jobs.refresh')} checked={auto} onChange={setAuto} />{t('console.jobs.refresh')}
      </FilterBar>} columns={[
        { title: t('console.jobs.id'), dataIndex: 'message_id', render: message },
        { title: t('console.jobs.jobId'), dataIndex: 'job_id', render: name },
        { title: t('common.table.user'), dataIndex: 'requested_by', render: actor },
        { title: t('common.table.status'), dataIndex: 'status', render: value => <StatusBadge domain="job" status={value} /> },
        { title: t('console.jobs.queuedAt'), dataIndex: 'queued_at', render: value => <TimeText value={value} /> },
        { title: t('console.jobs.error'), className: 'jg-mono', dataIndex: 'error_code', render: value => value ?? '—' },
        { title: t('common.table.action'), render: (_, row) => <Button type="link" onClick={() => select(row)}>{t('common.actions.details')}</Button> }
      ]} />
    <Overlay value={selected}>{row => <DetailDrawer title={t('console.jobs.executionDetail')} width={640} onClose={() => select(undefined)}>
      <Descriptions column={1}>
        <Descriptions.Item label={t('console.jobs.name')}>{name(row.job_id)}</Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.id')}>{message(row.message_id)}</Descriptions.Item>
        <Descriptions.Item label={t('common.table.user')}>{actor(row.requested_by)}</Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.queuedAt')}><TimeText value={row.queued_at} /></Descriptions.Item>
      </Descriptions>
      <Output key={row.id} id={row.id} />
    </DetailDrawer>}</Overlay>
  </>;
}
