import { useI18n } from '../../i18n';
import { Alert, Button, Card, Form, Input, InputNumber, Space, Switch, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData, useApiError, useApiMessage } from '../pageUtils';

type RadiusSettings = {
  enabled: boolean;
  host: string;
  port: number;
  timeout_seconds: number;
  nas_identifier: string;
  secret_configured: boolean;
};

type RadiusFormValues = Omit<RadiusSettings, 'secret_configured'> & {
  shared_secret?: string;
};

export function RadiusSettingsCard() {
  const { t } = useI18n();
  const { api } = useAuth();
  const messages = useApiMessage();
  const settings = useApiData(() => api.get<RadiusSettings>('/api/v1/auth/radius/settings'), []);
  const [form] = Form.useForm<RadiusFormValues>();
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useApiError();

  useEffect(() => {
    if (!settings.data) return;
    form.setFieldsValue({
      enabled: settings.data.enabled,
      host: settings.data.host,
      port: settings.data.port,
      timeout_seconds: settings.data.timeout_seconds,
      nas_identifier: settings.data.nas_identifier,
      shared_secret: ''
    });
  }, [form, settings.data]);

  const save = async (values: RadiusFormValues) => {
    setSubmitting(true);
    setSubmitError('');
    try {
      await api.put('/api/v1/auth/radius/settings', {
        enabled: values.enabled,
        host: values.host,
        port: values.port,
        timeout_seconds: values.timeout_seconds,
        nas_identifier: values.nas_identifier,
        shared_secret: values.shared_secret || null
      });
      form.setFieldValue('shared_secret', '');
      messages.success(t('console.providers.radiusSaved'));
      settings.reload();
    } catch (error) {
      setSubmitError(error);
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card title={t('console.providers.radius')}>
      <Typography.Paragraph type="secondary">
        {t('console.providers.radiusHint')}
      </Typography.Paragraph>
      {settings.loading ? <LoadingState /> : null}
      {settings.error ? <ErrorState message={settings.error} requestId={settings.requestId} onRetry={settings.reload} /> : null}
      {submitError ? <Alert type="error" message={submitError} showIcon /> : null}
      <Form form={form} layout="vertical" onFinish={(values) => void save(values)}>
        <Form.Item label={t('console.jobs.enabled')} name="enabled" valuePropName="checked">
          <Switch />
        </Form.Item>
        <Form.Item label={t('console.providers.server')} name="host">
          <Input autoComplete="off" placeholder="radius.example.test" />
        </Form.Item>
        <Space>
          <Form.Item label={t('console.providers.port')} name="port">
            <InputNumber min={1} max={65535} />
          </Form.Item>
          <Form.Item label={t('console.providers.timeout')} name="timeout_seconds">
            <InputNumber min={1} max={30} />
          </Form.Item>
        </Space>
        <Form.Item label="NAS Identifier" name="nas_identifier">
          <Input autoComplete="off" />
        </Form.Item>
        <Form.Item
          label={settings.data?.secret_configured ? t('console.providers.configured') : t('console.providers.shared')}
          name="shared_secret"
        >
          <Input.Password autoComplete="off" />
        </Form.Item>
        <Button type="primary" htmlType="submit" loading={submitting}>
          {t('console.providers.radiusSave')}
        </Button>
      </Form>
    </Card>
  );
}
