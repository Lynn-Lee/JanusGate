import { useConfirm } from '../hooks/useConfirm';
import { useI18n } from '../i18n';
import { DataTable, EntityRef, PageHeader, StatusBadge } from '../ui';
import { PlusOutlined } from '@ant-design/icons';
import { Button, Card, Form, Input, InputNumber, Select, Switch } from 'antd';
import { useMemo, useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { getErrorMessage, useApiData, useApiMessage } from './pageUtils';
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
      toast.success('已创建 Playbook');
      playbookForm.resetFields();
      playbooks.reload();
    } catch (err) {
      toast.error(getErrorMessage(err));
    } finally {
      setCreatingPlaybook(false);
    }
  };

  const createVariable = async (values: VariableForm) => {
    setCreatingVariable(true);
    try {
      const extra_vars = JSON.parse(values.extra_vars_json || '{}') as Record<string, unknown>;
      await api.post('/api/v1/job-center/variables/', { name: values.name, extra_vars });
      toast.success('已创建变量');
      variableForm.resetFields();
      variables.reload();
    } catch (err) {
      toast.error(getErrorMessage(err));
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
      toast.success('已创建作业');
      jobForm.resetFields();
      jobForm.setFieldsValue({ kind: 'playbook', check_mode: false, enabled: true });
      jobs.reload();
    } catch (err) {
      toast.error(getErrorMessage(err));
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
        toast.success('已入队');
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
        toast.success(`已调度 ${result.queued} 个到期作业`);
        executions.reload();
        jobs.reload();
      } finally {
        setTicking(false);
      }
    }
  });

  return (
    <section className="jg-page">
      <PageHeader title={t('nav.menu.jobs')} subtitle={t('console.jobs.subtitle')}
        actions={<Button onClick={tickScheduler} loading={ticking}>{t('console.jobs.run')}</Button>} />

      <Card title="Playbook 目录">
        <Form form={playbookForm} layout="inline" onFinish={(values) => void createPlaybook(values)} style={{ marginBottom: 16 }}>
          <Form.Item name="name" rules={[{ required: true, message: '请输入名称' }]}>
            <Input placeholder="名称" />
          </Form.Item>
          <Form.Item name="filename" rules={[{ required: true, message: '请输入文件名' }]}>
            <Input placeholder="linux-baseline.yml" />
          </Form.Item>
          <Form.Item name="content" rules={[{ required: true, message: '请输入 YAML' }]}>
            <Input.TextArea placeholder="---" rows={1} style={{ width: 280 }} />
          </Form.Item>
          <Form.Item>
            <Button htmlType="submit" type="primary" icon={<PlusOutlined aria-hidden />} loading={creatingPlaybook}>
              创建 Playbook
            </Button>
          </Form.Item>
        </Form>
        <DataTable
          rowKey="id" dataSource={playbooks.data?.items ?? []}
          loading={playbooks.loading} error={playbooks.error} errorRequestId={playbooks.requestId} onRefresh={playbooks.reload}
          columns={[
            { title: t('common.table.name'), dataIndex: 'name' },
            { title: '文件名', dataIndex: 'filename' }
          ]}
        />
      </Card>

      <Card title="作业变量">
        <Form form={variableForm} layout="inline" onFinish={(values) => void createVariable(values)} style={{ marginBottom: 16 }}>
          <Form.Item name="name" rules={[{ required: true, message: '请输入变量名' }]}>
            <Input placeholder="region" />
          </Form.Item>
          <Form.Item name="extra_vars_json" initialValue="{}" rules={[{ required: true, message: '请输入 JSON' }]}>
            <Input.TextArea placeholder='{"region":"ap-east"}' rows={1} style={{ width: 320 }} />
          </Form.Item>
          <Form.Item>
            <Button htmlType="submit" type="primary" loading={creatingVariable}>
              创建变量
            </Button>
          </Form.Item>
        </Form>
        <DataTable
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

      <Card title="作业">
        <Form
          form={jobForm}
          layout="inline"
          initialValues={{ kind: 'playbook', check_mode: false, enabled: true }}
          onFinish={(values) => void createJob(values)}
          style={{ marginBottom: 16 }}
        >
          <Form.Item name="name" rules={[{ required: true, message: '请输入作业名' }]}>
            <Input placeholder="作业名" />
          </Form.Item>
          <Form.Item name="kind">
            <Select
              style={{ width: 120 }}
              options={[
                { value: 'playbook', label: 'Playbook' },
                { value: 'adhoc', label: '临时命令' }
              ]}
            />
          </Form.Item>
          {kind === 'playbook' ? (
            <Form.Item name="playbook_id" rules={[{ required: true, message: '请选择 Playbook' }]}>
              <Select
                placeholder="Playbook"
                style={{ width: 180 }}
                options={(playbooks.data?.items ?? []).map((item) => ({ label: item.name, value: item.id }))}
              />
            </Form.Item>
          ) : (
            <Form.Item name="adhoc_args" rules={[{ required: true, message: '请输入 command 参数' }]}>
              <Input placeholder="uptime" />
            </Form.Item>
          )}
          <Form.Item name="target_asset_ids" rules={[{ required: true, message: '请选择目标资产' }]}>
            <Select mode="multiple" placeholder="目标资产" style={{ minWidth: 200 }} options={assetOptions} />
          </Form.Item>
          <Form.Item name="extra_var_names">
            <Select
              mode="multiple"
              placeholder="变量"
              style={{ minWidth: 140 }}
              options={(variables.data?.items ?? []).map((item) => ({ label: item.name, value: item.name }))}
            />
          </Form.Item>
          <Form.Item name="runas_account_id">
            <Select allowClear placeholder={t('console.jobs.runAs')} style={{ width: 160 }} options={accountOptions} />
          </Form.Item>
          <Form.Item name="interval_seconds">
            <InputNumber min={60} placeholder="周期秒" />
          </Form.Item>
          <Form.Item name="check_mode" valuePropName="checked">
            <Switch checkedChildren={t('console.jobs.dry')} unCheckedChildren={t('console.jobs.execute')} />
          </Form.Item>
          <Form.Item name="enabled" valuePropName="checked">
            <Switch checkedChildren="启用" unCheckedChildren="停用" />
          </Form.Item>
          <Form.Item>
            <Button htmlType="submit" type="primary" loading={creatingJob}>
              创建作业
            </Button>
          </Form.Item>
        </Form>
        <DataTable
          rowKey="id" dataSource={jobs.data?.items ?? []}
          loading={jobs.loading} error={jobs.error} errorRequestId={jobs.requestId} onRefresh={jobs.reload}
          columns={[
            { title: t('common.table.name'), dataIndex: 'name' },
            { title: '类型', dataIndex: 'kind', render: kind => kind === 'adhoc' ? '临时命令' : 'Playbook' },
            {
              title: '目标',
              dataIndex: 'target_asset_ids',
              render: (ids: number[]) => ids.join(', ')
            },
            {
              title: '周期',
              dataIndex: 'interval_seconds',
              render: (value: number | null) => value ?? '一次性'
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

      <Card title="执行记录">
        <DataTable
          rowKey="id" dataSource={executions.data?.items ?? []}
          loading={executions.loading} error={executions.error} errorRequestId={executions.requestId} onRefresh={executions.reload}
          columns={[
            { title: '作业 ID', dataIndex: 'job_id', render: id => <EntityRef id={id} kind="job" /> },
            { title: t('console.jobs.id'), dataIndex: 'message_id' },
            { title: t('common.table.status'), dataIndex: 'status', render: (value: string) => <StatusBadge domain="job" status={value} /> },
            { title: '错误码', dataIndex: 'error_code' }
          ]}
        />
      </Card>
    </section>
  );
}
