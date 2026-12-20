import { useI18n } from '../../i18n';
import { Alert, Button, Card, Form, Input, Space, Switch, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiError, useApiMessage } from '../pageUtils';

type OAuth2Settings = {
  enabled: boolean;
  display_name: string;
  authorization_endpoint: string;
  token_endpoint: string;
  userinfo_endpoint: string;
  client_id: string;
  client_secret_configured: boolean;
  scopes: string;
  callback_url: string;
};

type OAuth2FormValues = Omit<OAuth2Settings, 'client_secret_configured' | 'callback_url'> & {
  client_secret?: string;
};

export function OAuth2SettingsCard() {
  const { t } = useI18n();
  const { api } = useAuth();
  const messages = useApiMessage();
  const settings = useApiData(() => api.get<OAuth2Settings>('/api/v1/auth/oauth2/settings'), []);
  const [form] = Form.useForm<OAuth2FormValues>();
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useApiError();

  useEffect(() => {
    if (!settings.data) {
      return;
    }
    form.setFieldsValue({
      enabled: settings.data.enabled,
      display_name: settings.data.display_name,
      authorization_endpoint: settings.data.authorization_endpoint,
      token_endpoint: settings.data.token_endpoint,
      userinfo_endpoint: settings.data.userinfo_endpoint,
      client_id: settings.data.client_id,
      client_secret: '',
      scopes: settings.data.scopes || 'openid profile email'
    });
  }, [form, settings.data]);

  const save = async (values: OAuth2FormValues) => {
    setSubmitting(true);
    setSubmitError('');
    try {
      const saved = await api.put<OAuth2Settings>('/api/v1/auth/oauth2/settings', {
        enabled: values.enabled,
        display_name: values.display_name,
        authorization_endpoint: values.authorization_endpoint,
        token_endpoint: values.token_endpoint,
        userinfo_endpoint: values.userinfo_endpoint,
        client_id: values.client_id,
        client_secret: values.client_secret ?? '',
        scopes: values.scopes || 'openid profile email'
      });
      form.setFieldsValue({
        enabled: saved.enabled,
        display_name: saved.display_name,
        authorization_endpoint: saved.authorization_endpoint,
        token_endpoint: saved.token_endpoint,
        userinfo_endpoint: saved.userinfo_endpoint,
        client_id: saved.client_id,
        client_secret: '',
        scopes: saved.scopes
      });
      settings.reload();
      messages.success(t('console.providers.oauthSaved'));
    } catch (err: unknown) {
      setSubmitError(err);
    } finally {
      setSubmitting(false);
    }
  };

  const callbackUrl = settings.data?.callback_url ?? '';

  return (
    <Card title="OAuth2">
      {settings.loading ? <LoadingState /> : null}
      {settings.error ? <ErrorState message={settings.error} requestId={settings.requestId} onRetry={settings.reload} /> : null}
      {!settings.loading && !settings.error ? (
        <Space direction="vertical" size="middle" style={{ width: '100%' }}>
          <Typography.Paragraph type="secondary" style={{ marginBottom: 0 }}>
            {t('console.providers.oauthHint')}
          </Typography.Paragraph>
          {submitError ? <Alert showIcon type="error" message={submitError} /> : null}
          <Form form={form} layout="vertical" onFinish={(values) => void save(values)}>
            <Form.Item label={t('console.jobs.enabled')} name="enabled" valuePropName="checked"><Switch /></Form.Item>
            <Form.Item label={t('console.providers.name')} name="display_name" rules={[{ required: true, message: t('console.providers.nameRequired') }]}>
              <Input placeholder={t('console.providers.oauthExample')} />
            </Form.Item>
            <Form.Item label="Authorization endpoint" name="authorization_endpoint" rules={[{ required: true, message: t('console.providers.authorization') }]}>
              <Input placeholder="https://idp.example.com/oauth/authorize" />
            </Form.Item>
            <Form.Item label="Token endpoint" name="token_endpoint" rules={[{ required: true, message: t('console.providers.token') }]}>
              <Input placeholder="https://idp.example.com/oauth/token" />
            </Form.Item>
            <Form.Item label="Userinfo endpoint" name="userinfo_endpoint" rules={[{ required: true, message: t('console.providers.userInfo') }]}>
              <Input placeholder="https://idp.example.com/oauth/userinfo" />
            </Form.Item>
            <Form.Item label="Client ID" name="client_id" rules={[{ required: true, message: t('console.providers.clientId') }]}>
              <Input autoComplete="off" />
            </Form.Item>
            <Form.Item label="Client Secret" name="client_secret">
              <Input.Password autoComplete="new-password" placeholder={settings.data?.client_secret_configured ? t('console.providers.stored') : t('console.providers.clientSecret')} />
            </Form.Item>
            <Form.Item label={t('console.providers.scope')} name="scopes"><Input placeholder="openid profile email" /></Form.Item>
            <Form.Item label={t('console.providers.callback')}>
              <Space.Compact style={{ width: '100%' }}>
                <Input readOnly value={callbackUrl} />
                <Button
                  onClick={() => {
                    if (!callbackUrl) return;
                    void navigator.clipboard.writeText(callbackUrl).then(
                      () => messages.success(t('console.providers.copied')),
                      () => messages.error(t('common.actions.copyFailed'))
                    );
                  }}
                >
                  {t('console.providers.copy')}
                </Button>
              </Space.Compact>
            </Form.Item>
            <Button type="primary" htmlType="submit" loading={submitting}>{t('console.providers.oauthSave')}</Button>
          </Form>
        </Space>
      ) : null}
    </Card>
  );
}
