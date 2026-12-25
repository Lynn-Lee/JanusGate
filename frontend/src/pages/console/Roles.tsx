import { Overlay } from '../../ui/Overlay';
import { Button, Card, Checkbox, Form, Input, Select, Tag } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { DataTable, EntityRef, RowActions } from '../../ui';
import { tableState } from '../queries';
import { Bindings } from './Bindings';
import { Editor } from './Editor';
import { useRbac, type Role } from './rbac';

const groups = {
  inventory: ['assets:read', 'assets:write', 'assets:test', 'connectors:read', 'connectors:write', 'endpoints:read', 'endpoints:write'],
  vault: ['accounts:read', 'accounts:write', 'accounts:rotate', 'vault:break-glass', 'ssh-certificate-authorities:read',
    'ssh-certificate-authorities:create', 'ssh-certificate-authorities:disable', 'ssh-certificates:read', 'ssh-certificates:issue', 'ssh-certificates:revoke'],
  session: ['sessions:connect', 'sessions:share', 'sessions:manage', 'sessions:revoke', 'session-recordings:read', 'session-recordings:write'],
  workflow: ['workflow:approve', 'workflow:audit', 'workflow:admin'],
  audit: ['audit:read', 'audit:write'],
  acl: ['acl:read', 'acl:write'],
  rbac: ['tenancy:read', 'tenancy:write', 'rbac:read', 'rbac:manage', 'users:manage', 'scope:tenant-wide'],
  system: ['auth-providers:manage', 'governance:manage', 'notifications:read', 'notifications:write',
    'security-keys:manage', 'automation:read', 'automation:write', 'webhooks:read', 'webhooks:write']
};
const menus = {
  assets: 'assets', accounts: 'accounts', sessions: 'sessions', workflows: 'requests',
  tenancy: 'tenancy', audits: 'audits', settings: 'settings', rbac: 'users'
} as const;

function Matrix({ value = [], onChange }: { value?: string[]; onChange?: (v: string[]) => void }) {
  const { t } = useI18n();
  return <div className="jg-permission-grid">{(Object.keys(groups) as (keyof typeof groups)[]).map(key => {
    const options = groups[key];
    const update = (values: string[]) => onChange?.([...value.filter(p => !options.includes(p)), ...values]);
    return <section key={key}>
      <div className="jg-row"><strong>{t(`console.roles.${key}`)}</strong>
        <Button type="link" size="small" onClick={() => update(options)}>{t('console.roles.select')}</Button>
        <Button type="link" size="small" onClick={() => update(options.filter(p => !value.includes(p)))}>{t('console.roles.invert')}</Button>
      </div>
      <Checkbox.Group options={options} value={value} onChange={update} />
    </section>;
  })}</div>;
}

function RoleFields({ edit, organizations }: { edit: boolean; organizations: { id: string; name: string }[] }) {
  const { t } = useI18n();
  const scope = Form.useWatch('scope_type');
  return <>
    <Form.Item label={t('console.roles.name')} name="name" rules={[{ required: true, pattern: /^[a-zA-Z0-9_-]+$/ }]}>
      <Input maxLength={64} readOnly={edit} /></Form.Item>
    <Form.Item label={t('console.users.display')} name="display_name" rules={[{ required: true, whitespace: true }]}>
      <Input maxLength={128} /></Form.Item>
    <Form.Item label={t('console.roles.scope')} name="scope_type" rules={[{ required: true }]}>
      <Select disabled={edit} options={[{ value: 'system', label: t('console.roles.scopeSystem') },
        { value: 'organization', label: t('console.roles.scopeOrg') }]} /></Form.Item>
    {scope === 'organization' && <Form.Item name="organization_id" preserve={false} label={t('console.roles.org')} rules={[{ required: true }]}>
      <Select disabled={edit} options={organizations.map(o => ({ value: o.id, label: o.name }))} /></Form.Item>}
    <Form.Item name="description" label={t('common.table.description')}><Input.TextArea /></Form.Item>
    <Form.Item name="permissions" label={t('console.roles.permissions')}><Matrix /></Form.Item>
    <Form.Item name="menu_permissions" label={t('console.roles.menus')}>
      <Checkbox.Group options={Object.entries(menus).map(([value, key]) => ({ value, label: t(`nav.menu.${key}`) }))} />
    </Form.Item>
  </>;
}

export function Roles() {
  const { t } = useI18n();
  const { api } = useAuth();
  const { confirmAudited } = useConfirm();
  const rbac = useRbac();
  const { roles, bindings, organizations, write } = rbac;
  const [edit, setEdit] = useState<Role | null>();
  const count = (r: Role) => bindings.data?.items.filter(b => b.role_id === r.id).length;
  const readOnly = !!edit?.is_builtin || !write;
  const create = write && <Button type="primary" onClick={() => setEdit(null)}>{t('console.roles.create')}</Button>;
  return <>
    <Card><DataTable rowKey="id" dataSource={roles.data?.items} {...tableState(roles)} toolbarExtra={create}
      empty={{ title: t('common.state.empty'), action: create }} columns={[
        { title: t('console.users.role'), render: (_, r) => <><EntityRef kind="role" id={r.id} name={r.display_name} meta={r.name} />
          {r.is_builtin && <Tag>{t('console.roles.builtin')}</Tag>}</> },
        { title: t('console.roles.scope'), render: (_, r) => r.organization_id ? <EntityRef kind="org" id={r.organization_id}
          name={organizations.data?.items.find(o => o.id === r.organization_id)?.name} /> : t('console.roles.scopeSystem') },
        { title: t('console.roles.permissions'), className: 'jg-tabular', render: (_, r) => r.permissions.length },
        { title: t('console.roles.menus'), className: 'jg-tabular', render: (_, r) => r.menu_permissions.length },
        { title: t('console.roles.bindings'), className: 'jg-tabular', render: (_, r) => count(r) ?? '—' },
        { title: t('common.table.action'), fixed: 'right', render: (_, r) => {
          const locked = r.is_builtin || count(r) !== 0;
          return <RowActions actions={[
            { label: t(r.is_builtin || !write ? 'common.actions.details' : 'common.actions.edit'), onClick: () => setEdit(r) },
            ...(write ? [{ label: t('common.actions.delete'), disabled: locked, danger: true,
              disabledReason: t(r.is_builtin ? 'console.roles.builtinImmutable' : 'console.roles.hasBindings'),
              onClick: () => void confirmAudited({
                title: t('common.actions.delete'), description: r.display_name, severity: 'critical', requireMatchText: r.name,
                onConfirm: async ({ reason }) => { await api.delete('/api/v1/roles/' + r.id, reason); rbac.reload(); }
              }) }] : [])
          ]} />;
        } }
      ]} /></Card>
    <Card title={t('console.roles.bindings')}><Bindings rbac={rbac} /></Card>
    <Overlay value={edit}>{edit => <Editor<Role> title={t(readOnly ? 'common.actions.details' : edit ? 'console.roles.edit' : 'console.roles.create')}
      width={600} initial={edit ?? { scope_type: 'system', permissions: [], menu_permissions: [] }}
      onClose={() => setEdit(undefined)} onSave={readOnly ? undefined : async ({ name, scope_type, organization_id, ...body }) => {
        return confirmAudited({ title: t('common.actions.save'), description: name || edit?.name,
          onConfirm: async ({ reason }) => {
            if (edit) await api.patch('/api/v1/roles/' + edit.id, body, reason);
            else await api.post('/api/v1/roles/', { ...body, name, scope_type, organization_id }, reason);
            rbac.reload();
          } });
      }}>
      {edit?.is_builtin && <p>{t('console.roles.builtinImmutable')}</p>}
      <RoleFields edit={!!edit} organizations={organizations.data?.items ?? []} />
    </Editor>}</Overlay>
  </>;
}
