import { Alert, Button, Card, Form, Input, InputNumber, Space, Switch, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';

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
  const { api } = useAuth();
  const messages = useApiMessage();
  const settings = useApiData(() => api.get<RadiusSettings>('/api/v1/auth/radius/settings'), []);
  const [form] = Form.useForm<RadiusFormValues>();
  const [submitting, setSubmitting] = useState(false);
  const [submitError, setSubmitError] = useState('');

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
      messages.success('RADIUS 配置已保存');
      settings.reload();
    } catch (error) {
      setSubmitError(getErrorMessage(error));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Card title="RADIUS 认证源">
      <Typography.Paragraph type="secondary">
        本地口令失败后，用 RADIUS 校验已有用户。共享密钥只加密保存，页面不回显。
      </Typography.Paragraph>
      {settings.loading ? <LoadingState /> : null}
      {settings.error ? <ErrorState message={settings.error} requestId={settings.requestId} onRetry={settings.reload} /> : null}
      {submitError ? <Alert type="error" message={submitError} showIcon /> : null}
      <Form form={form} layout="vertical" onFinish={(values) => void save(values)}>
        <Form.Item label="启用" name="enabled" valuePropName="checked">
          <Switch />
        </Form.Item>
        <Form.Item label="服务器" name="host">
          <Input autoComplete="off" placeholder="radius.example.test" />
        </Form.Item>
        <Space>
          <Form.Item label="端口" name="port">
            <InputNumber min={1} max={65535} />
          </Form.Item>
          <Form.Item label="超时（秒）" name="timeout_seconds">
            <InputNumber min={1} max={30} />
          </Form.Item>
        </Space>
        <Form.Item label="NAS Identifier" name="nas_identifier">
          <Input autoComplete="off" />
        </Form.Item>
        <Form.Item
          label={settings.data?.secret_configured ? '共享密钥（已配置，留空则不修改）' : '共享密钥'}
          name="shared_secret"
        >
          <Input.Password autoComplete="off" />
        </Form.Item>
        <Button type="primary" htmlType="submit" loading={submitting}>
          保存 RADIUS
        </Button>
      </Form>
    </Card>
  );
}
