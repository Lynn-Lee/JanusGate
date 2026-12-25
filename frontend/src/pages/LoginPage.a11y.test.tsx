import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { LoginPage } from './LoginPage';

// E-3b：登录页表单 label 关联、错误 role="alert"、提交状态 role="status"、标题层级。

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

function installFetch(loginResponse: () => Response | Promise<Response>) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes('/login-options')) {
        return Response.json({ enabled: false, display_name: '' });
      }
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
      }
      if (url.endsWith('/api/v1/auth/login')) {
        return loginResponse();
      }
      return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
    })
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('LoginPage 无障碍基线（E-3b）', () => {
  it('表单 label 正确关联输入框，标题层级合理', async () => {
    installFetch(() => Response.json({ detail: 'unused' }, { status: 500 }));
    renderLogin();

    expect(await screen.findByRole('heading', { level: 1, name: '登录 JanusGate' })).toBeInTheDocument();
    const username = screen.getByLabelText('用户名 / 邮箱');
    const password = screen.getByLabelText('密码');
    expect(username.tagName).toBe('INPUT');
    expect(password.tagName).toBe('INPUT');
  });

  it('登录错误用 role="alert" 播报', async () => {
    installFetch(() =>
      Response.json({ code: 'INVALID_CREDENTIALS', message: '用户名或密码错误', detail: null, request_id: '' }, { status: 401 })
    );
    renderLogin();

    await userEvent.type(await screen.findByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'wrong');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('用户名或密码错误');
  });

  it('提交期间有 role="status" 可读状态，完成后移除', async () => {
    let resolveLogin!: (response: Response) => void;
    installFetch(
      () =>
        new Promise<Response>((resolve) => {
          resolveLogin = resolve;
        })
    );
    renderLogin();

    await userEvent.type(await screen.findByLabelText('用户名 / 邮箱'), 'alice');
    await userEvent.type(screen.getByLabelText('密码'), 'password');
    await userEvent.click(screen.getByRole('button', { name: '登录' }));

    expect(await screen.findByRole('status')).toHaveTextContent('正在登录…');

    resolveLogin(
      Response.json({ code: 'INVALID_CREDENTIALS', message: '用户名或密码错误', detail: null, request_id: '' }, { status: 401 })
    );
    await screen.findByRole('alert');
    expect(screen.queryByRole('status')).not.toBeInTheDocument();
  });
});
it('keeps tenant parameters and safe next when removing SSO callback details', async () => {
  function Location() {
    return <span data-testid="search">{useLocation().search}</span>;
  }
  installFetch(() => Response.json({}));
  render(<MemoryRouter initialEntries={['/login?error=failed&ticket=discard&provider=oidc&tenant_id=blue&tenant=green&next=/assets']}>
    <AuthProvider><LoginPage /></AuthProvider><Location />
  </MemoryRouter>);
  await screen.findByRole('alert');
  const params = new URLSearchParams(screen.getByTestId('search').textContent ?? '');
  expect(Object.fromEntries(params)).toEqual({ tenant_id: 'blue', tenant: 'green', next: '/assets' });
});

it('hides disabled passkey login and never displays arbitrary callback errors', async () => {
  vi.stubGlobal('PublicKeyCredential', class {});
  installFetch(() => Response.json({}));
  render(<MemoryRouter initialEntries={['/login?error=untrusted-message']}>
    <AuthProvider><LoginPage /></AuthProvider>
  </MemoryRouter>);
  expect(await screen.findByRole('alert')).toHaveTextContent('登录失败，请重试。');
  expect(screen.queryByText('untrusted-message')).toBeNull();
  expect(screen.queryByRole('button', { name: /通行密钥/ })).toBeNull();
  vi.unstubAllGlobals();
});

it('uses the short-lived review token without resending a password when offered', async () => {
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    if (input === '/api/v1/auth/login') return Response.json({
      detail: { code: 'LOGIN_REVIEW_REQUIRED', review_token: 'one-time', can_apply: true }
    }, { status: 403 });
    if (input === '/api/v1/auth/login-requests') return Response.json({ reused: false });
    return Response.json({}, { status: 404 });
  });
  vi.stubGlobal('fetch', fetchMock);
  renderLogin();
  await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
  await userEvent.type(screen.getByLabelText('密码'), 'sensitive');
  await userEvent.click(screen.getByRole('button', { name: '登录' }));
  await userEvent.click(await screen.findByRole('button', { name: '提交登录复核申请' }));
  expect(await screen.findByText(/复核申请已提交/)).toBeVisible();
  expect(fetchMock).toHaveBeenCalledWith('/api/v1/auth/login-requests',
    expect.objectContaining({ body: JSON.stringify({ review_token: 'one-time' }) }));
  await userEvent.click(screen.getByRole('button', { name: '返回登录' }));
  expect(screen.getByLabelText('密码')).toHaveValue('');
});
