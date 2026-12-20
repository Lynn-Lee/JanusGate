import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { LoginPage } from './LoginPage';

const RATE_LIMIT_COPY = '登录尝试过于频繁，请稍后再试。';

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={['/login']}>
      <AuthProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="/assets" element={<div>资产列表</div>} />
        </Routes>
      </AuthProvider>
    </MemoryRouter>
  );
}

function loginOptions(url: string) {
  if (url.includes('/login-options')) {
    return Response.json({ enabled: false, display_name: '' });
  }
  return null;
}

function rateLimited() {
  return new Response(
    JSON.stringify({
      code: 'LOGIN_RATE_LIMITED',
      message: '请 60 秒后再试',
      detail: '请 60 秒后再试',
      request_id: ''
    }),
    {
      status: 429,
      headers: {
        'Content-Type': 'application/json',
        'Retry-After': '60'
      }
    }
  );
}

describe('LoginPage rate limit copy', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('shows the fixed message on password 429 and leaves the button enabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const options = loginOptions(url);
        if (options) return options;
        if (url.endsWith('/api/v1/auth/login')) return rateLimited();
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );

    renderLogin();
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    const button = screen.getByRole('button', { name: '登录' });
    await userEvent.click(button);

    expect(await screen.findByText(RATE_LIMIT_COPY)).toBeInTheDocument();
    expect(screen.queryByText('请 60 秒后再试')).not.toBeInTheDocument();
    expect(screen.queryByText(/倒计时/)).not.toBeInTheDocument();
    expect(button).toBeEnabled();
    await userEvent.click(button);
    expect(screen.getAllByText(RATE_LIMIT_COPY)).toHaveLength(1);
    expect(button).toBeEnabled();
  });

  it('shows the same message on the MFA step and ignores Retry-After', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const options = loginOptions(url);
        if (options) return options;
        if (url.endsWith('/api/v1/auth/login')) {
          return Response.json({
            requires_2fa: true,
            two_fa_token: 'mfa-token',
            mfa_method: 'totp'
          });
        }
        if (url.endsWith('/api/v1/auth/login/2fa')) return rateLimited();
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );

    renderLogin();
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));
    await userEvent.type(await screen.findByLabelText('动态验证码'), '123456');
    const button = screen.getByRole('button', { name: '验证并登录' });
    await userEvent.click(button);

    expect(await screen.findByText(RATE_LIMIT_COPY)).toBeInTheDocument();
    expect(screen.queryByText('请 60 秒后再试')).not.toBeInTheDocument();
    expect(screen.queryByText(/倒计时/)).not.toBeInTheDocument();
    expect(button).toBeEnabled();
  });

  it('shows the rate-limit message on the security-key step', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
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
        if (url.endsWith('/api/v1/auth/security-keys/login/options')) return rateLimited();
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );

    renderLogin();
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));
    await userEvent.click(await screen.findByRole('button', { name: '开始验证' }));

    expect(await screen.findByText(RATE_LIMIT_COPY)).toBeInTheDocument();
    expect(screen.queryByText('无法登录')).not.toBeInTheDocument();
    expect(screen.queryByText(/倒计时/)).not.toBeInTheDocument();
  });

  it('shows the fixed message when applying for login is rate limited', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        const options = loginOptions(url);
        if (options) return options;
        if (url.endsWith('/api/v1/auth/login')) {
          return Response.json(
            {
              code: 'LOGIN_REVIEW_REQUIRED',
              message: '登录待复核',
              detail: { code: 'LOGIN_REVIEW_REQUIRED', message: '登录待复核', can_apply: true },
              request_id: ''
            },
            { status: 403 }
          );
        }
        if (url.endsWith('/api/v1/auth/login-requests')) return rateLimited();
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );

    renderLogin();
    await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));
    const apply = await screen.findByRole('button', { name: '提交登录复核申请' });
    const password = screen.getByLabelText('请重新输入密码以提交申请');
    expect(password).toHaveValue('');
    await userEvent.type(password, 'new-password');
    await userEvent.click(apply);

    expect(await screen.findByText(RATE_LIMIT_COPY)).toBeInTheDocument();
    expect(screen.queryByText('请 60 秒后再试')).not.toBeInTheDocument();
    expect(screen.queryByText(/倒计时/)).not.toBeInTheDocument();
    expect(apply).toBeEnabled();
  });
});
