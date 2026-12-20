import { useConfirm } from '../hooks/useConfirm';
import { useI18n } from '../i18n';
import { DataTable, EntityRef, PageHeader, StatusBadge } from '../ui';
import { PlusOutlined } from '@ant-design/icons';
import { Button, Card, Form, Input, InputNumber, Select, Switch } from 'antd';
import { useMemo, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { useApiData, useApiMessage } from './pageUtils';
import type { Account, Asset, JobDefinition, JobExecution, JobPlaybook, JobVariable, ListResponse } from './types';

type PlaybookForm = { name: string; filename: string; content: string };
type VariableForm = { name: string; extra_vars_json: string };
type JobForm = {
  name: string;
  kind: 'playbook' | 'adhoc';
  playbook_id?: number;
  adhoc_args?: string;
  target_asset_ids: number[];
  extra_var_names?: string[];
  runas_account_id?: number | null;
  interval_seconds?: number | null;
  check_mode: boolean;
  enabled: boolean;
};

export function JobsPage() {
  const { confirmLocal } = useConfirm();
  const { t } = useI18n();
  const { api } = useAuth();
  const toast = useApiMessage();
  const [playbookForm] = Form.useForm<PlaybookForm>();
  const [variableForm] = Form.useForm<VariableForm>();
  const [jobForm] = Form.useForm<JobForm>();
  const kind = Form.useWatch('kind', jobForm) ?? 'playbook';
  const [creatingPlaybook, setCreatingPlaybook] = useState(false);
  const [creatingVariable, setCreatingVariable] = useState(false);
  const [creatingJob, setCreatingJob] = useState(false);
  const [runningId, setRunningId] = useState<number | null>(null);
  const [ticking, setTicking] = useState(false);

  const playbooks = useApiData(() => api.get<ListResponse<JobPlaybook>>('/api/v1/job-center/playbooks/'), []);
  const variables = useApiData(() => api.get<ListResponse<JobVariable>>('/api/v1/job-center/variables/'), []);
  const jobs = useApiData(() => api.get<ListResponse<JobDefinition>>('/api/v1/job-center/jobs/'), []);
  const executions = useApiData(() => api.get<ListResponse<JobExecution>>('/api/v1/job-center/executions/'), []);
  const assets = useApiData(() => api.get<Asset[]>('/api/v1/assets/'), []);
  const accounts = useApiData(() => api.get<ListResponse<Account>>('/api/v1/accounts/'), []);

  const assetOptions = useMemo(
    () => (assets.data ?? []).map((item) => ({ label: `${item.name} (${item.address})`, value: item.id })),
    [assets.data]
  );
  const accountOptions = useMemo(
    () => (accounts.data?.items ?? []).map((item) => ({ label: `${item.username}#${item.id}`, value: item.id })),
    [accounts.data]
  );

  const createPlaybook = async (values: PlaybookForm) => {
    setCreatingPlaybook(true);
    try {
      await api.post('/api/v1/job-center/playbooks/', values);
      toast.success(t('console.jobs.playbookCreated'));
      playbookForm.resetFields();
      playbooks.reload();
    } catch (err) {
      toast.error(err);
    } finally {
      setCreatingPlaybook(false);
    }
  };

  const createVariable = async (values: VariableForm) => {
    setCreatingVariable(true);
    try {
      const extra_vars = JSON.parse(values.extra_vars_json || '{}') as Record<string, unknown>;
      await api.post('/api/v1/job-center/variables/', { name: values.name, extra_vars });
      toast.success(t('console.jobs.variableCreated'));
      variableForm.resetFields();
      variables.reload();
    } catch (err) {
      toast.error(err);
    } finally {
      setCreatingVariable(false);
    }
  };

  const createJob = async (values: JobForm) => {
    setCreatingJob(true);
    try {
      await api.post('/api/v1/job-center/jobs/', {
        name: values.name,
        kind: values.kind,
        playbook_id: values.kind === 'playbook' ? values.playbook_id : null,
        adhoc_module: 'command',
        adhoc_args: values.kind === 'adhoc' ? values.adhoc_args ?? '' : '',
        target_asset_ids: values.target_asset_ids,
        extra_var_names: values.extra_var_names ?? [],
        runas_account_id: values.runas_account_id || null,
        interval_seconds: values.interval_seconds || null,
        check_mode: values.check_mode,
        enabled: values.enabled
      });
      toast.success(t('console.jobs.created'));
      jobForm.resetFields();
      jobForm.setFieldsValue({ kind: 'playbook', check_mode: false, enabled: true });
      jobs.reload();
    } catch (err) {
      toast.error(err);
    } finally {
      setCreatingJob(false);
    }
  };

  const runJob = (job: JobDefinition) => confirmLocal({
    title: t('console.jobs.runNow'), description: job.name,
    impacts: [job.check_mode ? t('console.jobs.dry') : t('console.jobs.execute'),
      job.target_asset_ids.join(', '), job.adhoc_args || job.kind],
    onConfirm: async () => {
      setRunningId(job.id);
      try {
        await api.post(`/api/v1/job-center/jobs/${job.id}/run`, {});
        toast.success(t('console.jobs.queued'));
        executions.reload();
      } finally {
        setRunningId(null);
      }
    }
  });

  const tickScheduler = () => confirmLocal({
    title: t('console.jobs.run'), description: t('console.jobs.tickImpact'),
    onConfirm: async () => {
      setTicking(true);
      try {
        const result = await api.post<{ queued: number }>('/api/v1/job-center/scheduler/tick', {});
        toast.success(t('console.jobs.scheduled', { count: result.queued }));
        executions.reload();
        jobs.reload();
      } finally {
        setTicking(false);
      }
    }
  });

  return (
    <section className="jg-page jg-jobs">
      <PageHeader title={t('nav.menu.jobs')} subtitle={t('console.jobs.subtitle')}
        actions={<Button onClick={tickScheduler} loading={ticking}>{t('console.jobs.run')}</Button>} />

      <Card title={t('console.jobs.playbooks')}>
        <Form form={playbookForm} layout="inline" onFinish={(values) => void createPlaybook(values)} style={{ marginBottom: 16 }}>
          <Form.Item name="name" rules={[{ required: true, message: t('common.form.name') }]}>
            <Input placeholder={t('common.table.name')} />
          </Form.Item>
          <Form.Item name="filename" rules={[{ required: true, message: t('console.jobs.filenameRequired') }]}>
            <Input placeholder="linux-baseline.yml" />
          </Form.Item>
          <Form.Item name="content" rules={[{ required: true, message: t('console.jobs.yamlRequired') }]}>
            <Input.TextArea placeholder="---" rows={1} style={{ width: 280 }} />
          </Form.Item>
          <Form.Item>
            <Button htmlType="submit" type="primary" icon={<PlusOutlined aria-hidden />} loading={creatingPlaybook}>
              {t('console.jobs.createPlaybook')}
            </Button>
          </Form.Item>
        </Form>
        <DataTable
          empty={{ title: t('console.jobs.playbooksEmpty'), description: t('console.jobs.playbooksHint') }}
          rowKey="id" dataSource={playbooks.data?.items ?? []}
          loading={playbooks.loading} error={playbooks.error} errorRequestId={playbooks.requestId} onRefresh={playbooks.reload}
          columns={[
            { title: t('common.table.name'), dataIndex: 'name' },
            { title: t('console.jobs.filename'), dataIndex: 'filename' }
          ]}
        />
      </Card>

      <Card title={t('console.jobs.variables')}>
        <Form form={variableForm} layout="inline" onFinish={(values) => void createVariable(values)} style={{ marginBottom: 16 }}>
          <Form.Item name="name" rules={[{ required: true, message: t('console.jobs.variableRequired') }]}>
            <Input placeholder="region" />
          </Form.Item>
          <Form.Item name="extra_vars_json" initialValue="{}" rules={[{ required: true, message: t('console.jobs.jsonRequired') }]}>
            <Input.TextArea placeholder='{"region":"ap-east"}' rows={1} style={{ width: 320 }} />
          </Form.Item>
          <Form.Item>
            <Button htmlType="submit" type="primary" loading={creatingVariable}>
              {t('console.jobs.createVariable')}
            </Button>
          </Form.Item>
        </Form>
        <DataTable
          empty={{ title: t('console.jobs.variablesEmpty'), description: t('console.jobs.variablesHint') }}
          rowKey="id" dataSource={variables.data?.items ?? []}
          loading={variables.loading} error={variables.error} errorRequestId={variables.requestId} onRefresh={variables.reload}
          columns={[
            { title: t('common.table.name'), dataIndex: 'name' },
            {
              title: t('console.jobs.extra'),
              dataIndex: 'extra_vars',
              render: (value: Record<string, unknown>) => JSON.stringify(value)
            }
          ]}
        />
      </Card>

      <Card title={t('console.jobs.jobs')}>
        <Form
          form={jobForm}
          layout="inline"
          initialValues={{ kind: 'playbook', check_mode: false, enabled: true }}
          onFinish={(values) => void createJob(values)}
          style={{ marginBottom: 16 }}
        >
          <Form.Item name="name" rules={[{ required: true, message: t('console.jobs.nameRequired') }]}>
            <Input placeholder={t('console.jobs.name')} />
          </Form.Item>
          <Form.Item name="kind">
            <Select
              style={{ minWidth: 160 }}
              options={[
                { value: 'playbook', label: 'Playbook' },
                { value: 'adhoc', label: t('console.jobs.adhoc') }
              ]}
            />
          </Form.Item>
          {kind === 'playbook' ? (
            <Form.Item name="playbook_id" rules={[{ required: true, message: t('console.jobs.playbookRequired') }]}>
              <Select
                placeholder="Playbook"
                style={{ width: 180 }}
                options={(playbooks.data?.items ?? []).map((item) => ({ label: item.name, value: item.id }))}
              />
            </Form.Item>
          ) : (
            <Form.Item name="adhoc_args" rules={[{ required: true, message: t('console.jobs.argsRequired') }]}>
              <Input placeholder="uptime" />
            </Form.Item>
          )}
          <Form.Item name="target_asset_ids" rules={[{ required: true, message: t('console.jobs.targetRequired') }]}>
            <Select mode="multiple" placeholder={t('console.jobs.assets')} style={{ minWidth: 200 }} options={assetOptions} />
          </Form.Item>
          <Form.Item name="extra_var_names">
            <Select
              mode="multiple"
              placeholder={t('console.jobs.vars')}
              style={{ minWidth: 140 }}
              options={(variables.data?.items ?? []).map((item) => ({ label: item.name, value: item.name }))}
            />
          </Form.Item>
          <Form.Item name="runas_account_id">
            <Select allowClear placeholder={t('console.jobs.runAs')} style={{ width: 160 }} options={accountOptions} />
          </Form.Item>
          <Form.Item name="interval_seconds">
            <InputNumber min={60} style={{ minWidth: 160 }} placeholder={t('console.jobs.seconds')} />
          </Form.Item>
          <Form.Item name="check_mode" valuePropName="checked">
            <Switch checkedChildren={t('console.jobs.dry')} unCheckedChildren={t('console.jobs.execute')} />
          </Form.Item>
          <Form.Item name="enabled" valuePropName="checked">
            <Switch checkedChildren={t('console.jobs.enabled')} unCheckedChildren={t('console.jobs.disabled')} />
          </Form.Item>
          <Form.Item>
            <Button htmlType="submit" type="primary" loading={creatingJob}>
              {t('console.jobs.create')}
            </Button>
          </Form.Item>
        </Form>
        <DataTable
          empty={{ title: t('console.jobs.jobsEmpty'), description: t('console.jobs.jobsHint') }}
          rowKey="id" dataSource={jobs.data?.items ?? []}
          loading={jobs.loading} error={jobs.error} errorRequestId={jobs.requestId} onRefresh={jobs.reload}
          columns={[
            { title: t('common.table.name'), dataIndex: 'name' },
            { title: t('common.table.type'), dataIndex: 'kind', render: kind => kind === 'adhoc' ? t('console.jobs.adhoc') : 'Playbook' },
            {
              title: t('console.jobs.targets'),
              dataIndex: 'target_asset_ids',
              render: (ids: number[]) => ids.join(', ')
            },
            {
              title: t('console.jobs.interval'),
              dataIndex: 'interval_seconds',
              render: (value: number | null) => value ?? t('console.jobs.once')
            },
            {
              title: t('common.table.status'),
              dataIndex: 'enabled',
              render: (enabled: boolean) => <StatusBadge domain="job" status={enabled} />
            },
            {
              title: t('common.table.action'), fixed: 'right',
              render: (_: unknown, job: JobDefinition) => (
                <Button type="link" size="small" onClick={() => void runJob(job)} loading={runningId === job.id}>
                  {t('console.jobs.runNow')}
                </Button>
              )
            }
          ]}
        />
      </Card>

      <Card title={t('console.jobs.executions')}>
        <DataTable
          empty={{ title: t('console.jobs.executionsEmpty'), description: t('console.jobs.executionsHint') }}
          rowKey="id" dataSource={executions.data?.items ?? []}
          loading={executions.loading} error={executions.error} errorRequestId={executions.requestId} onRefresh={executions.reload}
          columns={[
            { title: t('console.jobs.jobId'), dataIndex: 'job_id', render: id => <EntityRef id={id} kind="job" /> },
            { title: t('console.jobs.id'), dataIndex: 'message_id' },
            { title: t('common.table.status'), dataIndex: 'status', render: (value: string) => <StatusBadge domain="job" status={value} /> },
            { title: t('console.jobs.error'), dataIndex: 'error_code' }
          ]}
        />
      </Card>
    </section>
  );
}
