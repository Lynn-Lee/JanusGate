import { Alert, Button, Card, Form, Input, Modal, Typography } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { StatusBadge } from '../../ui';
import { useApiMessage } from '../pageUtils';
import { useResource } from '../queries';
import { QueryBlock } from '../QueryBlock';

const base = '/api/v1/auth/';

export function Password() {
  const { api, user } = useAuth();
  const toast = useApiMessage();
  const { t } = useI18n();
  const local = user?.auth_type === 'local';
  const policy = useResource<{ min_length: number }>(local && base + 'password/policy');
  const [busy, setBusy] = useState(false);
  const [form] = Form.useForm();
  const min = policy.data?.min_length ?? 8;
  if (!local) return <Alert type="info" showIcon message={t('workspace.profile.externalPasswordHint', { source: user?.auth_type ?? 'SSO' })} />;
  return <Card title={t('workspace.profile.navPassword')}><QueryBlock query={policy}>
    <Form form={form} layout="vertical" disabled={busy} onFinish={async ({ old_password, new_password }) => {
      setBusy(true);
      try {
        await api.post(base + 'password/change', { old_password, new_password });
        form.resetFields();
        toast.success(t('workspace.profile.passwordChanged'));
      } catch (error) { toast.error(error); }
      finally { setBusy(false); }
    }}>
      <Form.Item name="old_password" label={t('workspace.profile.currentPassword')} rules={[{ required: true }]}>
        <Input.Password autoComplete="current-password" />
      </Form.Item>
      <Form.Item name="new_password" label={t('workspace.profile.newPassword')}
        rules={[{ required: true }, { min, message: t('workspace.profile.minimum', { min }) }]}>
        <Input.Password autoComplete="new-password" />
      </Form.Item>
      <Form.Item name="confirm" label={t('workspace.profile.confirmPassword')} dependencies={['new_password']}
        rules={[{ required: true }, { validator: async (_, value) => {
          if (value !== form.getFieldValue('new_password')) throw new Error(t('workspace.profile.passwordMismatch'));
        } }]}>
        <Input.Password autoComplete="new-password" />
      </Form.Item>
      <Button loading={busy} htmlType="submit" type="primary">{t('common.actions.save')}</Button>
    </Form>
  </QueryBlock></Card>;
}

type Method = { path: string; title: string; enabled: boolean };
type Setup = { secret: string; provisioning_uri: string };

export function MultiFactor() {
  const { user, api, setUser } = useAuth();
  const { confirm } = useConfirm();
  const toast = useApiMessage();
  const { t } = useI18n();
  const methods: Method[] = [
    { path: '2fa', title: t('workspace.profile.mfaTotp'), enabled: !!user?.totp_enabled },
    { path: 'sms-mfa', title: t('workspace.profile.mfaSms'), enabled: !!user?.sms_mfa_enabled },
    { path: 'email-mfa', title: t('workspace.profile.mfaEmail'), enabled: !!user?.email_mfa_enabled }
  ];
  const [current, select] = useState<Method>();
  const [setup, show] = useState<Setup>();
  const [busy, setBusy] = useState(false);
  const [code, enter] = useState('');
  const close = () => { select(undefined); enter(''); show(undefined); };
  const start = async (method: Method) => {
    setBusy(true);
    try {
      if (method.path !== '2fa') {
        await api.post(base + method.path + '/challenge', {});
        toast.success(t('workspace.profile.sent'));
      } else if (!method.enabled) show(await api.post<Setup>(base + '2fa/setup', {}));
      select(method);
    } catch (error) { toast.error(error); }
    finally { setBusy(false); }
  };
  const verify = async () => {
    if (!current || !user || !/^\d{6}$/.test(code)) return;
    const totp = current.path === '2fa';
    const action = current.enabled ? 'disable' : totp ? 'verify' : 'enable';
    setBusy(true);
    try {
      await api.post(base + current.path + '/' + action, totp ? { totp_code: code } : { code });
      const key = totp ? 'totp_enabled' : current.path === 'sms-mfa' ? 'sms_mfa_enabled' : 'email_mfa_enabled';
      setUser({ ...user, [key]: !current.enabled });
      close();
      toast.success(t('console.settings.saved'));
    } catch (error) { toast.error(error); }
    finally { setBusy(false); }
  };
  return <>
    {methods.map(method => <Card key={method.path} title={method.title}
      extra={<StatusBadge status={method.enabled ? 'on' : 'off'} />}>
      <Button disabled={busy} danger={method.enabled} onClick={() => method.enabled ? confirm({
        title: method.title, description: t('workspace.profile.mfaDisableConfirm'), severity: 'danger',
        onConfirm: () => start(method)
      }) : start(method)}>{t(method.enabled ? 'common.actions.disable' : 'workspace.profile.mfaSetup')}</Button>
    </Card>)}
    <Modal width={480} open={!!current} title={current?.title} onCancel={close} destroyOnHidden
      okButtonProps={{ disabled: !/^\d{6}$/.test(code) }} onOk={verify} confirmLoading={busy}>
      {setup && <>
        <Typography.Paragraph copyable>{setup.provisioning_uri}</Typography.Paragraph>
        <Typography.Paragraph copyable className="jg-mono">{setup.secret}</Typography.Paragraph>
      </>}
      <label>{t('workspace.profile.code')}<Input inputMode="numeric" autoComplete="one-time-code"
        value={code} onChange={event => enter(event.target.value)} maxLength={6} /></label>
    </Modal>
  </>;
}
