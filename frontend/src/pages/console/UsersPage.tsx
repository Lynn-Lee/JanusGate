import { SectionTitle } from '../../ui';
import { DetailDrawer, Overlay } from '../../ui/Overlay';
import { PlusOutlined } from '@ant-design/icons';
import { Button, Card, Descriptions, Form, Input, Select, Switch, Tabs, Tag, Tooltip } from 'antd';
import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataState, DataTable, EntityRef, PageHeader, RowActions, StatusBadge } from '../../ui';
import { tableState, useAccess, useResource } from '../queries';
import { UserGroupPanels } from '../settings/UserGroupPanels';
import type { ListResponse } from '../types';
import { Bindings } from './Bindings';
import { Editor } from './Editor';
import { useRbac, type Rbac } from './rbac';
import { Roles } from './Roles';
import { type AdminUser, mfaLabel, sourceLabel, fallbackSentence } from './userLabels';

const base = '/api/v1/admin/users/';

function Profile({ row, close, rbac }: { row: AdminUser; close: () => void; rbac: Rbac }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmAudited } = useConfirm();
  const mobile = useMedia('(max-width: 767px)');
  const groups = rbac.groups.data?.items ?? [];
  return <DetailDrawer onClose={close} width={mobile ? '100%' : 520} title={t('common.actions.details')}>
    <div className="jg-stack-md">
      <Descriptions column={1} size="small" bordered items={[
        { label: t('common.table.username'), children: <EntityRef kind="user" id={row.id} name={row.username} /> },
        { label: t('console.users.display'), children: row.display_name },
        { label: t('console.users.mail'), children: row.email },
        { label: t('console.users.source'), children: sourceLabel(row.auth_type, t) },
        { label: t('common.table.status'), children: <StatusBadge status={row.is_active ? 'in_use' : 'disabled'} /> },
        { label: t('console.audit.secondFactor'), children: mfaLabel(row, t) }
      ].map((field, key) => ({ ...field, key }))} />
      {rbac.read && <>
        <SectionTitle>{t('console.roles.bindings')}</SectionTitle><Bindings user={row} rbac={rbac} />
        <SectionTitle>{t('console.users.tabGroups')}</SectionTitle>
        {groups.filter(g => g.member_ids.includes(row.id)).map(g => <div className="jg-w2-between" key={g.id}>
          <EntityRef kind="user_group" id={g.id} name={g.name} />
          {rbac.write && <Button danger onClick={() => void confirmAudited({ title: t('common.actions.remove'), description: g.name,
            impacts: [t('console.users.impact')], onConfirm: async ({ reason }) => {
              await api.delete('/api/v1/user-groups/' + g.id + '/members/' + row.id, reason); rbac.reload();
            } })}>{t('common.actions.remove')}</Button>}
        </div>)}
        {rbac.write && <Select placeholder={t('console.users.join')} value={null}
          options={groups.filter(g => !g.member_ids.includes(row.id)).map(g => ({ value: g.id, label: g.name }))}
          onChange={v => void confirmAudited({ title: t('console.users.join'), description: row.username,
            onConfirm: async ({ reason }) => {
              await api.post('/api/v1/user-groups/' + v + '/members', { user_ids: [row.id] }, reason);
              rbac.reload();
            } })} />}
      </>}
    </div>
  </DetailDrawer>;
}

function Users() {
  const { api, user } = useAuth();
  const { can } = useAccess();
  const { t } = useI18n();
  const { confirmAudited } = useConfirm();
  const rbac = useRbac();
  const [term, setTerm] = useState('');
  const [source, setSource] = useState<string>();
  const [status, setStatus] = useState<string>();
  const [page, setPage] = useState(1);
  const [limit, setLimit] = useState(50);
  const [detail, setDetail] = useState<AdminUser>();
  const [edit, setEdit] = useState<AdminUser | null>();
  const [reset, setReset] = useState<AdminUser>();
  const params = new URLSearchParams({ limit: String(limit), offset: String((page - 1) * limit) });
  if (term.trim()) params.set('q', term.trim());
  if (source) params.set('auth_type', source);
  if (status) params.set('is_active', status);
  const users = useResource<ListResponse<AdminUser>>(base + '?' + params);
  const create = <Button type="primary" icon={<PlusOutlined />} onClick={() => setEdit(null)}>{t('console.users.create')}</Button>;
  const actions = (row: AdminUser) => {
    const self = row.id === user?.id;
    const path = base + row.id;
    const critical = (title: string, submit: (reason: string) => Promise<unknown>, impacts: string[] = []) => ({
      label: title, danger: true, onClick: () => void confirmAudited({ title, description: row.username, impacts,
        severity: 'critical', requireMatchText: row.username, onConfirm: async ({ reason }) => {
          await submit(reason); users.reload(); rbac.reload();
        } })
    });
    return [
      { label: t('common.actions.details'), onClick: () => setDetail(row) },
      { label: t('common.actions.edit'), onClick: () => setEdit(row) },
      ...(!self && row.security_key_count && can('security-keys:manage') ? [
        critical(t('console.users.clearKeys'), reason => api.post(path + '/security-keys/clear', { confirm: true }, reason),
          [t('console.users.clearHint', { name: row.username, count: row.security_key_count }),
            fallbackSentence(row.mfa_method_after_security_key_clear, t), t('console.users.identity')])
      ] : []),
      ...(!self ? [
        critical(t(row.is_active ? 'common.actions.disable' : 'common.actions.enable'), reason => api.patch(path, { is_active: !row.is_active }, reason)),
        ...(row.auth_type === 'local' ? [{ label: t('console.users.resetPassword'), onClick: () => setReset(row) }] : []),
        critical(t('console.users.resetMfa'), reason => api.post(path + '/mfa/reset', undefined, reason), [t('console.users.mfaImpact')]),
        critical(t('console.users.delete'), reason => api.delete(path, reason))
      ] : [])
    ];
  };
  return <Card>
    <DataTable rowKey="id" dataSource={users.data?.items} {...tableState(users)} toolbarExtra={create}
      search={{ value: term, placeholder: t('console.users.search'), onChange: v => { setTerm(v); setPage(1); } }}
      filters={<>
        <Select allowClear placeholder={t('console.users.source')} value={source} onChange={v => { setSource(v); setPage(1); }}
          options={['local', 'ldap', 'oidc', 'oauth2', 'saml', 'cas', 'radius'].map(value => ({ value, label: sourceLabel(value, t) }))} />
        <Select allowClear placeholder={t('common.table.status')} value={status} onChange={v => { setStatus(v); setPage(1); }}
          options={['true', 'false'].map(value => ({ value, label: <StatusBadge status={value === 'true' ? 'in_use' : 'disabled'} /> }))} />
      </>}
      pagination={{ current: page, pageSize: limit, total: users.data?.total, onChange: (p, l) => { setPage(p); setLimit(l); } }}
      empty={{ title: t('console.users.noMatches'), action: create }} columns={[
        { priority: 'essential', title: t('common.table.username'), render: (_, u) => <EntityRef kind="user" id={u.id} name={u.username}
          meta={u.id === user?.id ? t('console.users.self') : ''} /> },
        { title: t('console.users.display'), dataIndex: 'display_name' },
        { priority: 'optional', title: t('console.users.mail'), dataIndex: 'email' },
        { priority: 'optional', title: t('console.users.source'), render: (_, u) => sourceLabel(u.auth_type, t) },
        { priority: 'essential', title: t('common.table.status'), render: (_, u) => <StatusBadge status={u.is_active ? 'in_use' : 'disabled'} /> },
        { title: t('console.users.role'), render: (_, u) => {
          const assigned = rbac.bindings.data?.items.filter(b => b.subject_type === 'user' && b.subject_id === String(u.id)) ?? [];
          const names = assigned.map(b => rbac.roles.data?.items.find(r => r.id === b.role_id)?.display_name ?? b.role_id);
          return <>{assigned.slice(0, 2).map((b, i) => <Tag key={b.id}><EntityRef kind="role" id={b.role_id} name={names[i]} /></Tag>)}
            {names.length > 2 && <Tooltip title={names.slice(2).join(', ')}>+{names.length - 2}</Tooltip>}</>;
        } },
        { priority: 'optional', title: t('console.audit.secondFactor'), render: (_, u) => mfaLabel(u, t) },
        { priority: 'essential', title: t('common.table.action'), fixed: 'right', render: (_, u) => <RowActions actions={actions(u)} /> }
      ]} />
    <Overlay value={detail}>{detail => <Profile row={detail} rbac={rbac} close={() => setDetail(undefined)} />}</Overlay>
    <Overlay value={edit}>{edit => <Editor<Partial<AdminUser> & { password?: string }>
      title={t(edit ? 'console.users.edit' : 'console.users.create')} initial={edit ?? { is_active: true }}
      onClose={() => setEdit(undefined)} onSave={async ({ username, ...values }) => {
        if (edit) await api.patch(base + edit.id, { display_name: values.display_name, email: values.email });
        else await api.post(base, { ...values, username });
        users.reload();
      }}>
      <Form.Item name="username" label={t('common.table.username')} rules={[{ required: true, pattern: /^\S+$/ }]}>
        <Input readOnly={!!edit} maxLength={30} /></Form.Item>
      <Form.Item name="display_name" label={t('console.users.display')}><Input maxLength={50} /></Form.Item>
      <Form.Item name="email" label={t('console.users.mail')} rules={[{ type: 'email' }]}><Input maxLength={100} /></Form.Item>
      {!edit && <>
        <Form.Item name="password" label={t('auth.login.password')} rules={[{ required: true }]} extra={t('console.users.policy')}>
          <Input.Password autoComplete="new-password" /></Form.Item>
        <Form.Item name="is_active" label={t('common.table.status')} valuePropName="checked"><Switch /></Form.Item>
      </>}
    </Editor>}</Overlay>
    <Overlay value={reset}>{reset => <Editor<{ new_password: string; reason: string }> title={t('console.users.resetPassword')} onClose={() => setReset(undefined)}
      onSave={async ({ new_password, reason }) => { await api.post(base + reset.id + '/reset-password', { new_password }, reason); users.reload(); }}>
      <EntityRef kind="user" id={reset.id} name={reset.username} />
      <Form.Item name="new_password" label={t('console.users.password')} rules={[{ required: true }]} extra={t('console.users.policy')}>
        <Input.Password autoComplete="new-password" /></Form.Item>
      <Form.Item name="reason" label={t('common.confirm.reason')} rules={[{ required: true, whitespace: true, message: t('common.confirm.placeholder') }]}>
        <Input.TextArea maxLength={200} placeholder={t('common.confirm.placeholder')} /></Form.Item>
    </Editor>}</Overlay>
  </Card>;
}

export default function UsersPage() {
  const { t } = useI18n();
  const { can } = useAccess();
  const [params, setParams] = useSearchParams();
  const tabs = [
    { key: 'users', label: t('console.users.tabUsers'), show: can('users:manage'), content: <Users /> },
    { key: 'groups', label: t('console.users.tabGroups'), show: can('rbac:read'), content: <UserGroupPanels canWrite={can('rbac:manage')} /> },
    { key: 'roles', label: t('console.users.tabRoles'), show: can('rbac:read'), content: <Roles /> }
  ].filter(tab => tab.show);
  const selected = tabs.find(tab => tab.key === params.get('tab')) ?? tabs[0];
  return <section className="jg-page">
    <PageHeader title={t('nav.menu.users')} subtitle={t('console.users.subtitle')} footer={selected &&
      <Tabs items={tabs.map(({ key, label }) => ({ key, label }))} activeKey={selected.key} onChange={tab => setParams({ tab })} />} />
    {selected?.content ?? <DataState variant="empty" title={t('nav.space.empty')} description={t('nav.space.contact')} />}
  </section>;
}
