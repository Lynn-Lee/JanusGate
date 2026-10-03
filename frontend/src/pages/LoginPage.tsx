import { LockOutlined, UserOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Form, Input, Typography } from 'antd';
import { useEffect, useState } from 'react';
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';

type OidcLoginOption = {
  enabled: boolean;
  display_name: string;
};

type OAuth2LoginOption = OidcLoginOption;

export function LoginPage() {
  const {
    login,
    verifyTwoFa,
    cancelTwoFa,
    completeOidcTicket,
    completeOAuth2Ticket,
    completeCasTicket,
    completeSamlTicket,
    pendingTwoFa,
    mfaMethod,
    isAuthenticated,
    api
  } = useAuth();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [oidcOption, setOidcOption] = useState<OidcLoginOption | null>(null);
  const [oauth2Option, setOauth2Option] = useState<OAuth2LoginOption | null>(null);
  const [casOption, setCasOption] = useState<OAuth2LoginOption | null>(null);
  const [samlOption, setSamlOption] = useState<OAuth2LoginOption | null>(null);
  const [form] = Form.useForm();

  useEffect(() => {
    let cancelled = false;
    void Promise.all([
      api.get<OidcLoginOption>('/api/v1/auth/oidc/login-options').catch(() => ({ enabled: false, display_name: '' })),
      api.get<OAuth2LoginOption>('/api/v1/auth/oauth2/login-options').catch(() => ({ enabled: false, display_name: '' })),
      api.get<OAuth2LoginOption>('/api/v1/auth/cas/login-options').catch(() => ({ enabled: false, display_name: '' })),
      api.get<OAuth2LoginOption>('/api/v1/auth/saml/login-options').catch(() => ({ enabled: false, display_name: '' }))
    ]).then(([oidc, oauth2, cas, saml]) => {
      if (!cancelled) {
        setOidcOption(oidc);
        setOauth2Option(oauth2);
        setCasOption(cas);
        setSamlOption(saml);
      }
    });
    return () => {
      cancelled = true;
    };
  }, [api]);

  useEffect(() => {
    const ticket = searchParams.get('ticket');
    const authError = searchParams.get('error');
    if (authError) {
      setError(authError);
      setSearchParams({}, { replace: true });
      return;
    }
    if (!ticket || isAuthenticated || pendingTwoFa) {
      return;
    }
    let cancelled = false;
    setLoading(true);
    setError('');
    const providerParam = searchParams.get('provider');
    const completeTicket =
      providerParam === 'oauth2'
        ? completeOAuth2Ticket
        : providerParam === 'cas'
          ? completeCasTicket
          : providerParam === 'saml'
            ? completeSamlTicket
            : completeOidcTicket;
    completeTicket(ticket)
      .then((result) => {
        if (cancelled) {
          return;
        }
        setSearchParams({}, { replace: true });
        if (result.status === 'authenticated') {
          navigate('/assets');
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setError(err instanceof Error ? err.message : '无法登录');
          setSearchParams({}, { replace: true });
        }
      })
      .finally(() => {
        if (!cancelled) {
          setLoading(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [completeCasTicket, completeOAuth2Ticket, completeOidcTicket, completeSamlTicket, isAuthenticated, navigate, pendingTwoFa, searchParams, setSearchParams]);

  if (isAuthenticated) {
    return <Navigate to="/assets" replace />;
  }

  const showOidcButton = Boolean(oidcOption?.enabled && oidcOption.display_name);
  const showOAuth2Button = Boolean(oauth2Option?.enabled && oauth2Option.display_name);
  const showCasButton = Boolean(casOption?.enabled && casOption.display_name);
  const showSamlButton = Boolean(samlOption?.enabled && samlOption.display_name);

  return (
    <main className="jg-login-page">
      <Card className="jg-login-card">
        <Typography.Title level={2}>登录 JanusGate</Typography.Title>
        <Typography.Paragraph type="secondary">
          {pendingTwoFa
            ? mfaMethod === 'email'
              ? '账号已完成密码校验，请输入刚刚发到邮箱的 6 位验证码。'
              : mfaMethod === 'sms'
                ? '账号已完成密码校验，请输入刚刚发到手机的 6 位验证码。'
                : '账号已完成密码校验，请输入认证器中的 6 位动态验证码。'
            : '进入 Phase 3 MVP 控制台，完成 JIT 申请、审批、会话和审计闭环。'}
        </Typography.Paragraph>
        {error ? <Alert showIcon type="error" message={error} className="jg-block" /> : null}
        {pendingTwoFa ? (
          <Form
            layout="vertical"
            onFinish={async (values: { totpCode: string }) => {
              setError('');
              setLoading(true);
              try {
                await verifyTwoFa(values.totpCode);
                navigate('/assets');
              } catch (err) {
                setError(err instanceof Error ? err.message : 'MFA 验证失败');
              } finally {
                setLoading(false);
              }
            }}
          >
            <Typography.Title level={3}>输入 MFA 验证码</Typography.Title>
            <Form.Item
              label={
                mfaMethod === 'email' ? '6 位邮件验证码' : mfaMethod === 'sms' ? '6 位短信验证码' : '6 位 TOTP 验证码'
              }
              name="totpCode"
              rules={[
                { required: true, message: '请输入 6 位 TOTP 验证码' },
                { pattern: /^\d{6}$/, message: '验证码必须为 6 位数字' }
              ]}
            >
              <Input prefix={<LockOutlined />} autoComplete="one-time-code" inputMode="numeric" maxLength={6} />
            </Form.Item>
            <div className="jg-login-actions">
              <Button
                block
                onClick={() => {
                  cancelTwoFa();
                  setError('');
                }}
                disabled={loading}
              >
                返回账号密码登录
              </Button>
              <Button block type="primary" htmlType="submit" size="large" loading={loading} aria-label="验证并登录">
                验证并登录
              </Button>
            </div>
          </Form>
        ) : (
          <>
            <Form
              form={form}
              layout="vertical"
              onFinish={async (values: { username: string; password: string }) => {
                setError('');
                setLoading(true);
                try {
                  const result = await login(values.username, values.password);
                  if (result.status === 'authenticated') {
                    navigate('/assets');
                  }
                } catch (err) {
                  setError(err instanceof Error ? err.message : '登录失败');
                } finally {
                  setLoading(false);
                }
              }}
            >
              <Form.Item label="用户名 / 邮箱" name="username" rules={[{ required: true, message: '请输入用户名或邮箱' }]}>
                <Input prefix={<UserOutlined />} autoComplete="username" />
              </Form.Item>
              <Form.Item label="密码" name="password" rules={[{ required: true, message: '请输入密码' }]}>
                <Input.Password prefix={<LockOutlined />} autoComplete="current-password" />
              </Form.Item>
              <Button block type="primary" htmlType="submit" size="large" loading={loading} aria-label="登录">
                登录
              </Button>
            </Form>
            {showOidcButton ? (
              <Button
                block
                size="large"
                className="jg-block"
                style={{ marginTop: 16 }}
                loading={loading}
                aria-label={`用 ${oidcOption?.display_name} 登录`}
                onClick={() => {
                  window.location.assign('/api/v1/auth/oidc/start?next=/assets');
                }}
              >
                {`用 ${oidcOption?.display_name} 登录`}
              </Button>
            ) : null}
            <Button
              block
              size="large"
              className="jg-block"
              style={{ marginTop: 16 }}
              loading={loading}
              aria-label="使用通行密钥"
              onClick={() => {
                const username = String(form.getFieldValue('username') || '');
                if (!username) {
                  setError('请先输入用户名');
                  return;
                }
                if (!('PublicKeyCredential' in window)) {
                  setError('当前浏览器不能使用通行密钥');
                  return;
                }
                setError('请在支持通行密钥的浏览器中完成验证');
              }}
            >
              使用通行密钥
            </Button>
            {showCasButton ? (
              <Button
                block
                size="large"
                className="jg-block"
                style={{ marginTop: 16 }}
                loading={loading}
                aria-label={`用 ${casOption?.display_name} 登录`}
                onClick={() => {
                  window.location.assign('/api/v1/auth/cas/start?next=/assets');
                }}
              >
                {`用 ${casOption?.display_name} 登录`}
              </Button>
            ) : null}
            {showSamlButton ? (
              <Button
                block
                size="large"
                className="jg-block"
                style={{ marginTop: 16 }}
                loading={loading}
                aria-label={`用 ${samlOption?.display_name} 登录`}
                onClick={() => {
                  window.location.assign('/api/v1/auth/saml/start?next=/assets');
                }}
              >
                {`用 ${samlOption?.display_name} 登录`}
              </Button>
            ) : null}
            {showOAuth2Button ? (
              <Button
                block
                size="large"
                className="jg-block"
                style={{ marginTop: 16 }}
                loading={loading}
                aria-label={`用 ${oauth2Option?.display_name} 登录`}
                onClick={() => {
                  window.location.assign('/api/v1/auth/oauth2/start?next=/assets');
                }}
              >
                {`用 ${oauth2Option?.display_name} 登录`}
              </Button>
            ) : null}
          </>
        )}
      </Card>
    </main>
  );
}
