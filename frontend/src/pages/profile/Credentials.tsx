import { Alert, Button, Card, Descriptions, Form, Input, Modal, Tag, Typography } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { createSecurityKey, WebAuthnCancelled } from '../../auth/webauthn';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { ConfirmAction, DataTable, StatusBadge, TimeText } from '../../ui';
import { useApiMessage } from '../pageUtils';
import { tableState, useResource } from '../queries';
import type { ListResponse } from '../types';

const base = '/api/v1/auth/';
type Key = { id: number; name: string; created_at: string; key_id?: string; is_active?: boolean; last_used_at?: string };
type Options = { challenge_id: string; challenge: string; rp_id: string };
type Session = { sid: string; method: string; ip: string; issued_at: string; current: boolean };

export function PersonalKeys({ passkeys = false }: { passkeys?: boolean }) {
  const { api, user } = useAuth();
  const { confirmAudited } = useConfirm();
  const { t } = useI18n();
  const toast = useApiMessage();
  const path = base + (passkeys ? 'passkeys/' : 'apikeys');
  const keys = useResource<ListResponse<Key> | Key[]>(path);
  const rows = Array.isArray(keys.data) ? keys.data : keys.data?.items;
  const [open, toggle] = useState(false);
  const [busy, setBusy] = useState(false);
  const [secret, reveal] = useState('');
  const [form] = Form.useForm<{ name: string }>();
  const supported = !passkeys || !!(window.PublicKeyCredential && navigator.credentials?.create);
  const label = t(passkeys ? 'workspace.profile.registerPasskey' : 'workspace.profile.apiKeysCreate');
  const close = () => { reveal(''); toggle(false); };
  const create = async ({ name }: { name: string }) => {
    if (!user || busy) return;
    setBusy(true);
    try {
      if (passkeys) {
        const options = await api.post<Options>(path + 'register/options', {});
        const key = await createSecurityKey({
          challenge: options.challenge, rpId: options.rp_id, rpName: 'JanusGate', passkey: true,
          userId: btoa(String(user.id)).replace(/=+$/, ''), userName: user.username,
          userDisplayName: user.display_name || user.username, excludeCredentials: [], timeoutMs: 60000
        });
        await api.post(path + 'register', {
          name, challenge_id: options.challenge_id, client_data_json: key.client_data_json,
          credential_id: key.credential_id, authenticator_data: key.authenticator_data, public_key_spki: key.public_key_spki
        });
        close();
      } else {
        const result = await api.post<{ key_id: string; secret: string }>(path, { name });
        reveal(result.key_id + ':' + result.secret);
      }
      keys.reload();
    } catch (error) {
      toast.error(error instanceof WebAuthnCancelled ? t('auth.passkey.cancelled') : error);
    } finally { setBusy(false); }
  };
  const revoke = (row: Key) => confirmAudited({
    severity: 'danger', title: t(passkeys ? 'common.actions.delete' : 'common.actions.revoke'), description: row.name,
    onConfirm: async ({ reason }) => {
      await api.delete(passkeys ? path + row.id : path + '/' + row.key_id, reason);
      keys.reload();
    }
  });
  return <Card title={t(passkeys ? 'workspace.profile.passkeys' : 'workspace.profile.navApiKeys')}
    extra={<Button type="primary" disabled={!supported} onClick={() => toggle(true)}>{label}</Button>}>
    {!supported && <Alert type="info" message={t('auth.passkey.unsupported')} />}
    <DataTable<Key> rowKey="id" dataSource={rows} {...tableState(keys)} columns={[
      { title: t('common.table.name'), dataIndex: 'name' },
      { title: 'ID', hidden: passkeys, render: (_, key) => <code>{key.key_id?.slice(0, 8)}…</code> },
      { title: t('common.table.status'), hidden: passkeys, render: (_, key) => <StatusBadge status={key.is_active ? 'on' : 'off'} /> },
      { title: t('common.table.createdAt'), render: (_, key) => <TimeText value={key.created_at} /> },
      { title: t('workspace.profile.lastUsed'), hidden: passkeys, render: (_, key) => <TimeText value={key.last_used_at} /> },
      { title: t('common.table.action'), render: (_, key) => <Button danger type="link" disabled={key.is_active === false}
        onClick={() => revoke(key)}>{t(passkeys ? 'common.actions.delete' : 'common.actions.revoke')}</Button> }
    ]} />
    <Modal title={label} open={open} destroyOnHidden onCancel={close} closable={!busy} keyboard={!busy} maskClosable={!busy}
      cancelButtonProps={{ disabled: busy }} confirmLoading={busy} onOk={secret ? close : form.submit}
      footer={secret ? <Button onClick={close}>{t('common.actions.dismiss')}</Button> : undefined}>
      {secret ? <>
        <Alert type="warning" message={t('workspace.profile.apiKeyOnceWarning')} showIcon />
        <Typography.Paragraph copyable className="jg-mono jg-spaced">{secret}</Typography.Paragraph>
      </> : <Form form={form} clearOnDestroy onFinish={create} layout="vertical">
        <Form.Item name="name" label={t('common.table.name')} rules={[{ required: true, whitespace: true }]}>
          <Input maxLength={100} />
        </Form.Item>
      </Form>}
    </Modal>
  </Card>;
}

export function LoginSessions() {
  const { api, user, logout } = useAuth();
  const { t } = useI18n();
  const [page, change] = useState(1);
  const query = useResource<ListResponse<Session>>(base + 'sessions?limit=20&offset=' + (page - 1) * 20);
  return <Card title={t('workspace.profile.navSessions')} extra={<Button onClick={() => logout()}>{t('workspace.profile.signOut')}</Button>}>
    <Descriptions column={1}>
      <Descriptions.Item label={t('common.table.username')}>{user?.username}</Descriptions.Item>
      <Descriptions.Item label={t('console.tenancy.org')}>{user?.organizations?.find(o => o.id === user.active_organization_id)?.name ?? '—'}</Descriptions.Item>
      <Descriptions.Item label={t('workspace.profile.source')}>{user?.auth_type}</Descriptions.Item>
      <Descriptions.Item label="MFA"><StatusBadge status={user?.totp_enabled || user?.sms_mfa_enabled || user?.email_mfa_enabled ? 'on' : 'off'} /></Descriptions.Item>
    </Descriptions>
    <DataTable<Session> rowKey="sid" dataSource={query.data?.items} {...tableState(query)}
      pagination={{ current: page, pageSize: 20, showSizeChanger: false, total: query.data?.total, onChange: change }}
      columns={[
        { title: 'IP', dataIndex: 'ip' },
        { title: t('common.table.method'), dataIndex: 'method' },
        { title: t('common.table.startedAt'), dataIndex: 'issued_at', render: value => <TimeText value={value} /> },
        { title: t('common.table.action'), render: (_, row) => row.current
          ? <Tag>{t('workspace.profile.current')}</Tag>
          : <ConfirmAction title={t('common.actions.revoke')} severity="danger" description={row.ip} reasonMode="required" onConfirm={async ({ reason }) => {
            await api.post(base + 'sessions/' + encodeURIComponent(row.sid) + '/revoke', {}, reason);
            if (page > 1 && query.data?.items.length === 1) change(page - 1);
            else query.reload();
          }}>{trigger => <Button type="link" danger onClick={trigger}>{t('common.actions.revoke')}</Button>}</ConfirmAction> }
      ]} />
  </Card>;
}
