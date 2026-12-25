import { Button, Form, Select } from 'antd';
import { useState } from 'react';
import type { ApiError } from '../../api/client';
import { fetchAllDirectoryUsers, type DirectoryUser } from '../../api/directory';
import { useAuth } from '../../auth/AuthContext';
import { DirectoryUserSelect } from '../../components/UserSelect';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { errorText } from '../../i18n/errors';
import { DataState, DataTable, EntityRef, RowActions } from '../../ui';
import { useApiData } from '../pageUtils';
import { tableState } from '../queries';
import type { Rbac, Binding } from './rbac';

export function Bindings({ rbac, user }: { rbac: Rbac; user?: DirectoryUser }) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const uid = user?.id;
  const directory = useApiData(() => user ? Promise.resolve(null) : fetchAllDirectoryUsers(api), [uid]);
  const users = user ? [user] : directory.data?.items ?? [];
  const names = new Map(users.map(u => [String(u.id), u.display_name || u.username]));
  const groups = new Map(rbac.groups.data?.items.map(g => [String(g.id), g.name]));
  const { confirmAudited } = useConfirm();
  const [form] = Form.useForm<Binding>();
  const type = Form.useWatch('subject_type', form);
  const roleId = Form.useWatch('role_id', form);
  const [error, setError] = useState<ApiError>();
  const [busy, setBusy] = useState(false);
  const roles = rbac.roles.data?.items ?? [];
  const role = roles.find(r => r.id === roleId);
  const rows = rbac.bindings.data?.items.filter(b => !uid || (b.subject_type === 'user' && b.subject_id === String(uid)));
  return <div className="jg-stack-md">
    {directory.error && <DataState variant="error" message={directory.error} requestId={directory.requestId} onRetry={directory.reload} />}
    {rbac.write && <Form form={form} layout="vertical" disabled={busy} initialValues={{ subject_type: 'user' }}
      onFinish={async values => {
        if (busy) return;
        setBusy(true);
        setError(undefined);
        try {
          await confirmAudited({ title: t('console.roles.bindings'), description: role?.name, onConfirm: async ({ reason }) => {
            await api.post('/api/v1/role-bindings/', { ...values, subject_type: uid ? 'user' : values.subject_type,
            subject_id: String(uid ?? values.subject_id), organization_id: values.scope_type === 'organization' ? values.organization_id : null }, reason);
            form.resetFields();
            rbac.reload();
          } });
        } catch (e) { setError(e as ApiError); }
        finally { setBusy(false); }
      }}>
      {error && <DataState variant="error" message={errorText(error, locale)} requestId={error.requestId} />}
      {!uid && <>
        <Form.Item name="subject_type" label={t('console.roles.subject')}>
          <Select options={[{ value: 'user', label: t('common.table.user') }, { value: 'user_group', label: t('console.assets.group') }]}
            onChange={() => form.setFieldValue('subject_id', undefined)} /></Form.Item>
        <Form.Item name="subject_id" label={t(type === 'user_group' ? 'console.assets.group' : 'common.table.user')} rules={[{ required: true }]}>
          {type === 'user_group' ? <Select options={rbac.groups.data?.items.map(g => ({ value: g.id, label: g.name }))} /> :
            <DirectoryUserSelect users={users} loading={directory.loading} />}
        </Form.Item>
      </>}
      <Form.Item name="role_id" label={t('console.users.role')} rules={[{ required: true }]}>
        <Select options={roles.map(r => ({ value: r.id, label: r.display_name }))} onChange={v => {
          const selected = roles.find(r => r.id === v);
          form.setFieldsValue({ scope_type: selected?.scope_type, organization_id: selected?.organization_id });
        }} /></Form.Item>
      <Form.Item name="scope_type" label={t('console.roles.scope')} rules={[{ required: true }]}>
        <Select disabled={role?.scope_type === 'organization'} options={[{ value: 'system', label: t('console.roles.scopeSystem') },
          { value: 'organization', label: t('console.roles.scopeOrg') }]} />
      </Form.Item>
      <Form.Item noStyle shouldUpdate>{() => form.getFieldValue('scope_type') === 'organization' &&
        <Form.Item name="organization_id" label={t('console.roles.org')} rules={[{ required: true }]}>
          <Select disabled={!!role?.organization_id} options={rbac.organizations.data?.items.map(o => ({ value: o.id, label: o.name }))} />
        </Form.Item>}</Form.Item>
      <Button htmlType="submit" type="primary" loading={busy}>{t('console.users.assignRole')}</Button>
    </Form>}
    <DataTable rowKey="id" dataSource={rows} {...tableState(rbac.bindings)} columns={[
      { title: t('console.users.role'), render: (_, b) => <EntityRef kind="role" id={b.role_id} name={roles.find(r => r.id === b.role_id)?.display_name} /> },
      { title: t('console.roles.subject'), render: (_, b) => <EntityRef kind={b.subject_type} id={b.subject_id}
        name={(b.subject_type === 'user_group' ? groups : names).get(String(b.subject_id)) ??
          t(b.subject_type === 'user_group' ? 'console.assets.group' : 'common.table.user') + ' #' + b.subject_id} /> },
      { title: t('console.roles.scope'), render: (_, b) => b.organization_id ?
        <EntityRef kind="org" id={b.organization_id} name={rbac.organizations.data?.items.find(o => o.id === b.organization_id)?.name} /> : t('console.roles.scopeSystem') },
      { title: t('common.table.action'), fixed: 'right', render: (_, b) => rbac.write && <RowActions actions={[
        { label: t('console.roles.revoke'), danger: true, onClick: () => void confirmAudited({ title: t('console.roles.revoke'),
          description: <EntityRef kind="role" id={b.role_id} name={roles.find(r => r.id === b.role_id)?.display_name} />,
          onConfirm: async ({ reason }) => { await api.delete('/api/v1/role-bindings/' + b.id, reason); rbac.reload(); } }) }
      ]} /> }
    ]} />
  </div>;
}
