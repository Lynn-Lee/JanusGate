import { AssetSelect } from '../assets/AssetSelect';
import { DetailDrawer } from '../../ui/Overlay';
import { useState } from 'react';
import { Button, Form, Input, InputNumber, Select, Switch } from 'antd';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { useConfirm } from '../../hooks/useConfirm';
import { useAuth } from '../../auth/AuthContext';
import { DataState, StatusBadge } from '../../ui';
import type { ApiError } from '../../api/client';
import { CredentialFields, type AccountValues } from './CredentialFields';
import { useApiMessage } from '../pageUtils';
import { useResource } from '../queries';
import type { Account, AccountTemplate, ListResponse } from '../types';
import { policies, policy, protocols } from './labels';
import { parseWindowsAccount, windowsProtocols } from './windowsAccount';

export function AccountFormDrawer({
  account: a,
  close,
  saved
}: {
  account: Account | null;
  close: () => void;
  saved: () => void;
}) {
  const { api } = useAuth(),
    { t } = useI18n(),
    { confirmAudited } = useConfirm(),
    mobile = useMedia('(max-width: 767px)');
  const [form] = Form.useForm<AccountValues>();
  const caps = useResource<{ vault_provider: 'local' | 'http'; supports_inline_secret: boolean }>('/api/v1/accounts/vault-capabilities');
  const [replace, setReplace] = useState(!a);
  const [choice, setChoice] = useState<string>();
  const external = caps.data?.vault_provider === 'http';
  const supportsInline = caps.data?.supports_inline_secret !== false;
  const source = !supportsInline ? 'vault_ref' : choice ?? (external ? 'vault_ref' : 'inline');
  const cancel = () => { form.resetFields(); close(); };
  const templates = useResource<ListResponse<AccountTemplate>>('/api/v1/account-templates/');
  const [error, setError] = useState<ApiError>(),
    [busy, setBusy] = useState(false),
    msg = useApiMessage();
  const proto = Form.useWatch('protocol', form);
  const k8s = ['k8s', 'kubernetes'].includes(proto ?? '');
  const tokens = Form.useWatch('use_token_request', form);
  const windows = windowsProtocols.includes(proto ?? '');
  const username = Form.useWatch('username', form);
  const domain = Form.useWatch('domain', form);
  const parsed = windows && username ? parseWindowsAccount(username, domain ?? '') : undefined;
  const save = async (values: AccountValues) => {
    const { password, private_key, passphrase, secret_id, credential_type, ...fields } = values;
    const credential = source === 'vault_ref' ? { secret_id } : {
      credential_secret: credential_type === 'private_key' ? private_key : password,
      ...(credential_type === 'private_key' && passphrase ? { passphrase } : {})
    };
    if (windowsProtocols.includes(values.protocol ?? a?.protocol ?? '')) {
      fields.domain = fields.domain?.trim() || null;
      if (a && fields.domain === (a.domain ?? null)) delete fields.domain;
    } else delete fields.domain;
    const payload = replace ? { ...fields, credential_source: source, credential_type, ...credential } : fields;
    if (a) {
      delete payload.asset_id;
      delete payload.protocol;
      if (payload.status === a.status) delete payload.status;
      if (payload.use_token_request === a.use_token_request) delete payload.use_token_request;
    }
    const send = async (reason?: string) => {
      setError(undefined);
      setBusy(true);
      try {
        if (a) await api.patch('/api/v1/accounts/' + a.id, payload, reason);
        else await api.post('/api/v1/accounts/', payload);
        msg.success(t(a ? 'console.accounts.updated' : 'console.accounts.created'));
        form.resetFields();
        saved();
      } catch (err) {
        setError(err as ApiError);
      } finally {
        setBusy(false);
      }
    };
    if (a && (replace || payload.status !== undefined || payload.use_token_request !== undefined)) {
      await confirmAudited({
        title: t('console.accounts.changeAccess'),
        description: a.username,
        impacts: [t('console.accounts.changeImpact')],
        onConfirm: ({ reason }) => send(reason)
      });
    } else await send();
  };
  return (
    <DetailDrawer
      rootClassName="jg-drawer"
      width={mobile ? '100%' : 520}
      title={t(a ? 'console.accounts.edit' : 'console.accounts.create')}
      onClose={cancel}
      closable={!busy}
      keyboard={!busy}
      maskClosable={!busy}
      footer={
        <div className="jg-row">
          <Button onClick={cancel} disabled={busy}>
            {t('common.actions.cancel')}
          </Button>
          <Button loading={busy} disabled={caps.loading} type="primary" onClick={() => form.submit()}>
            {t('common.actions.save')}
          </Button>
        </div>
      }
    >
      {error && <DataState variant="error" message={t('console.accounts.saveFailed')} requestId={error.requestId} />}
      <Form
        form={form}
        layout="vertical"
        onFinish={save}
        disabled={busy || caps.loading}
        onValuesChange={({ protocol }) => {
          if (protocol && protocol !== 'ssh') form.setFieldValue('credential_type', 'password');
        }}
        initialValues={
          a
            ? { ...a, credential_type: a.credential_type ?? 'password', secret_id: undefined }
            : {
                protocol: 'ssh',
                credential_type: 'password',
                status: 'active',
                rotation_policy: 'manual',
                token_ttl_seconds: 900
              }
        }
      >
        <Form.Item label={t('common.table.asset')} name="asset_id" rules={[{ required: true }]}>
          <AssetSelect directory disabled={!!a} />
        </Form.Item>
        <Form.Item label={t('console.accounts.template')} name="template_id">
          <Select
            allowClear
            options={templates.data?.items.map((v) => ({ value: v.id, label: v.name }))}
            onChange={(id) => {
              const template = templates.data?.items.find((v) => v.id === id);
              if (template)
                form.setFieldsValue({ username: template.default_username, protocol: a?.protocol ?? template.protocol,
                  ...(!a && template.protocol !== 'ssh' ? { credential_type: 'password' } : {}) });
            }}
          />
        </Form.Item>
        <Form.Item label={t('common.table.username')} name="username" dependencies={['domain', 'protocol']}
          extra={windows && (parsed && !parsed.error && parsed.domain
            ? <span data-testid="account-domain-preview">{t('console.accounts.domainDetected', { domain: parsed.domain, user: parsed.user })}</span>
            : t('console.accounts.domainHint'))}
          rules={[{ required: true, whitespace: true }, ({ getFieldValue }) => ({
            validator: (_, value: string) => {
              if (!value || !windowsProtocols.includes(getFieldValue('protocol'))) return Promise.resolve();
              const result = parseWindowsAccount(value, getFieldValue('domain') ?? '');
              return result.error
                ? Promise.reject(new Error(t(result.error === 'conflict' ? 'console.accounts.domainConflict' : 'console.accounts.domainInvalid')))
                : Promise.resolve();
            }
          })]}>
          <Input maxLength={100} />
        </Form.Item>
        <Form.Item label={t('common.table.protocol')} name="protocol">
          <Select disabled={!!a} options={protocols} />
        </Form.Item>
        {windows && (
          <Form.Item label={t('console.accounts.domainLabel')} name="domain">
            <Input maxLength={120} placeholder="CORP / corp.example.com" data-testid="account-domain-input" />
          </Form.Item>
        )}
        <CredentialFields form={form} account={a} replace={replace} onReplace={setReplace} source={source}
          onSource={setChoice} supportsInline={supportsInline} external={external} />
        <Form.Item label={t('common.table.status')} name="status">
          <Select
            options={['active', 'inactive'].map((value) => ({
              value,
              label: <StatusBadge domain="account" status={value} />
            }))}
          />
        </Form.Item>
        <Form.Item label={t('console.accounts.policy')} name="rotation_policy">
          <Select options={policies.map((value) => ({ value, label: policy(value, t) }))} />
        </Form.Item>
        {k8s && (
          <>
            <Form.Item
              name="use_token_request"
              label={t('console.accounts.shortTokens')}
              valuePropName="checked"
              extra={t('console.accounts.tokenHint')}
            >
              <Switch />
            </Form.Item>
            {tokens && (
              <Form.Item name="token_ttl_seconds" label={t('console.accounts.lifetime')} rules={[{ required: true }]}>
                <InputNumber
                  min={60}
                  max={3600}
                  precision={0}
                  onBlur={() => {
                    if (!form.getFieldValue('token_ttl_seconds')) form.setFieldValue('token_ttl_seconds', 900);
                  }}
                />
              </Form.Item>
            )}
          </>
        )}
      </Form>
    </DetailDrawer>
  );
}
