import { ApartmentOutlined, AuditOutlined, KeyOutlined, LockOutlined, SafetyCertificateOutlined, SafetyOutlined, UsbOutlined, UserOutlined } from '@ant-design/icons';
import { Alert, Button, Divider, Form, Input } from 'antd';
import { useEffect, useRef, useState } from 'react';
import { Navigate, useLocation, useSearchParams } from 'react-router-dom';
import { version } from '../../package.json';
import type { ApiError } from '../api/client';
import { useAuth, type SecurityKeyLoginOptions } from '../auth/AuthContext';
import { requestSecurityKeyAssertion, WebAuthnCancelled } from '../auth/webauthn';
import { PreferenceControls } from '../components/shell/PreferenceControls';
import { useI18n, type TranslationKey } from '../i18n';
import { errorText } from '../i18n/errors';
import { BrandLogo, RequestId } from '../ui';

const AUTH_ERROR_CODE_MAP = new Map<string, TranslationKey>([
  ['sso_failed', 'errors.auth.ssoFailed'], ['sso_cancelled', 'errors.auth.ssoCancelled'],
  ['account_disabled', 'errors.auth.disabled'], ['rate_limited', 'errors.auth.rateLimited'],
  ['session_expired', 'errors.auth.expired']
]);
const providers = ['oidc', 'saml', 'oauth2', 'cas'] as const;
type Provider = typeof providers[number];
type LoginOption = { enabled: boolean; display_name: string; provider: Provider };
type Review = { username: string; token?: string; canApply: boolean; submitted: boolean };
type Failure = { key?: TranslationKey; apiError?: Partial<ApiError>; requestId?: string };

function loginError(error: unknown): Failure {
  const err = error as Partial<ApiError>;
  const key = err?.status === 429 ? 'errors.auth.rateLimited'
    : err?.code === 'INVALID_CREDENTIALS' ? 'errors.auth.credentials'
    : AUTH_ERROR_CODE_MAP.get(err?.code?.toLowerCase() ?? '');
  return { key, requestId: err?.requestId, apiError: err?.status ? err : undefined };
}

function LoginBrand() {
  const { t } = useI18n();
  return (
    <aside className="jg-login-brand">
      <BrandLogo size={36} />
      <div>
        <h2>{t('auth.brand.title')}</h2>
        <p>{t('auth.brand.description')}</p>
        <ul>
          <li><SafetyCertificateOutlined />{t('auth.brand.approval')}</li>
          <li><KeyOutlined />{t('auth.brand.vault')}</li>
          <li><AuditOutlined />{t('auth.brand.audit')}</li>
        </ul>
      </div>
      <small>© {new Date().getFullYear()} JanusGate · v{version}</small>
      <svg viewBox="0 0 400 460" fill="none" stroke="currentColor" aria-hidden>
        {[0, 1, 2, 3, 4, 5, 6].map(i => <path key={i}
          d={`M${20 + i * 16} 460V200a${180 - i * 16} ${180 - i * 16} 0 1 1 ${360 - i * 32} 0v260`} />)}
      </svg>
    </aside>
  );
}

function initialTenant(params: URLSearchParams) {
  const explicit = params.get('tenant_id') ?? params.get('tenant');
  if (explicit !== null) return explicit.trim();
  const host = window.location.hostname;
  const [first, ...rest] = host.split('.');
  if (!first || /^\d+$/.test(first) || ['www', 'login', 'console', 'app', 'janusgate'].includes(first)) return '';
  return rest.length >= 2 || rest[0] === 'localhost' ? first : '';
}

export function LoginPage({ authCapabilities = {} }: { authCapabilities?: { passkeyEnabled?: boolean } }) {
  const { t, locale } = useI18n();
  const {
    api, login, verifyTwoFa, pendingTwoFa, mfaMethod, isAuthenticated, cancelTwoFa,
    prepareSecurityKeyLogin, completeSecurityKeyLogin, completePasskeyLogin,
    completeOidcTicket, completeOAuth2Ticket, completeCasTicket, completeSamlTicket
  } = useAuth();
  const { state } = useLocation();
  const [params, setParams] = useSearchParams();
  const [detectedTenant] = useState(() => initialTenant(params));
  const [tenantInput, setTenant] = useState(detectedTenant);
  const tenant = tenantInput.trim();
  const tenantParam = tenant ? 'tenant_id=' + encodeURIComponent(tenant) : '';
  const [options, setOptions] = useState<LoginOption[]>([]);
  const [error, setError] = useState<Failure>();
  const [review, setReview] = useState<Review>();
  const [busy, setBusy] = useState(false);
  const [passkey, setPasskey] = useState<'idle' | 'challenging' | 'verifying' | 'cancelled'>('idle');
  const [form] = Form.useForm<{ username: string; password: string }>();
  const ticketUsed = useRef<string | null>(null);
  const next = params.get('next') ?? '/';
  const destination = /^\/(?![\\/])/.test(next) && !/^\/login(?:[/?#]|$)/.test(next) ? next : '/';
  const method = mfaMethod === 'email' || mfaMethod === 'sms' ? mfaMethod : 'totp';
  const keyStep = pendingTwoFa && mfaMethod === 'security_key';
  const [advertised, setAdvertised] = useState(false);
  useEffect(() => {
    let active = true;
    void api.get<{ passkey_enabled: boolean }>('/api/v1/auth/capabilities')
      .then(data => { if (active) setAdvertised(data.passkey_enabled === true); })
      .catch(() => { if (active) setAdvertised(false); });
    return () => { active = false; };
  }, [api]);
  const passkeyEnabled = authCapabilities.passkeyEnabled ?? advertised;
  const canShowPasskey = passkeyEnabled &&
    typeof window !== 'undefined' && Boolean(window.PublicKeyCredential);

  useEffect(() => {
    let cancelled = false;
    setOptions([]);
    const timer = setTimeout(() => void Promise.all(providers.map(async provider => {
      try {
        const data = await api.get<Omit<LoginOption, 'provider'>>(`/api/v1/auth/${provider}/login-options` + (tenantParam ? "?" + tenantParam : ""));
        return { ...data, provider };
      } catch {
        return { enabled: false, display_name: '', provider };
      }
    })).then(items => {
      if (!cancelled) setOptions(items.filter(item => item.enabled && item.display_name));
    }), tenantParam ? 250 : 0);
    return () => { cancelled = true; clearTimeout(timer); };
  }, [api, tenantParam]);

  useEffect(() => {
    const code = params.get('error');
    const ticket = params.get('ticket');
    if (code === null && !ticket) return;
    const clean = () => {
      const keep = new URLSearchParams();
      if (destination !== '/') keep.set('next', destination);
      for (const key of ['tenant_id', 'tenant']) {
        const value = params.get(key);
        if (value !== null) keep.set(key, value);
      }
      setParams(keep, { replace: true, state });
    };
    if (code !== null) {
      setError({ key: AUTH_ERROR_CODE_MAP.get(code) ?? 'errors.auth.failed' });
      clean();
      return;
    }
    if (!ticket || ticketUsed.current === ticket || isAuthenticated || pendingTwoFa) return;
    ticketUsed.current = ticket;
    const provider = params.get('provider');
    const exchange = provider === 'saml' ? completeSamlTicket : provider === 'oauth2'
      ? completeOAuth2Ticket : provider === 'cas' ? completeCasTicket : completeOidcTicket;
    clean();
    setBusy(true);
    void exchange(ticket).catch(err => setError(loginError(err))).finally(() => setBusy(false));
  }, [params, setParams, destination, state, completeSamlTicket, completeOAuth2Ticket, completeCasTicket,
    completeOidcTicket, pendingTwoFa, isAuthenticated]);

  if (isAuthenticated) return <Navigate to={destination} state={state} replace />;

  const run = async (action: () => Promise<unknown>) => {
    if (busy) return;
    setError(undefined);
    setBusy(true);
    try {
      await action();
    } catch (err) {
      setError(loginError(err));
    } finally {
      setBusy(false);
    }
  };

  const signIn = (values: { username: string; password: string }) => run(async () => {
    try {
      await login(values.username, values.password, tenant || undefined);
    } catch (err) {
      const apiError = err as ApiError;
      const detail = apiError.detail as { code?: string; can_apply?: boolean; review_token?: string; reused?: boolean } | undefined;
      if (apiError.code !== 'LOGIN_REVIEW_REQUIRED' && detail?.code !== 'LOGIN_REVIEW_REQUIRED') throw err;
      form.resetFields(['password']);
      setReview({ username: values.username, token: detail?.review_token,
        canApply: detail?.can_apply !== false, submitted: detail?.reused === true });
    }
  });

  const challenge = (isPasskey: boolean) => run(async () => {
    const username = form.getFieldValue('username')?.trim();
    if (isPasskey && !username) {
      form.setFields([{ name: 'username', errors: [t('auth.passkey.username')] }]);
      form.getFieldInstance('username')?.focus();
      return;
    }
    if (isPasskey) setPasskey('challenging');
    try {
      const options = isPasskey
        ? await api.post<SecurityKeyLoginOptions>('/api/v1/auth/passkeys/login/options', { username, tenant_id: tenant || undefined })
        : await prepareSecurityKeyLogin();
      const assertion = await requestSecurityKeyAssertion({
        challenge: options.challenge, rpId: options.rp_id, allowCredentials: options.allow_credentials ?? [],
        timeoutMs: options.timeout_ms ?? 60000, userVerification: isPasskey ? 'required' : 'discouraged'
      });
      const payload = { challenge_id: options.challenge_id, ...assertion };
      if (isPasskey) {
        setPasskey('verifying');
        await completePasskeyLogin(payload);
        setPasskey('idle');
      } else await completeSecurityKeyLogin(payload);
    } catch (err) {
      if (isPasskey && err instanceof WebAuthnCancelled) {
        setPasskey('cancelled');
        return;
      }
      setPasskey('idle');
      throw err;
    }
  });

  const back = () => {
    cancelTwoFa();
    setReview(undefined);
    setError(undefined);
    setPasskey('idle');
  };

  return (
    <main className="jg-login-page">
      <LoginBrand />
      <section className="jg-login-panel">
        <div className="jg-login-controls"><BrandLogo /><PreferenceControls /></div>
        <div className="jg-login-card">
          <h1>{keyStep ? t('auth.mfa.keyTitle') : pendingTwoFa ? t(`auth.mfa.${method}Title`) : t('auth.login.title')}</h1>
          {!review && <p>{keyStep ? <><UsbOutlined /> {t('auth.mfa.keyPrompt')}</>
            : pendingTwoFa ? t(`auth.mfa.${method}Prompt`) : t('auth.login.subtitle')}</p>}
          {error && <Alert showIcon role="alert" type="error" className="jg-block"
            message={error.key ? t(error.key) : error.apiError ? errorText(error.apiError, locale) : t('errors.auth.failed')}
            description={error.requestId && <RequestId value={error.requestId} />} />}
          {busy && <span role="status" className="jg-visually-hidden">{t('auth.login.loading')}</span>}
          {review ? (
            <div className="jg-stack-md">
              <Alert showIcon type={review.submitted ? 'info' : 'warning'}
                message={t(review.submitted ? 'auth.review.submitted' : 'auth.review.title')} />
              {!review.submitted && review.canApply && (
                <Form layout="vertical" size="large" disabled={busy} clearOnDestroy
                  onFinish={({ password }) => run(async () => {
                    await api.post('/api/v1/auth/login-requests', review.token
                      ? { review_token: review.token } : { username: review.username, password, tenant_id: tenant || undefined });
                    setReview({ ...review, token: undefined, submitted: true });
                  })}>
                  {!review.token && <Form.Item name="password" label={t('auth.review.password')}
                    rules={[{ required: true, message: t('auth.login.enterPassword') }]}>
                    <Input.Password autoComplete="current-password" />
                  </Form.Item>}
                  <Button block type="primary" htmlType="submit" loading={busy}>{t('auth.review.submit')}</Button>
                </Form>
              )}
              <Button size="large" disabled={busy} onClick={back}>{t('auth.review.back')}</Button>
            </div>
          ) : keyStep ? (
            <div className="jg-stack-md">
              <Button size="large" type="primary" loading={busy} onClick={() => challenge(false)}>{t('auth.mfa.keyStart')}</Button>
              <Button size="large" disabled={busy} onClick={back}>{t('auth.login.back')}</Button>
              <small>{t('auth.mfa.keyHelp')}</small>
            </div>
          ) : pendingTwoFa ? (
            <Form key="mfa" layout="vertical" size="large" disabled={busy}
              onFinish={({ code }) => run(() => verifyTwoFa(code))}>
              <Form.Item label={t(`auth.mfa.${method}Label`)} name="code"
                rules={[{ required: true, pattern: /^\d{6}$/, message: t(`auth.mfa.${method}Error`) }]}>
                <Input prefix={<LockOutlined aria-hidden />} autoComplete="one-time-code" inputMode="numeric" maxLength={6} />
              </Form.Item>
              <div className="jg-stack-sm">
                <Button type="primary" htmlType="submit" loading={busy}>{t('auth.login.verify')}</Button>
                <Button onClick={back}>{t('auth.login.back')}</Button>
              </div>
            </Form>
          ) : (
            <>
              <Form key="login" form={form} clearOnDestroy layout="vertical" size="large" disabled={busy} onFinish={signIn}>
                <Form.Item label={t('auth.login.tenant')} htmlFor="tenant"
                  extra={detectedTenant && tenant === detectedTenant
                    ? t('auth.login.tenantAutoHint', { tenant: detectedTenant }) : undefined}>
                  <Input id="tenant" prefix={<ApartmentOutlined aria-hidden />} autoComplete="off" maxLength={64} value={tenantInput} disabled={busy}
                    onChange={event => setTenant(event.target.value)} />
                </Form.Item>
                <Form.Item label={t('auth.login.username')} name="username" rules={[{ required: true, message: t('auth.login.enterUsername') }]}>
                  <Input prefix={<UserOutlined aria-hidden />} autoComplete="username" />
                </Form.Item>
                <Form.Item label={t('auth.login.password')} name="password" rules={[{ required: true, message: t('auth.login.enterPassword') }]}>
                  <Input.Password prefix={<LockOutlined aria-hidden />} autoComplete="current-password" />
                </Form.Item>
                <Button block type="primary" htmlType="submit" loading={busy && passkey !== 'challenging' && passkey !== 'verifying'}
                  aria-label={t('auth.login.submit')}>{t('auth.login.submit')}</Button>
              </Form>
              {!!options.length && <Divider plain>{t('auth.login.sso')}</Divider>}
              <div className="jg-sso">
                {canShowPasskey && <Button size="large" block icon={<KeyOutlined />} disabled={busy}
                  loading={passkey === 'challenging' || passkey === 'verifying'}
                  onClick={() => challenge(true)}>{t('auth.passkey.submit')}</Button>}
                {passkey === 'cancelled' && <small>{t('auth.passkey.cancelled')}</small>}
                {options.map(({ provider, display_name }) => (
                  <Button size="large" block key={provider} icon={<SafetyOutlined aria-hidden />} disabled={busy}
                    onClick={() => window.location.assign(`/api/v1/auth/${provider}/start?next=${encodeURIComponent(destination)}` + (tenantParam ? "&" + tenantParam : ""))}>
                    {t('auth.login.provider', { name: display_name })}
                  </Button>
                ))}
                {passkeyEnabled && !canShowPasskey && <small>{t('auth.passkey.unsupported')}</small>}
              </div>
            </>
          )}
        </div>
      </section>
    </main>
  );
}
