import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { LoginPage } from './LoginPage';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderLogin(enabled?: boolean, supported = false) {
  vi.stubGlobal('PublicKeyCredential', supported ? class {} : undefined);
  const api = vi.fn(async (input: RequestInfo | URL) => {
    const path = String(input);
    if (path.endsWith('/passkeys/login/options')) {
      return Response.json({ challenge: 'YWJj', challenge_id: 'challenge-id', rp_id: 'localhost' });
    }
    if (path.endsWith('/passkeys/login')) {
      return Response.json({ requires_2fa: true, two_fa_token: 'test-mfa', mfa_method: 'email' });
    }
    return Response.json({}, { status: 404 });
  });
  vi.stubGlobal('fetch', api);
  render(<MemoryRouter><AuthProvider><LoginPage authCapabilities={{ passkeyEnabled: enabled }} /></AuthProvider></MemoryRouter>);
  return api;
}

it.each([[undefined, true], [false, true], [true, false]] as const)('hides passkey when enabled=%s supported=%s', async (enabled, supported) => {
  const api = renderLogin(enabled, supported);
  await waitFor(() => expect(api).toHaveBeenCalled());
  expect(screen.queryByRole('button', { name: /通行密钥/ })).toBeNull();
  if (enabled) expect(screen.getByText(/当前浏览器不支持通行密钥/)).toBeVisible();
});

it('requests a real assertion, allows cancellation and honors a subsequent MFA challenge', async () => {
  const api = renderLogin(true, true);
  const rawId = new Uint8Array([1, 2, 3]).buffer;
  const get = vi.fn().mockRejectedValueOnce(new DOMException('cancel', 'NotAllowedError'))
    .mockResolvedValueOnce({ type: 'public-key', rawId, response: { clientDataJSON: rawId, authenticatorData: rawId, signature: rawId } });
  Object.defineProperty(navigator, 'credentials', { configurable: true, value: { get } });
  const button = screen.getByRole('button', { name: /使用通行密钥登录/ });
  await userEvent.click(button);
  expect(await screen.findByText('请输入用户名后使用通行密钥')).toBeInTheDocument();
  expect(get).not.toHaveBeenCalled();
  await userEvent.type(screen.getByLabelText('用户名 / 邮箱'), 'alice');
  await userEvent.click(button);
  expect(await screen.findByText(/已取消通行密钥验证/)).toBeVisible();
  expect(screen.queryByRole('alert')).toBeNull();
  await userEvent.click(button);
  expect(await screen.findByLabelText('邮件验证码')).toBeVisible();
  expect(api).toHaveBeenCalledWith('/api/v1/auth/passkeys/login/options', expect.objectContaining({ body: '{"username":"alice"}' }));
  expect(api).toHaveBeenCalledWith('/api/v1/auth/passkeys/login', expect.objectContaining({
    body: expect.stringContaining('"challenge_id":"challenge-id"')
  }));
});
