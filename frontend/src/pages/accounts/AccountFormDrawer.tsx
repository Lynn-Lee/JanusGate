import { DetailDrawer } from '../../ui/Overlay';
import { useState } from 'react';
import { Button, Form, Input, InputNumber, Select, Switch } from 'antd';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { useConfirm } from '../../hooks/useConfirm';
import { useAuth } from '../../auth/AuthContext';
import { DataState, StatusBadge } from '../../ui';
import { useApiError, useApiMessage } from '../pageUtils';
import { useResource } from '../queries';
import type { Account, AccountTemplate, ListResponse, TreeAsset } from '../types';
import { policies, policy, protocols } from './labels';

export function AccountFormDrawer({
  account: a,
  assets,
  close,
  saved
}: {
  account: Account | null;
  assets: TreeAsset[];
  close: () => void;
  saved: () => void;
}) {
  const { api } = useAuth(),
    { t } = useI18n(),
    { confirmLocal } = useConfirm(),
    mobile = useMedia('(max-width: 767px)');
  const [form] = Form.useForm<Partial<Account>>();
  const templates = useResource<ListResponse<AccountTemplate>>('/api/v1/account-templates/');
  const [error, setError] = useApiError(),
    [busy, setBusy] = useState(false),
    msg = useApiMessage();
  const proto = Form.useWatch('protocol', form);
  const k8s = ['k8s', 'kubernetes'].includes(proto ?? '');
  const tokens = Form.useWatch('use_token_request', form);
  const save = async (values: Partial<Account>) => {
    const payload = { ...values };
    if (!payload.secret_id) delete payload.secret_id;
    const send = async () => {
      setBusy(true);
      try {
        if (a) {
          delete payload.asset_id;
          delete payload.protocol;
          await api.patch('/api/v1/accounts/' + a.id, payload);
        } else await api.post('/api/v1/accounts/', payload);
        msg.success(t(a ? 'console.accounts.updated' : 'console.accounts.created'));
        saved();
      } finally {
        setBusy(false);
      }
    };
    if (
      a &&
      (payload.secret_id ||
        a.status !== values.status ||
        (a.use_token_request && !values.use_token_request) ||
        a.credential_type !== values.credential_type)
    ) {
      await confirmLocal({
        title: t('console.accounts.changeAccess'),
        description: a.username,
        impacts: [t('console.accounts.changeImpact')],
        onConfirm: send
      });
    } else
      try {
        await send();
      } catch (e) {
        setError(e);
      }
  };
  return (
    <DetailDrawer
      rootClassName="jg-drawer"
      width={mobile ? '100%' : 520}
      title={t(a ? 'console.accounts.edit' : 'console.accounts.create')}
      onClose={close}
      closable={!busy}
      keyboard={!busy}
      maskClosable={!busy}
      footer={
        <div className="jg-row">
          <Button onClick={close} disabled={busy}>
            {t('common.actions.cancel')}
          </Button>
          <Button loading={busy} type="primary" onClick={() => form.submit()}>
            {t('common.actions.save')}
          </Button>
        </div>
      }
    >
      {error && <DataState variant="error" message={error} />}
      <Form
        form={form}
        layout="vertical"
        onFinish={save}
        disabled={busy}
        initialValues={
          a
            ? { ...a, secret_id: undefined }
            : {
                protocol: 'ssh',
                credential_type: 'private_key',
                status: 'active',
                rotation_policy: 'manual',
                token_ttl_seconds: 900
              }
        }
      >
        <Form.Item label={t('common.table.asset')} name="asset_id" rules={[{ required: true }]}>
          <Select
            disabled={!!a}
            showSearch
            optionFilterProp="label"
            options={assets.map((v) => ({ value: v.id, label: v.name + ' · ' + v.address }))}
          />
        </Form.Item>
        <Form.Item label={t('console.accounts.template')} name="template_id">
          <Select
            allowClear
            options={templates.data?.items.map((v) => ({ value: v.id, label: v.name }))}
            onChange={(id) => {
              const template = templates.data?.items.find((v) => v.id === id);
              if (template)
                form.setFieldsValue({ username: template.default_username, protocol: a?.protocol ?? template.protocol });
            }}
          />
        </Form.Item>
        <Form.Item label={t('common.table.username')} name="username" rules={[{ required: true, whitespace: true }]}>
          <Input maxLength={100} />
        </Form.Item>
        <Form.Item label={t('common.table.protocol')} name="protocol">
          <Select disabled={!!a} options={protocols} />
        </Form.Item>
        <Form.Item label={t('common.table.method')} name="credential_type">
          <Select
            options={[
              { value: 'private_key', label: t('console.accounts.key') },
              { value: 'password', label: t('console.audit.passwordMethod') }
            ]}
          />
        </Form.Item>
        <Form.Item label={t('console.accounts.secret')} name="secret_id" rules={[{ required: !a, whitespace: true }]}>
          <Input.Password
            autoComplete="off"
            placeholder={a ? t('console.accounts.secretMasked') : undefined}
            maxLength={120}
          />
        </Form.Item>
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
