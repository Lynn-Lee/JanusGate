import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { ApiError } from '../../api/client';
import { AuthProvider } from '../../auth/AuthContext';
import { WebAuthnFailed } from '../../auth/webauthn';
import { SecurityKeyCard, registerFailure } from './SecurityKeyCard';

function renderCard() {
  localStorage.setItem('janusgate-access-token', 'token-1');
  return render(
    <AuthProvider>
      <SecurityKeyCard />
    </AuthProvider>
  );
}

describe('SecurityKeyCard', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('shows the explanation and empty state', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => Response.json({ items: [], total: 0 }))
    );
    renderCard();
    expect(await screen.findByText('还没有安全密钥')).toBeInTheDocument();
    expect(screen.getByText('登记安全密钥后，登录时的二次验证只用安全密钥，不再询问 TOTP、短信或邮件。')).toBeInTheDocument();
    expect(screen.getByText('丢失 UKey 只能由管理员清除，建议登记两把。')).toBeInTheDocument();
  });

  it('registers a key after skipping verification when MFA is off', async () => {
    const keys: { id: number; name: string; created_at: string }[] = [];
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (url.endsWith('/api/v1/auth/security-keys/') && method === 'GET') {
          return Response.json({ items: keys, total: keys.length });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up/options')) {
          return Response.json({ method: 'none' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up') && method === 'POST') {
          return Response.json({ step_up_token: 'step-up-1' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/register/options')) {
          return Response.json({
            challenge_id: 'reg-1',
            challenge: 'Y2hhbGxlbmdl',
            rp_id: 'localhost',
            rp_name: 'JanusGate',
            user_id: 'MQ',
            user_name: 'alice',
            user_display_name: 'Alice',
            exclude_credentials: [],
            timeout_ms: 60000
          });
        }
        if (url.endsWith('/api/v1/auth/security-keys/register') && method === 'POST') {
          const body = JSON.parse(String(init?.body)) as { name: string; public_key_spki: string };
          expect(body.name).toBe('办公室');
          expect(body.public_key_spki).toBeTruthy();
          keys.push({ id: 1, name: body.name, created_at: '2026-10-09T02:00:00Z' });
          return Response.json({ id: 1, name: body.name, created_at: '2026-10-09T02:00:00Z' }, { status: 201 });
        }
        return Response.json({ detail: `Unhandled ${method} ${url}` }, { status: 404 });
      })
    );
    let releaseCreate: (value: unknown) => void = () => undefined;
    const created = new Promise((resolve) => {
      releaseCreate = resolve;
    });
    vi.stubGlobal('PublicKeyCredential', function PublicKeyCredential() {
      return undefined;
    });
    Object.defineProperty(window.navigator, 'credentials', {
      configurable: true,
      value: {
        create: vi.fn(() => created)
      }
    });

    renderCard();
    await userEvent.click(await screen.findByRole('button', { name: '登记安全密钥' }));
    expect(await screen.findByLabelText('名称')).toBeInTheDocument();
    expect(screen.queryByText('验证失败')).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('名称'), '办公室');
    await userEvent.click(screen.getByRole('button', { name: '登记' }));
    expect(await screen.findByText('请插入 UKey 并按提示操作')).toBeInTheDocument();
    releaseCreate({
      type: 'public-key',
      rawId: new Uint8Array([1, 2, 3, 4]).buffer,
      response: {
        clientDataJSON: new Uint8Array([5]).buffer,
        getAuthenticatorData: () => new Uint8Array([6]).buffer,
        getPublicKey: () => new Uint8Array([7]).buffer
      }
    });
    await waitFor(() => expect(screen.getByText('办公室')).toBeInTheDocument());
    expect(screen.queryByText('登记失败')).not.toBeInTheDocument();
  });

  it('asks for confirmation before deleting the last key', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        if (url.endsWith('/api/v1/auth/security-keys/') && (init?.method ?? 'GET') === 'GET') {
          return Response.json({
            items: [{ id: 7, name: '备用', created_at: '2026-10-09T02:00:00Z' }],
            total: 1
          });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up/options')) {
          return Response.json({ method: 'totp' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up')) {
          return Response.json({ step_up_token: 'step-up-delete' });
        }
        return Response.json({ detail: 'Unhandled' }, { status: 404 });
      })
    );
    renderCard();
    await userEvent.click(await screen.findByRole('button', { name: '删除' }));
    await userEvent.type(await screen.findByLabelText('6 位验证码'), '123456');
    await userEvent.click(screen.getByRole('button', { name: '验证' }));
    expect(
      await screen.findByText('删除后，登录二次验证将改用你已配置的其他方式；没有其他方式时将不再要求二次验证。')
    ).toBeInTheDocument();
  });

  it('keeps duplicate registration inside the modal', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (url.endsWith('/api/v1/auth/security-keys/') && method === 'GET') {
          return Response.json({ items: [], total: 0 });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up/options')) {
          return Response.json({ method: 'none' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up')) {
          return Response.json({ step_up_token: 'step-up-1' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/register/options')) {
          return Response.json({
            challenge_id: 'reg-1',
            challenge: 'Y2hhbGxlbmdl',
            rp_id: 'localhost',
            rp_name: 'JanusGate',
            user_id: 'MQ',
            user_name: 'alice',
            user_display_name: 'Alice',
            exclude_credentials: [],
            timeout_ms: 60000
          });
        }
        if (url.endsWith('/api/v1/auth/security-keys/register')) {
          return Response.json({ detail: '这把安全密钥已登记' }, { status: 409 });
        }
        return Response.json({ detail: 'Unhandled' }, { status: 404 });
      })
    );
    vi.stubGlobal('PublicKeyCredential', function PublicKeyCredential() {
      return undefined;
    });
    Object.defineProperty(window.navigator, 'credentials', {
      configurable: true,
      value: {
        create: vi.fn(async () => ({
          type: 'public-key',
          rawId: new Uint8Array([1]).buffer,
          response: {
            clientDataJSON: new Uint8Array([2]).buffer,
            getAuthenticatorData: () => new Uint8Array([3]).buffer,
            getPublicKey: () => new Uint8Array([4]).buffer
          }
        }))
      }
    });
    renderCard();
    await userEvent.click(await screen.findByRole('button', { name: '登记安全密钥' }));
    await userEvent.type(await screen.findByLabelText('名称'), '重复');
    await userEvent.click(screen.getByRole('button', { name: '登记' }));
    expect(await screen.findByText('这把安全密钥已登记')).toBeInTheDocument();
    expect(screen.queryByText('登记失败')).not.toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('shows 登记失败 only when the server rejects verification', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (url.endsWith('/api/v1/auth/security-keys/') && method === 'GET') {
          return Response.json({ items: [], total: 0 });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up/options')) {
          return Response.json({ method: 'none' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up')) {
          return Response.json({ step_up_token: 'step-up-1' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/register/options')) {
          return Response.json({
            challenge_id: 'reg-1',
            challenge: 'Y2hhbGxlbmdl',
            rp_id: 'localhost',
            rp_name: 'JanusGate',
            user_id: 'MQ',
            user_name: 'alice',
            user_display_name: 'Alice',
            exclude_credentials: [],
            timeout_ms: 60000
          });
        }
        if (url.endsWith('/api/v1/auth/security-keys/register')) {
          return Response.json({ detail: '校验未通过' }, { status: 400 });
        }
        return Response.json({ detail: 'Unhandled' }, { status: 404 });
      })
    );
    vi.stubGlobal('PublicKeyCredential', function PublicKeyCredential() {
      return undefined;
    });
    Object.defineProperty(window.navigator, 'credentials', {
      configurable: true,
      value: {
        create: vi.fn(async () => ({
          type: 'public-key',
          rawId: new Uint8Array([1]).buffer,
          response: {
            clientDataJSON: new Uint8Array([2]).buffer,
            getAuthenticatorData: () => new Uint8Array([3]).buffer,
            getPublicKey: () => new Uint8Array([4]).buffer
          }
        }))
      }
    });
    renderCard();
    await userEvent.click(await screen.findByRole('button', { name: '登记安全密钥' }));
    await userEvent.type(await screen.findByLabelText('名称'), '失败');
    await userEvent.click(screen.getByRole('button', { name: '登记' }));
    expect(await screen.findByText('登记失败')).toBeInTheDocument();
    expect(screen.queryByText('这把安全密钥已登记')).not.toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('does not show 登记失败 when the browser ceremony fails before the server', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = init?.method ?? 'GET';
        if (url.endsWith('/api/v1/auth/security-keys/') && method === 'GET') {
          return Response.json({ items: [], total: 0 });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up/options')) {
          return Response.json({ method: 'none' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/step-up')) {
          return Response.json({ step_up_token: 'step-up-1' });
        }
        if (url.endsWith('/api/v1/auth/security-keys/register/options')) {
          return Response.json({
            challenge_id: 'reg-1',
            challenge: 'Y2hhbGxlbmdl',
            rp_id: 'localhost',
            rp_name: 'JanusGate',
            user_id: 'MQ',
            user_name: 'alice',
            user_display_name: 'Alice',
            exclude_credentials: [],
            timeout_ms: 60000
          });
        }
        return Response.json({ detail: 'Unhandled' }, { status: 404 });
      })
    );
    vi.stubGlobal('PublicKeyCredential', function PublicKeyCredential() {
      return undefined;
    });
    Object.defineProperty(window.navigator, 'credentials', {
      configurable: true,
      value: {
        create: vi.fn(async () => {
          throw new DOMException('登记失败', 'AbortError');
        })
      }
    });
    renderCard();
    await userEvent.click(await screen.findByRole('button', { name: '登记安全密钥' }));
    await userEvent.type(await screen.findByLabelText('名称'), '本地失败');
    await userEvent.click(screen.getByRole('button', { name: '登记' }));
    await waitFor(() => expect(navigator.credentials.create).toHaveBeenCalled());
    expect(await screen.findByText('请插入 UKey 并按提示操作')).toBeInTheDocument();
    expect(screen.queryByText('登记失败')).not.toBeInTheDocument();
    expect(screen.queryByText('这把安全密钥已登记')).not.toBeInTheDocument();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('shows 登记失败 for a server response and stays quiet for a browser ceremony error', () => {
    const rejected = new Error('校验未通过') as ApiError;
    rejected.name = 'ApiError';
    rejected.code = 'BAD_REQUEST';
    rejected.status = 400;
    const duplicate = new Error('这把安全密钥已登记') as ApiError;
    duplicate.name = 'ApiError';
    duplicate.code = 'HTTP_409';
    duplicate.status = 409;

    expect(registerFailure(rejected)).toBe('登记失败');
    expect(registerFailure(duplicate)).toBe('这把安全密钥已登记');
    expect(registerFailure(new DOMException('登记失败', 'AbortError'))).toBe('');
    expect(registerFailure(new WebAuthnFailed())).toBe('');
    expect(registerFailure(new Error('登记失败'))).toBe('');
  });
});
