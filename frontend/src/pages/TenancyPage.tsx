import { PlusOutlined } from '@ant-design/icons';
import { Button, Descriptions, Form, Input, Select, Tabs, Tag } from 'antd';
import { useState } from 'react';
import { useAuth } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { DataTable, DetailDrawer, EntityRef, Overlay, PageHeader, StatusBadge } from '../ui';
import { Editor } from './console/Editor';
import { tableState, useAccess, useResource } from './queries';
import { useTab } from './useTab';
import type { ListResponse, Organization, Project, Team } from './types';

const keys = ['organizations', 'teams', 'projects'] as const;
type Entry = Organization | Team | Project;
type Draft = { id: string; name: string; organization_id?: string; team_id?: string };
const path = '/api/v1/tenancy/';

export function TenancyPage() {
  const { api } = useAuth();
  const { t } = useI18n();
  const { can } = useAccess();
  const [tab, change] = useTab(keys);
  const [creating, create] = useState<typeof tab>();
  const [detail, select] = useState<Entry>();
  const organizations = useResource<ListResponse<Organization>>(path + 'organizations');
  const teams = useResource<ListResponse<Team>>(path + 'teams');
  const projects = useResource<ListResponse<Project>>(path + 'projects');
  const queries = { organizations, teams, projects };
  const query = queries[tab];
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
  const state = (row: Entry) => 'status' in row && <StatusBadge domain="tenancy" status={row.status} />;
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
        { title: t('common.table.status'), hidden: tab === 'teams', render: (_, row) => state(row) },
        { title: t('common.table.action'), render: (_, row) =>
          <Button type="link" onClick={() => select(row)}>{t('common.actions.details')}</Button> }
      ]} />
    <Overlay value={detail}>{row => <DetailDrawer width={480} title={t('common.actions.details')} onClose={() => select(undefined)}>
      <Descriptions column={1}>
        <Descriptions.Item label={t('common.table.name')}>{name(row)}</Descriptions.Item>
        {'organization_id' in row && <Descriptions.Item label={labels.organizations}>{org(row)}</Descriptions.Item>}
        {'team_id' in row && <Descriptions.Item label={labels.teams}>{team(row)}</Descriptions.Item>}
        {'status' in row && <Descriptions.Item label={t('common.table.status')}>{state(row)}</Descriptions.Item>}
      </Descriptions>
    </DetailDrawer>}</Overlay>
    <Overlay value={creating}>{key => <Editor<Draft> title={titles[key]} onClose={() => create(undefined)}
      onValuesChange={(fields, form) => { if ('organization_id' in fields) form.resetFields(['team_id']); }}
      onSave={async values => {
        await api.post(path + key, values);
        queries[key].reload();
      }}>
      <Form.Item name="id" label="ID" rules={[{ required: true, whitespace: true }]}><Input maxLength={64} /></Form.Item>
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
