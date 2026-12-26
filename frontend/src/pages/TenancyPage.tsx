import { PlusOutlined } from '@ant-design/icons';
import { Button, Descriptions, Form, Input, Select, Tabs, Tag } from 'antd';
import { useRef, useState } from 'react';
import { useConfirm } from '../hooks/useConfirm';
import { useApiMessage } from './pageUtils';
import { useAuth } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { DataTable, DetailDrawer, EntityRef, Overlay, PageHeader, StatusBadge } from '../ui';
import { Editor } from './console/Editor';
import { tableState, useAccess, useResource } from './queries';
import { useTab } from './useTab';
import type { ListResponse, Organization, Project, Team, TenantEntityStatus } from './types';

const keys = ['organizations', 'teams', 'projects'] as const;
type Entry = Organization | Team | Project;
type Draft = { id: string; name: string; organization_id?: string; team_id?: string };
const path = '/api/v1/tenancy/';
type Kind = typeof keys[number];
const scopes = { organizations: 'organization', teams: 'team', projects: 'project' } as const;
const statuses: TenantEntityStatus[] = ['active', 'disabled', 'suspended', 'archived'];
type SlugAvailability = {
  scope: typeof scopes[Kind]; slug: string; normalized_slug: string; available: boolean; reason: 'INVALID' | 'TAKEN' | null;
};
type EditValues = { name: string; domain?: string; quotas: string; status: TenantEntityStatus };
type Changes = Partial<Pick<EditValues, 'name' | 'status'>> & { domain?: string | null; quotas?: Organization['quotas'] };

function availableSlug(check: SlugAvailability | null, id: string) {
  return check?.available === true && check.slug === id && typeof check.normalized_slug === 'string'
    ? check.normalized_slug : '';
}

function parseQuotas(value: string): Organization['quotas'] {
  if (!value.trim()) return null;
  const quotas = JSON.parse(value);
  if (!quotas || typeof quotas !== 'object' || Array.isArray(quotas) || Object.keys(quotas).length > 20 ||
    !Object.entries(quotas).every(([key, n]) => /^\S{1,64}$/u.test(key) && typeof n === 'number' && Number.isSafeInteger(n) && n >= 0)) {
    throw new Error('Invalid quotas');
  }
  return quotas;
}

function TenantFormDrawer({ row, close, save }: {
  row: Entry; close: () => void; save: (changes: Changes) => Promise<boolean>
}) {
  const { t } = useI18n();
  const message = useApiMessage();
  const organization = !('organization_id' in row);
  const initial = { name: row.name, status: row.status as TenantEntityStatus,
    quotas: row.quotas ? JSON.stringify(row.quotas, null, 2) : '', domain: organization ? row.domain ?? '' : undefined };
  return <Editor<EditValues> title={t('common.actions.edit') + ' · ' + row.id} initial={initial} onClose={close}
    onSave={async values => {
      const changes: Changes = {};
      if (values.name.trim() !== row.name) changes.name = values.name.trim();
      if (values.status !== row.status) changes.status = values.status;
      const domain = values.domain?.trim() || null;
      if (organization && domain !== (row.domain ?? null)) changes.domain = domain;
      const quotas = parseQuotas(values.quotas);
      if (Object.keys(quotas ?? {}).length !== Object.keys(row.quotas ?? {}).length ||
          (quotas === null) !== (row.quotas == null) ||
          Object.entries(quotas ?? {}).some(([key, value]) => row.quotas?.[key] !== value)) changes.quotas = quotas;
      if (!Object.keys(changes).length) {
        message.error(t('console.tenancy.noChanges'));
        return false;
      }
      return save(changes);
    }}>
    <Form.Item name="name" label={t('common.table.name')} rules={[{ required: true, whitespace: true }]}><Input maxLength={120} /></Form.Item>
    {organization && <Form.Item name="domain" label={t('console.tenancy.domain')}><Input allowClear maxLength={255} /></Form.Item>}
    <Form.Item name="quotas" label={t('console.tenancy.quotas')} rules={[{ validator: async (_, value) => {
      try { parseQuotas(value); } catch { throw new Error(t('console.tenancy.invalidQuotas')); }
    } }]}>
      <Input.TextArea rows={4} placeholder='{"assets": 100}' />
    </Form.Item>
    <Form.Item name="status" label={t('common.table.status')}>
      <Select options={statuses.map(value => ({ value, label: t(`status.tenancy.${value}`) }))} />
    </Form.Item>
  </Editor>;
}

export function TenancyPage() {
  const { api } = useAuth();
  const { t } = useI18n();
  const { can } = useAccess();
  const [tab, change] = useTab(keys);
  const [creating, create] = useState<typeof tab>();
  const [editing, edit] = useState<{ key: Kind; row: Entry }>();
  const { confirmAudited } = useConfirm();
  const message = useApiMessage();
  const [available, setAvailable] = useState('');
  const slugCheck = useRef<Promise<SlugAvailability | null> | null>(null);
  const clearSlug = () => {
    slugCheck.current = null;
    setAvailable('');
  };
  const [detail, select] = useState<Entry>();
  const organizations = useResource<ListResponse<Organization>>(path + 'organizations');
  const teams = useResource<ListResponse<Team>>(path + 'teams');
  const projects = useResource<ListResponse<Project>>(path + 'projects');
  const queries = { organizations, teams, projects };
  const query = queries[tab];
  const update = async (key: Kind, row: Entry, changes: Changes) => {
    const patch = async (audit_reason?: string) => {
      await api.patch(path + key + '/' + encodeURIComponent(row.id), { ...changes, audit_reason });
      queries[key].reload();
    };
    if (changes.status && changes.status !== 'active') {
      const status = t(`status.tenancy.${changes.status}`);
      return confirmAudited({ title: status, description: t('console.tenancy.statusChange', { name: row.name, status }),
        impacts: [row.id], onConfirm: ({ reason }) => patch(reason) });
    }
    await patch();
    return true;
  };
  const labels = { organizations: t('console.tenancy.org'), teams: t('console.tenancy.team'), projects: t('console.tenancy.project') };
  const titles = { organizations: t('console.tenancy.createOrg'), teams: t('console.tenancy.createTeam'), projects: t('console.tenancy.createProject') };
  const orgs = organizations.data?.items ?? [];
  const groups = teams.data?.items ?? [];
  const option = (row: Entry) => ({ label: row.name, value: row.id });
  const name = (row: Entry) => <EntityRef kind={'team_id' in row ? 'project' : 'organization_id' in row ? 'user_group' : 'org'}
    name={row.name} id={row.id} showId />;
  const org = (row: Entry) => 'organization_id' in row && <EntityRef kind="org" id={row.organization_id}
    name={orgs.find(item => item.id === row.organization_id)?.name} />;
  const team = (row: Entry) => 'team_id' in row && <EntityRef kind="user_group" id={row.team_id}
    name={groups.find(item => item.id === row.team_id)?.name} />;
  const state = (row: Entry) => <StatusBadge domain="tenancy" status={row.status} />;
  const add = can('tenancy:write') && <Button type="primary" icon={<PlusOutlined aria-hidden />} onClick={() => create(tab)}>{titles[tab]}</Button>;

  return <section className="jg-page">
    <PageHeader title={t('nav.menu.tenancy')} subtitle={t('console.tenancy.subtitle')} actions={add}
      tags={keys.map(key => <Tag key={key}>{labels[key]} {queries[key].data?.total ?? '—'}</Tag>)}
      footer={<Tabs activeKey={tab} onChange={change} items={keys.map(key => ({ key, label: labels[key] }))} />} />
    <DataTable<Entry> key={tab} rowKey="id" dataSource={query.data?.items} {...tableState(query)}
      empty={{ title: t('common.state.empty'), action: add }} columns={[
        { title: t('common.table.name'), render: (_, row) => name(row) },
        { title: labels.organizations, hidden: tab === 'organizations', render: (_, row) => org(row) },
        { title: labels.teams, hidden: tab !== 'projects', render: (_, row) => team(row) },
        { title: t('common.table.status'), render: (_, row) => state(row) },
        { title: t('common.table.action'), render: (_, row) => <div className="jg-row">
          <Button type="link" onClick={() => select(row)}>{t('common.actions.details')}</Button>
          {can('tenancy:write') && <>
            <Button type="link" onClick={() => edit({ key: tab, row })}>{t('common.actions.edit')}</Button>
            <Button type="link" danger={row.status === 'active'} onClick={() => void update(tab, row,
              { status: row.status === 'active' ? 'disabled' : 'active' }).catch(message.error)}>
              {t(row.status === 'active' ? 'common.actions.disable' : 'common.actions.enable')}
            </Button>
          </>}
        </div> }
      ]} />
    <Overlay value={detail}>{row => <DetailDrawer width={480} title={t('common.actions.details')} onClose={() => select(undefined)}>
      <Descriptions column={1}>
        <Descriptions.Item label={t('common.table.name')}>{name(row)}</Descriptions.Item>
        {'organization_id' in row && <Descriptions.Item label={labels.organizations}>{org(row)}</Descriptions.Item>}
        {'team_id' in row && <Descriptions.Item label={labels.teams}>{team(row)}</Descriptions.Item>}
        <Descriptions.Item label={t('common.table.status')}>{state(row)}</Descriptions.Item>
        {'domain' in row && <Descriptions.Item label={t('console.tenancy.domain')}>{row.domain || '—'}</Descriptions.Item>}
        <Descriptions.Item label={t('console.tenancy.quotas')}>{row.quotas ? JSON.stringify(row.quotas) : '—'}</Descriptions.Item>
      </Descriptions>
    </DetailDrawer>}</Overlay>
    <Overlay value={editing}>{({ key, row }) => <TenantFormDrawer row={row} close={() => edit(undefined)}
      save={changes => update(key, row, changes)} />}</Overlay>
    <Overlay value={creating}>{key => <Editor<Draft> title={titles[key]} onClose={() => { clearSlug(); create(undefined); }}
      onValuesChange={(fields, form) => {
        if ('organization_id' in fields) form.resetFields(['team_id']);
        if (!('name' in fields)) clearSlug();
      }}
      onSave={async values => {
        const checked = await slugCheck.current;
        if (checked?.available === false) return false;
        await api.post(path + key, { ...values, id: availableSlug(checked, values.id) || values.id });
        queries[key].reload();
      }}>
      <Form.Item name="id" label="ID" dependencies={['organization_id', 'team_id']} hasFeedback validateFirst validateDebounce={350}
        extra={available && t('console.tenancy.available', { id: available })}
        rules={[{ required: true, whitespace: true }, form => ({ validator: async (_, value) => {
          const params = new URLSearchParams({ scope: scopes[key], slug: value });
          for (const field of ['organization_id', 'team_id']) {
            const id = form.getFieldValue(field);
            if (id) params.set(field, id);
          }
          // 预检不可用时由创建接口校验原始 ID。
          const check = api.request<SlugAvailability>(path + 'check-slug?' + params, {
            signal: AbortSignal.timeout(5000)
          }).catch(() => null);
          slugCheck.current = check;
          const result = await check;
          if (check !== slugCheck.current) return;
          setAvailable(availableSlug(result, value));
          if (result?.available === false) throw new Error(t(result.reason === 'TAKEN' ? 'console.tenancy.taken' : 'console.tenancy.invalid'));
        } })]}><Input maxLength={64} /></Form.Item>
      <Form.Item name="name" label={t('common.table.name')} rules={[{ required: true, whitespace: true }]}><Input maxLength={120} /></Form.Item>
      {key !== 'organizations' && <Form.Item name="organization_id" label={labels.organizations} rules={[{ required: true }]}>
        <Select showSearch optionFilterProp="label" options={orgs.map(option)} />
      </Form.Item>}
      {key === 'projects' && <Form.Item noStyle dependencies={['organization_id']}>
        {form => <Form.Item name="team_id" label={labels.teams}>
          <Select allowClear options={groups.filter(item => item.organization_id === form.getFieldValue('organization_id')).map(option)} />
        </Form.Item>}
      </Form.Item>}
    </Editor>}</Overlay>
  </section>;
}
