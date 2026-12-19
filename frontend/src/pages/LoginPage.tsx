import { LockOutlined, UserOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Form, Input, Space, Typography } from 'antd';
import type { ApiError } from '../api/client';
import { useEffect, useState } from 'react';
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth, type SecurityKeyAssertion, type SecurityKeyLoginOptions } from '../auth/AuthContext';
import { requestSecurityKeyAssertion } from '../auth/webauthn';

type OidcLoginOption = {
  enabled: boolean;
  display_name: string;
};

type OAuth2LoginOption = OidcLoginOption;

const LOGIN_RATE_LIMIT_MESSAGE = '尝试过于频繁，请稍后再试';

function loginRateLimitMessage(err: unknown): string | null {
  const apiErr = err as ApiError;
  if (apiErr?.status === 429) return LOGIN_RATE_LIMIT_MESSAGE;
  return null;
}

export function LoginPage() {
  const {
    login,
    verifyTwoFa,
    prepareSecurityKeyLogin,
    completeSecurityKeyLogin,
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
  const [loginReview, setLoginReview] = useState<{
    message: string;
    subtitle?: string;
    canApply: boolean;
    username: string;
    password: string;
  } | null>(null);
  const [applyLoading, setApplyLoading] = useState(false);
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
        {pendingTwoFa && mfaMethod === 'security_key' ? null : (
          <Typography.Paragraph type="secondary">
            {pendingTwoFa
              ? mfaMethod === 'email'
                ? '账号已完成密码校验，请输入刚刚发到邮箱的 6 位验证码。'
                : mfaMethod === 'sms'
                  ? '账号已完成密码校验，请输入刚刚发到手机的 6 位验证码。'
                  : '账号已完成密码校验，请输入认证器中的 6 位动态验证码。'
              : '进入 JanusGate 控制台，完成 JIT 申请、审批、会话和审计闭环。'}
          </Typography.Paragraph>
        )}
        {error ? <Alert showIcon role="alert" type="error" message={error} className="jg-block" /> : null}
        {loading ? (
          <div role="status" className="jg-visually-hidden">
            正在登录…
          </div>
        ) : null}
        {loginReview ? (
          <Alert
            showIcon
            type="warning"
            className="jg-block"
            message={loginReview.message}
            description={
              <Space direction="vertical" style={{ width: '100%' }}>
                {loginReview.subtitle ? <span>{loginReview.subtitle}</span> : null}
                {loginReview.canApply ? (
                  <Button
                    type="primary"
                    loading={applyLoading}
                    onClick={async () => {
                      setApplyLoading(true);
                      try {
                        const result = await api.post<{
                          message?: string;
                          subtitle?: string;
                          reused?: boolean;
                        }>('/api/v1/auth/login-requests', {
                          username: loginReview.username,
                          password: loginReview.password
                        });
                        setLoginReview({
                          ...loginReview,
                          message: result.message || '登录待复核',
                          subtitle: result.subtitle || (result.reused ? '已有待审申请' : '')
                        });
                      } catch (err) {
                        setError(loginRateLimitMessage(err) ?? (err instanceof Error ? err.message : '申请失败'));
                      } finally {
                        setApplyLoading(false);
                      }
                    }}
                  >
                    申请登录
                  </Button>
                ) : null}
              </Space>
            }
          />
        ) : null}
        {pendingTwoFa && mfaMethod === 'security_key' ? (
          <SecurityKeyLoginStep
            prepare={prepareSecurityKeyLogin}
            complete={completeSecurityKeyLogin}
            onBack={() => {
              cancelTwoFa();
              setError('');
            }}
            onSuccess={() => navigate('/assets')}
          />
        ) : pendingTwoFa ? (
          <Form
            layout="vertical"
            onFinish={async (values: { totpCode: string }) => {
              setError('');
              setLoading(true);
              try {
                await verifyTwoFa(values.totpCode);
                navigate('/assets');
              } catch (err) {
                setError(loginRateLimitMessage(err) ?? (err instanceof Error ? err.message : 'MFA 验证失败'));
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
              <Input prefix={<LockOutlined aria-hidden />} autoComplete="one-time-code" inputMode="numeric" maxLength={6} />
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
                setLoginReview(null);
                setLoading(true);
                try {
                  const result = await login(values.username, values.password);
                  if (result.status === 'authenticated') {
                    navigate('/assets');
                  }
                } catch (err) {
                  const apiErr = err as ApiError;
                  const detail = apiErr?.detail;
                  const code =
                    apiErr?.code ||
                    (detail && typeof detail === 'object' && detail !== null && 'code' in detail
                      ? String((detail as { code?: string }).code || '')
                      : '');
                  if (code === 'LOGIN_REVIEW_REQUIRED') {
                    const message =
                      (detail && typeof detail === 'object' && detail !== null && 'message' in detail
                        ? String((detail as { message?: string }).message || '')
                        : '') ||
                      apiErr.message ||
                      '登录待复核';
                    const reused =
                      detail && typeof detail === 'object' && detail !== null && 'reused' in detail
                        ? Boolean((detail as { reused?: boolean }).reused)
                        : false;
                    setLoginReview({
                      message,
                      subtitle: reused ? '已有待审申请' : '',
                      canApply: true,
                      username: values.username,
                      password: values.password
                    });
                    setError('');
                  } else {
                    setError(loginRateLimitMessage(err) ?? (err instanceof Error ? err.message : '登录失败'));
                  }
                } finally {
                  setLoading(false);
                }
              }}
            >
              <Form.Item label="用户名 / 邮箱" name="username" rules={[{ required: true, message: '请输入用户名或邮箱' }]}>
                <Input prefix={<UserOutlined aria-hidden />} autoComplete="username" />
              </Form.Item>
              <Form.Item label="密码" name="password" rules={[{ required: true, message: '请输入密码' }]}>
                <Input.Password prefix={<LockOutlined aria-hidden />} autoComplete="current-password" />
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

function SecurityKeyLoginStep({
  prepare,
  complete,
  onBack,
  onSuccess
}: {
  prepare: () => Promise<SecurityKeyLoginOptions>;
  complete: (assertion: SecurityKeyAssertion) => Promise<void>;
  onBack: () => void;
  onSuccess: () => void;
}) {
  const [failed, setFailed] = useState(false);
  const [failureMessage, setFailureMessage] = useState('无法登录');
  const [busy, setBusy] = useState(false);

  const start = async () => {
    setBusy(true);
    setFailed(false);
    setFailureMessage('无法登录');
    try {
      const options = await prepare();
      const assertion = await requestSecurityKeyAssertion({
        challenge: options.challenge,
        rpId: options.rp_id,
        allowCredentials: options.allow_credentials,
        timeoutMs: options.timeout_ms
      });
      await complete({
        challenge_id: options.challenge_id,
        credential_id: assertion.credential_id,
        client_data_json: assertion.client_data_json,
        authenticator_data: assertion.authenticator_data,
        signature: assertion.signature
      });
      onSuccess();
    } catch (err) {
      setFailureMessage(loginRateLimitMessage(err) ?? '无法登录');
      setFailed(true);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Space direction="vertical" size="middle" style={{ width: '100%' }}>
      {failed ? (
        <>
          <Alert showIcon role="alert" type="error" message={failureMessage} />
          <Button autoInsertSpace={false} block onClick={onBack}>
            返回登录
          </Button>
        </>
      ) : (
        <>
          <Typography.Paragraph style={{ marginBottom: 0 }}>请插入 UKey 并按提示操作</Typography.Paragraph>
          <Button autoInsertSpace={false} block type="primary" size="large" loading={busy} onClick={() => void start()}>
            验证
          </Button>
        </>
      )}
      <Typography.Text type="secondary">UKey 丢失？请联系管理员清除后再登录。</Typography.Text>
    </Space>
  );
}
