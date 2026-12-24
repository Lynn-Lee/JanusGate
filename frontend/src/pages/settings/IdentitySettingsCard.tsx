import { Button, Card, Form, Input, Switch, Typography } from 'antd';
import { useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useApiMessage } from '../pageUtils';
import { useResource } from '../queries';
import { QueryBlock } from '../QueryBlock';

type Settings = {
  enabled: boolean; display_name: string; sso_url?: string; server_url?: string;
  idp_entity_id?: string; certificate_configured?: boolean; acs_url?: string; callback_url?: string
};

export function IdentitySettingsCard({ provider }: { provider: 'saml' | 'cas' }) {
  const { t } = useI18n();
  const { api } = useAuth();
  const toast = useApiMessage();
  const path = '/api/v1/auth/' + provider + '/settings';
  const query = useResource<Settings>(path);
  const [busy, setBusy] = useState(false);
  const saml = provider === 'saml';
  const callback = query.data?.acs_url ?? query.data?.callback_url;
  return <Card title={t(saml ? 'console.settings.samlTitle' : 'console.settings.casTitle')}>
    <QueryBlock query={query}>
      {query.data && <Form layout="vertical" initialValues={query.data} disabled={busy}
        onFinish={async values => {
          setBusy(true);
          try {
            await api.put(path, { ...values, certificate_pem: values.certificate_pem || undefined });
            toast.success(t('console.settings.saved'));
            query.reload();
          } catch (error) { toast.error(error); }
          finally { setBusy(false); }
        }}>
        <Form.Item name="enabled" valuePropName="checked" label={t('common.actions.enable')}><Switch /></Form.Item>
        <Form.Item name="display_name" label={t('console.settings.display')}><Input maxLength={100} /></Form.Item>
        <Form.Item name={saml ? 'sso_url' : 'server_url'} label={saml ? 'SSO URL' : 'Server URL'}
          rules={[{ type: 'url' }]}><Input maxLength={512} /></Form.Item>
        {saml && <Form.Item name="idp_entity_id" label="IdP Entity ID"><Input maxLength={512} /></Form.Item>}
        {saml && <Form.Item name="certificate_pem" label={t('console.settings.certificate')}
          extra={query.data.certificate_configured && t('console.settings.keep')}><Input.TextArea rows={6} className="jg-mono" /></Form.Item>}
        {callback && <Typography.Paragraph copyable>{callback}</Typography.Paragraph>}
        <Button type="primary" htmlType="submit" loading={busy}>{t('common.actions.save')}</Button>
      </Form>}
    </QueryBlock>
  </Card>;
}
