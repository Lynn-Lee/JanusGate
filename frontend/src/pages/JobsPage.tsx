import { SectionTitle } from '../ui';
import { AssetSelect } from './assets/AssetSelect';
import { useAssetsById } from './assets/assetQueries';
import { MoreOutlined, PlusOutlined } from '@ant-design/icons';
import { Button, Descriptions, Dropdown, Form, Input, InputNumber, Select, Switch, Tabs, Tag, Tooltip } from 'antd';
import { useEffect, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { useConfirm } from '../hooks/useConfirm';
import { useI18n } from '../i18n';
import { useMedia } from '../theme/Preferences';
import { DataTable, DetailDrawer, EntityRef, Overlay, PageHeader, RowActions, StatusBadge, TimeText } from '../ui';
import { duration } from '../ui/duration';
import { Editor } from './console/Editor';
import { ExecutionList } from './jobs/ExecutionList';
import { Catalog } from './jobs/Catalog';
import { tableState, useAccess, useResource } from './queries';
import { useApiMessage } from './pageUtils';
import { useTab } from './useTab';
import type { Account, JobDefinition, JobExecution, JobPlaybook, JobVariable, ListResponse } from './types';

const base = '/api/v1/job-center/';
const required = [{ required: true }];
type Draft = Omit<JobDefinition, 'id' | 'next_run_at'>;

export function JobsPage() {
  const { t } = useI18n();
  const { can } = useAccess();
  const write = can('automation:write');
  const mobile = useMedia('(max-width: 767px)');
  const { api } = useAuth();
  const toast = useApiMessage();
  const { confirm, confirmAudited } = useConfirm();
  const [tab, change] = useTab(['jobs', 'executions', 'playbooks', 'variables']);
  const [editing, edit] = useState<JobDefinition | null>();
  const [selected, select] = useState<JobDefinition>();
  const [adding, add] = useState<'playbooks' | 'variables'>();
  const [auto, setAuto] = useState(false);
  const jobs = useResource<ListResponse<JobDefinition>>(base + 'jobs/');
  const executions = useResource<ListResponse<JobExecution>>((tab === 'executions' || !!selected) && base + 'executions/');
  const playbooks = useResource<ListResponse<JobPlaybook>>(base + 'playbooks/');
  const variables = useResource<ListResponse<JobVariable>>(base + 'variables/');
  const assets = useAssetsById(jobs.data?.items.flatMap(job => job.target_asset_ids) ?? []);
  const accounts = useResource<ListResponse<Account>>(tab === 'jobs' && '/api/v1/accounts/');
  const assetName = (id: number) => assets.data?.find(a => a.id === id)?.name ?? '#' + id;
  const accountName = (id: number | null) => accounts.data?.items.find(a => a.id === id)?.username;
  const targets = (job: JobDefinition, limit = job.target_asset_ids.length) => <div className="jg-row">
    {job.target_asset_ids.slice(0, limit).map(id => <EntityRef key={id} kind="asset" id={id} name={assetName(id)} />)}
    {job.target_asset_ids.length > limit && <Tooltip title={job.target_asset_ids.slice(limit).map(assetName).join(', ')}>
      <Tag>+{job.target_asset_ids.length - limit}</Tag></Tooltip>}
  </div>;
  const period = (seconds: number | null) => seconds ? t('console.jobs.every', { duration: duration(seconds, t) }) : t('console.jobs.manual');
  const kind = (job: JobDefinition) => job.kind === 'playbook' ? 'Playbook' : t('console.jobs.adhoc');
  const list = jobs.data?.items ?? [];
  const logs = executions.data?.items ?? [];
  const { reload } = executions;
  useEffect(() => {
    if (!auto || tab !== 'executions') return;
    const timer = window.setInterval(reload, 15000);
    return () => window.clearInterval(timer);
  }, [auto, tab, reload]);

  const run = (job: JobDefinition) => confirm({
    title: t('console.jobs.runNow'), description: job.name,
    impacts: [job.check_mode ? t('console.jobs.dry') : t('console.jobs.execute'),
      job.target_asset_ids.map(assetName).join(', '), job.adhoc_args || kind(job)],
    onConfirm: async () => {
      await api.post(base + 'jobs/' + job.id + '/run', {});
      toast.success(t('console.jobs.queued'));
      executions.reload();
    }
  });
  const tick = () => confirm({
    title: t('console.jobs.manualTick'), description: t('console.jobs.tickImpact'),
    onConfirm: async () => {
      const result = await api.post<{ queued: number }>(base + 'scheduler/tick', {});
      toast.success(t('console.jobs.scheduled', { count: result.queued }));
      executions.reload();
      jobs.reload();
    }
  });
  const actions = (job: JobDefinition) => {
    const path = base + 'jobs/' + job.id;
    const toggle = t(job.enabled ? 'common.actions.disable' : 'common.actions.enable');
    return <RowActions actions={[
      ...(write ? [{ label: t('console.jobs.runNow'), disabled: !job.enabled, onClick: () => run(job) }] : []),
      { label: t('common.actions.details'), onClick: () => select(job) },
      ...(write ? [
        { label: t('common.actions.edit'), onClick: () => edit(job) },
        { label: toggle, onClick: () => confirm({ title: toggle, description: job.name,
          onConfirm: async () => { await api.patch(path, { enabled: !job.enabled }); jobs.reload(); } }) },
        { label: t('common.actions.delete'), danger: true, onClick: () => confirmAudited({
          title: t('common.actions.delete'), description: job.name,
          onConfirm: async ({ reason }) => { await api.delete(path, reason); jobs.reload(); }
        }) }
      ] : [])
    ]} />;
  };
  const tabs = [
    { key: 'jobs', label: t('console.jobs.tabJobs') }, { key: 'executions', label: t('console.jobs.tabExecutions') },
    { key: 'playbooks', label: t('console.jobs.tabPlaybooks') }, { key: 'variables', label: t('console.jobs.tabVariables') }
  ];
  return <section className="jg-page jg-jobs">
    <PageHeader title={t('nav.menu.jobs')} subtitle={t('console.jobs.subtitle')} actions={write && <>
      {tab !== 'executions' && <Button type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => tab === 'jobs' ? edit(null) : add(tab)}>
        {t(tab === 'jobs' ? 'console.jobs.newJob' : tab === 'playbooks' ? 'console.jobs.createPlaybook' : 'console.jobs.createVariable')}
      </Button>}
      <Dropdown trigger={['click']} menu={{ items: [{ key: 'tick', label: t('console.jobs.manualTick'), onClick: () => void tick() }] }}>
        <Button icon={<MoreOutlined />} aria-label={t('common.actions.more')} />
      </Dropdown>
    </>} footer={<Tabs items={tabs} activeKey={tab} onChange={change} />} />
    {tab === 'jobs' && <DataTable rowKey="id" dataSource={list} {...tableState(jobs)}
      className="jg-job-definitions" tableLayout="fixed" scroll={{ x: 1152 }}
      empty={{ title: t('console.jobs.jobsEmpty'), description: t('console.jobs.jobsHint') }} columns={[
        { priority: 'essential', title: t('common.table.name'), render: (_, job) => <EntityRef kind="job" name={job.name} id={job.id} onClick={() => select(job)} /> },
        { title: t('common.table.type'), width: 100, render: (_, job) => <Tag>{kind(job)}</Tag> },
        { title: t('console.jobs.assets'), render: (_, job) => targets(job, 2) },
        { priority: 'optional', title: t('console.jobs.runAs'), dataIndex: 'runas_account_id', render: id => <EntityRef kind="account" id={id} name={accountName(id)} /> },
        { title: t('console.jobs.interval'), dataIndex: 'interval_seconds', width: 116, ellipsis: true, render: period },
        { priority: 'optional', title: t('console.jobs.nextRun'), dataIndex: 'next_run_at', width: 176, render: value => <TimeText value={value} /> },
        { priority: 'optional', title: t('console.jobs.mode'), width: 96, render: (_, job) => <Tag>{t(job.check_mode ? 'console.jobs.dry' : 'console.jobs.execute')}</Tag> },
        { priority: 'essential', title: t('common.table.status'), dataIndex: 'enabled', width: 92, render: value => <StatusBadge domain="job" status={value} /> },
        { priority: 'essential', title: t('common.table.action'), width: 224, fixed: mobile ? false : 'right', render: (_, job) => actions(job) }
      ]} />}
    {tab === 'executions' && <ExecutionList jobs={list} items={logs} query={executions} auto={auto} setAuto={setAuto} />}
    {(tab === 'playbooks' || tab === 'variables') && <Catalog key={tab} tab={tab} write={write} creating={adding === tab}
      close={() => add(undefined)} query={tab === 'playbooks' ? playbooks : variables} />}
    <Overlay value={selected}>{job => <DetailDrawer title={job.name} onClose={() => select(undefined)}
      footer={write && <Button type="primary" disabled={!job.enabled} onClick={() => run(job)}>{t('console.jobs.runNow')}</Button>}>
      <Descriptions column={1}>
        <Descriptions.Item label={t('common.table.type')}>{kind(job)}</Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.assets')}>{targets(job)}</Descriptions.Item>
        <Descriptions.Item label={kind(job)}><code>{job.adhoc_args || playbooks.data?.items.find(item => item.id === job.playbook_id)?.name}</code></Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.vars')}>{job.extra_var_names?.join(', ') || '—'}</Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.interval')}>{period(job.interval_seconds)}</Descriptions.Item>
        <Descriptions.Item label={t('console.jobs.nextRun')}><TimeText value={job.next_run_at} /></Descriptions.Item>
      </Descriptions>
      <SectionTitle>{t('console.jobs.executions')}</SectionTitle>
      <ExecutionList jobs={list} items={logs.filter(row => row.job_id === job.id).slice(0, 10)} query={executions} />
    </DetailDrawer>}</Overlay>
    <Overlay value={editing}>{job => <Editor<Draft> title={t(job ? 'common.actions.edit' : 'console.jobs.newJob')}
      width={560} initial={job ?? { kind: 'playbook', enabled: true, check_mode: false }} onClose={() => edit(undefined)}
      onSave={async values => {
        const body = { ...values, playbook_id: values.kind === 'playbook' ? values.playbook_id : null,
          adhoc_module: 'command', adhoc_args: values.kind === 'adhoc' ? values.adhoc_args : '',
          extra_var_names: values.extra_var_names ?? [], runas_account_id: values.runas_account_id ?? null,
          interval_seconds: values.interval_seconds ?? null };
        if (job) await api.patch(base + 'jobs/' + job.id, body);
        else await api.post(base + 'jobs/', body);
        jobs.reload();
      }}>
      <Form.Item label={t('console.jobs.name')} name="name" rules={required}><Input maxLength={100} /></Form.Item>
      <Form.Item label={t('common.table.type')} name="kind" rules={required}>
        <Select options={[{ value: 'playbook', label: 'Playbook' }, { value: 'adhoc', label: t('console.jobs.adhoc') }]} />
      </Form.Item>
      <Form.Item noStyle dependencies={['kind']}>{form => form.getFieldValue('kind') === 'playbook'
        ? <Form.Item label="Playbook" name="playbook_id" rules={required}><Select options={playbooks.data?.items.map(p => ({ label: p.name, value: p.id }))} /></Form.Item>
        : <Form.Item label={t('common.table.command')} name="adhoc_args" rules={required}><Input maxLength={1024} /></Form.Item>}
      </Form.Item>
      <Form.Item label={t('console.jobs.assets')} name="target_asset_ids" rules={required}>
        <AssetSelect<number[]> mode="multiple" activeOnly />
      </Form.Item>
      <Form.Item label={t('console.jobs.runAs')} name="runas_account_id">
        <Select allowClear showSearch optionFilterProp="label" options={accounts.data?.items.map(a => ({ value: a.id, label: a.username + ' · ' + assetName(a.asset_id) }))} />
      </Form.Item>
      <Form.Item label={t('console.jobs.vars')} name="extra_var_names">
        <Select mode="multiple" options={variables.data?.items.map(v => ({ label: v.name, value: v.name }))} />
      </Form.Item>
      <Form.Item label={t('console.jobs.seconds')} name="interval_seconds"><InputNumber min={60} precision={0} /></Form.Item>
      <Form.Item label={t('console.jobs.dry')} name="check_mode" valuePropName="checked"><Switch /></Form.Item>
      <Form.Item label={t('console.jobs.enabled')} name="enabled" valuePropName="checked"><Switch /></Form.Item>
    </Editor>}</Overlay>
  </section>;
}
