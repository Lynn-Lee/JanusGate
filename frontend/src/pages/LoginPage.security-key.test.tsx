import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { LoginPage } from './LoginPage';

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={['/login']}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/" element={<div>资产列表</div>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>
  );
}

function loginOptions(url: string) {
  if (
    url.endsWith('/api/v1/auth/oidc/login-options')
    || url.endsWith('/api/v1/auth/oauth2/login-options')
    || url.endsWith('/api/v1/auth/cas/login-options')
    || url.endsWith('/api/v1/auth/saml/login-options')
  ) {
    return Response.json({ enabled: false, display_name: '' });
  }
  return null;
}

describe('LoginPage security key step', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('shows the UKey prompt and returns to login after cancel', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const options = loginOptions(url);
        if (options) return options;
        if (url.endsWith('/api/v1/auth/login')) {
          return Response.json({
            requires_2fa: true,
            two_fa_token: 'ukey-token',
            mfa_method: 'security_key'
          });
        }
        if (url.endsWith('/api/v1/auth/security-keys/login/options')) {
          return Response.json({
            challenge_id: 'challenge-1',
            challenge: 'Y2hhbGxlbmdl',
            rp_id: 'localhost',
            allow_credentials: [{ id: 'Y3JlZA', type: 'public-key' }],
            timeout_ms: 60000
          });
        }
        return Response.json({ detail: `Unhandled ${init?.method ?? 'GET'} ${url}` }, { status: 404 });
      })
    );
    vi.stubGlobal('PublicKeyCredential', function PublicKeyCredential() {
      return undefined;
    });
    Object.defineProperty(window.navigator, 'credentials', {
      configurable: true,
      value: {
        get: vi.fn(async () => {
          throw new DOMException('cancel', 'NotAllowedError');
        })
      }
    });

    renderLogin();
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));

    expect(await screen.findByText('请插入硬件安全密钥，并按设备指示完成轻触验证。')).toBeInTheDocument();
    expect(screen.getByText('密钥丢失？请联系系统管理员重置。')).toBeInTheDocument();
    expect(screen.queryByLabelText('动态验证码')).not.toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '开始验证' }));
    expect(await screen.findByText('登录失败，请重试。')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '返回密码登录' }));
    expect(await screen.findByLabelText('密码')).toBeInTheDocument();
    expect(screen.queryByText('登录失败，请重试。')).not.toBeInTheDocument();
  });

  it('issues a session after the assertion succeeds', async () => {
    const rawId = new Uint8Array([1, 2, 3, 4]).buffer;
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const options = loginOptions(url);
        if (options) return options;
        if (url.endsWith('/api/v1/auth/login')) {
          return Response.json({
            requires_2fa: true,
            two_fa_token: 'ukey-token',
            mfa_method: 'security_key'
          });
        }
        if (url.endsWith('/api/v1/auth/security-keys/login/options')) {
          return Response.json({
            challenge_id: 'challenge-1',
            challenge: 'Y2hhbGxlbmdl',
            rp_id: 'localhost',
            allow_credentials: [],
            timeout_ms: 60000
          });
        }
        if (url.endsWith('/api/v1/auth/security-keys/login')) {
          const body = JSON.parse(String(init?.body));
          expect(body.two_fa_token).toBe('ukey-token');
          expect(body.challenge_id).toBe('challenge-1');
          expect(body.signature).toBeTruthy();
          return Response.json({ access_token: 'access-ukey', refresh_token: 'refresh-ukey', token_type: 'Bearer' });
        }
        if (url.endsWith('/api/v1/auth/me')) {
          return Response.json({
            id: 1,
            username: 'alice',
            display_name: 'Alice',
            email: 'alice@example.com',
            is_superuser: false,
            totp_enabled: false
          });
        }
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );
    vi.stubGlobal('PublicKeyCredential', function PublicKeyCredential() {
      return undefined;
    });
    Object.defineProperty(window.navigator, 'credentials', {
      configurable: true,
      value: {
        get: vi.fn(async () => ({
          type: 'public-key',
          rawId,
          response: {
            clientDataJSON: new Uint8Array([9]).buffer,
            authenticatorData: new Uint8Array([8]).buffer,
            signature: new Uint8Array([7]).buffer
          }
        }))
      }
    });

    renderLogin();
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));
    await userEvent.click(await screen.findByRole('button', { name: '开始验证' }));
    expect(await screen.findByText('资产列表')).toBeInTheDocument();
    // C-7：令牌只存内存，不落 web storage。
    expect(localStorage.getItem('janusgate-access-token')).toBeNull();
    expect(localStorage.getItem('janusgate-refresh-token')).toBeNull();
    expect(sessionStorage.getItem('janusgate-access-token')).toBeNull();
  });
});
