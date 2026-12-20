import { translator, useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Alert, Button, Card, Form, Input, Modal, Space, Typography } from 'antd';
import { useCallback, useEffect, useState } from 'react';
import type { ApiError } from '../../api/client';
import { useAuth } from '../../auth/AuthContext';
import {
  WebAuthnCancelled,
  WebAuthnFailed,
  createSecurityKey,
  requestSecurityKeyAssertion,
  type PublicKeyDescriptor
} from '../../auth/webauthn';

type SecurityKeyItem = { id: number; name: string; created_at: string };
type SecurityKeyList = { items: SecurityKeyItem[]; total: number };
type StepUpOptions = {
  method: string;
  challenge_id?: string;
  challenge?: string;
  rp_id?: string;
  allow_credentials?: PublicKeyDescriptor[];
  timeout_ms?: number;
};
type RegisterOptions = {
  challenge_id: string;
  challenge: string;
  rp_id: string;
  rp_name: string;
  user_id: string;
  user_name: string;
  user_display_name: string;
  exclude_credentials: PublicKeyDescriptor[];
  timeout_ms: number;
};

type ModalMode = 'register' | 'delete';

function formatRegisteredAt(value: string, locale: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return value;
  }
  return date.toLocaleString(locale, { hour12: false });
}

function isHttpError(err: unknown): err is ApiError {
  return err instanceof Error && err.name === 'ApiError' && typeof (err as ApiError).status === 'number';
}

function isBrowserCeremonyError(err: unknown): boolean {
  return err instanceof DOMException || err instanceof WebAuthnFailed || err instanceof WebAuthnCancelled;
}

export function registerFailure(err: unknown, t = translator('zh-CN')): string {
  if (isBrowserCeremonyError(err) || !isHttpError(err)) {
    return '';
  }
  if (err.message.includes(translator('zh-CN')('workspace.security.duplicate'))) {
    return t('workspace.security.duplicate');
  }
  return t('workspace.security.registerFailed');
}

export function SecurityKeyCard() {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const [items, setItems] = useState<SecurityKeyItem[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [open, setOpen] = useState(false);
  const { confirmLocal } = useConfirm();
  const [mode, setMode] = useState<ModalMode>('register');
  const [target, setTarget] = useState<SecurityKeyItem | null>(null);
  const [step, setStep] = useState<'verify' | 'name'>('verify');
  const [method, setMethod] = useState('none');
  const [stepUpToken, setStepUpToken] = useState('');
  const [verifyError, setVerifyError] = useState('');
  const [registerError, setRegisterError] = useState('');
  const [prompt, setPrompt] = useState('');
  const [code, setCode] = useState('');
  const [name, setName] = useState('');
  const [busy, setBusy] = useState(false);
  const [options, setOptions] = useState<StepUpOptions | null>(null);

  const reload = useCallback(async () => {
    try {
      const data = await api.get<SecurityKeyList>('/api/v1/auth/security-keys/');
      setItems(Array.isArray(data?.items) ? data.items : []);
    } catch {
      setItems([]);
    } finally {
      setLoaded(true);
    }
  }, [api]);

  useEffect(() => {
    void reload();
  }, [reload]);

  const closeModal = () => {
    setOpen(false);
    setVerifyError('');
    setRegisterError('');
    setPrompt('');
    setCode('');
    setName('');
    setStepUpToken('');
    setBusy(false);
    setOptions(null);
  };

  const openModal = async (nextMode: ModalMode, key?: SecurityKeyItem) => {
    setMode(nextMode);
    setTarget(key ?? null);
    setVerifyError('');
    setRegisterError('');
    setPrompt('');
    setCode('');
    setName('');
    setStepUpToken('');
    setOpen(true);
    setBusy(true);
    try {
      const next = await api.post<StepUpOptions>('/api/v1/auth/security-keys/step-up/options', {
        purpose: nextMode
      });
      setOptions(next);
      setMethod(next.method);
      if (next.method === 'none' && nextMode === 'register') {
        const issued = await api.post<{ step_up_token: string }>('/api/v1/auth/security-keys/step-up', {
          purpose: 'register'
        });
        setStepUpToken(issued.step_up_token);
        setStep('name');
      } else if (next.method === 'security_key') {
        setPrompt(t('workspace.security.registeredPrompt'));
        setStep('verify');
      } else {
        setPrompt('');
        setStep('verify');
      }
    } catch {
      setVerifyError(t('workspace.security.verifyFailed'));
      setStep('verify');
    } finally {
      setBusy(false);
    }
  };

  const finishVerified = (token: string) => {
    setStepUpToken(token);
    setVerifyError('');
    setPrompt('');
    if (mode === 'register') {
      setStep('name');
    } else if (target) {
      closeModal();
      void confirmLocal({
        title: t('workspace.security.delete'), description: deleteCopy, impacts: [target.name], okText: t('common.actions.delete'),
        onConfirm: async () => {
          await api.post(`/api/v1/auth/security-keys/${target.id}/delete`, { step_up_token: token });
          await reload();
        }
      });
    }
  };

  const submitCode = async () => {
    setBusy(true);
    setVerifyError('');
    try {
      const issued = await api.post<{ step_up_token: string }>('/api/v1/auth/security-keys/step-up', {
        purpose: mode,
        code
      });
      finishVerified(issued.step_up_token);
    } catch {
      setVerifyError(t('workspace.security.verifyFailed'));
    } finally {
      setBusy(false);
    }
  };

  const sendCode = async () => {
    setBusy(true);
    setVerifyError('');
    try {
      await api.post('/api/v1/auth/security-keys/step-up/send', {});
    } catch {
      setVerifyError(t('workspace.security.verifyFailed'));
    } finally {
      setBusy(false);
    }
  };

  const verifyExistingKey = async () => {
    if (!options?.challenge || !options.challenge_id || !options.rp_id) {
      setVerifyError(t('workspace.security.verifyFailed'));
      return;
    }
    setBusy(true);
    setVerifyError('');
    setPrompt(t('workspace.security.registeredPrompt'));
    try {
      const assertion = await requestSecurityKeyAssertion({
        challenge: options.challenge,
        rpId: options.rp_id,
        allowCredentials: options.allow_credentials ?? [],
        timeoutMs: options.timeout_ms ?? 60000
      });
      const issued = await api.post<{ step_up_token: string }>('/api/v1/auth/security-keys/step-up', {
        purpose: mode,
        challenge_id: options.challenge_id,
        ...assertion
      });
      finishVerified(issued.step_up_token);
    } catch (err) {
      if (err instanceof WebAuthnCancelled) {
        setVerifyError(t('workspace.security.verifyFailed'));
        return;
      }
      setVerifyError(t('workspace.security.verifyFailed'));
    } finally {
      setBusy(false);
    }
  };

  const registerKey = async () => {
    const trimmed = name.trim();
    if (!trimmed || !stepUpToken) {
      return;
    }
    setBusy(true);
    setRegisterError('');
    setPrompt(t('workspace.security.prompt'));
    try {
      const createdOptions = await api.post<RegisterOptions>('/api/v1/auth/security-keys/register/options', {
        step_up_token: stepUpToken
      });
      const credential = await createSecurityKey({
        challenge: createdOptions.challenge,
        rpId: createdOptions.rp_id,
        rpName: createdOptions.rp_name,
        userId: createdOptions.user_id,
        userName: createdOptions.user_name,
        userDisplayName: createdOptions.user_display_name,
        excludeCredentials: createdOptions.exclude_credentials,
        timeoutMs: createdOptions.timeout_ms
      });
      await api.post('/api/v1/auth/security-keys/register', {
        step_up_token: stepUpToken,
        name: trimmed,
        challenge_id: createdOptions.challenge_id,
        credential_id: credential.credential_id,
        client_data_json: credential.client_data_json,
        authenticator_data: credential.authenticator_data,
        public_key_spki: credential.public_key_spki
      });
      closeModal();
      await reload();
    } catch (err) {
      if (err instanceof WebAuthnCancelled) {
        closeModal();
        return;
      }
      const failure = registerFailure(err, t);
      if (failure) {
        setRegisterError(failure);
      }
      setPrompt(t('workspace.security.prompt'));
    } finally {
      setBusy(false);
    }
  };

  const lastKey = items.length === 1;
  const deleteCopy = lastKey
    ? t('workspace.security.fallback')
    : t('workspace.security.removed');

  return (
    <Card title={t('console.audit.key')}>
      <Space direction="vertical" size="middle" style={{ width: '100%' }}>
        <Typography.Paragraph style={{ marginBottom: 0 }}>
          {t('workspace.security.hint')}
        </Typography.Paragraph>
        <Typography.Paragraph style={{ marginBottom: 0 }}>
          {t('workspace.security.backup')}
        </Typography.Paragraph>
        {loaded && items.length === 0 ? (
          <Space>
            <Typography.Text>{t('workspace.security.none')}</Typography.Text>
            <Button type="primary" onClick={() => void openModal('register')}>
              {t('workspace.security.register')}
            </Button>
          </Space>
        ) : null}
        {loaded && items.length > 0 ? (
          <Button type="primary" onClick={() => void openModal('register')}>
            {t('workspace.security.register')}
          </Button>
        ) : null}
        {loaded && items.length > 0
          ? items.map((item) => (
            <Space key={item.id} style={{ width: '100%', justifyContent: 'space-between' }}>
              <span>
                {item.name}
                <Typography.Text type="secondary"> {formatRegisteredAt(item.created_at, locale)}</Typography.Text>
              </span>
              <Button autoInsertSpace={false} onClick={() => void openModal('delete', item)}>{t('common.actions.delete')}</Button>
            </Space>
          ))
          : null}
      </Space>
      <Modal
        open={open}
        title={mode === 'register' ? t('workspace.security.register') : t('workspace.security.delete')}
        onCancel={closeModal}
        footer={null}
        destroyOnHidden
      >
        {step === 'verify' ? (
          <Space direction="vertical" style={{ width: '100%' }}>
            {prompt ? <Typography.Paragraph>{prompt}</Typography.Paragraph> : null}
            {verifyError ? <Alert type="error" message={verifyError} /> : null}
            {method === 'security_key' ? (
              <Button autoInsertSpace={false} type="primary" loading={busy} onClick={() => void verifyExistingKey()}>
                {t('workspace.security.verify')}
              </Button>
            ) : null}
            {method === 'totp' || method === 'sms' || method === 'email' ? (
              <Form
                layout="vertical"
                onFinish={() => {
                  void submitCode();
                }}
              >
                {method === 'sms' || method === 'email' ? (
                  <Button onClick={() => void sendCode()} loading={busy}>
                    {t('workspace.security.send')}
                  </Button>
                ) : null}
                <Form.Item required>
                  <label htmlFor="security-key-code">{method === 'totp' ? t('workspace.security.sixDigits') : t('workspace.security.code')}</label>
                  <Input
                    id="security-key-code"
                    value={code}
                    maxLength={6}
                    onChange={(event) => setCode(event.target.value)}
                  />
                </Form.Item>
                <Button autoInsertSpace={false} type="primary" htmlType="submit" loading={busy}>
                  {t('workspace.security.verify')}
                </Button>
              </Form>
            ) : null}
            <Button autoInsertSpace={false} onClick={closeModal}>{t('common.actions.cancel')}</Button>
          </Space>
        ) : null}
        {step === 'name' ? (
          <Space direction="vertical" style={{ width: '100%' }}>
            {prompt ? <Typography.Paragraph>{prompt}</Typography.Paragraph> : null}
            {registerError ? <Alert type="error" message={registerError} /> : null}
            <Form
              layout="vertical"
              onFinish={() => {
                void registerKey();
              }}
            >
              <Form.Item required>
                <label htmlFor="security-key-name">{t('common.table.name')}</label>
                <Input
                  id="security-key-name"
                  value={name}
                  maxLength={100}
                  onChange={(event) => setName(event.target.value)}
                />
              </Form.Item>
              <Space>
                <Button autoInsertSpace={false} onClick={closeModal}>{t('common.actions.cancel')}</Button>
                <Button autoInsertSpace={false} type="primary" htmlType="submit" loading={busy} disabled={!name.trim()}>
                  {t('workspace.security.submit')}
                </Button>
              </Space>
            </Form>
          </Space>
        ) : null}
      </Modal>
    </Card>
  );
}
