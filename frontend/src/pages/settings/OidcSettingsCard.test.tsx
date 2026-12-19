import { App as AntApp } from 'antd';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { OidcSettingsCard } from './OidcSettingsCard';

const settings = {
  enabled: true,
  display_name: '公司 OIDC',
  issuer_url: 'https://idp.example.test',
  client_id: 'client-1',
  client_secret_configured: true,
  scopes: 'openid profile email',
  callback_url: 'https://gateway.example.test/api/v1/auth/oidc/callback'
};

function installFetch(options?: { failSave?: boolean }) {
  const calls: { url: string; method: string; body?: string }[] = [];
  let current = { ...settings };
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true, permissions: ['admin'] });
    }
    if (url.endsWith('/api/v1/auth/oidc/settings')) {
      if (method === 'PUT') {
        if (options?.failSave) {
          return Response.json({ code: 'OIDC_ISSUER_INVALID', message: 'Issuer 不可达' }, { status: 400 });
        }
        const body = JSON.parse(typeof init?.body === 'string' ? init.body : '{}') as { display_name?: string };
        current = { ...current, display_name: body.display_name ?? current.display_name };
        return Response.json(current);
      }
      return Response.json(current);
    }
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderCard() {
  render(
    <AuthProvider>
      <AntApp>
        <OidcSettingsCard />
      </AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('OidcSettingsCard', () => {
  it('loads settings without echoing the secret and saves via PUT', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderCard();

    expect(await screen.findByDisplayValue('公司 OIDC')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('已保存，输入则更新')).toBeInTheDocument();
    expect(screen.getByDisplayValue('https://gateway.example.test/api/v1/auth/oidc/callback')).toBeInTheDocument();

    const nameInput = screen.getByLabelText('显示名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '新 OIDC');
    await userEvent.click(screen.getByRole('button', { name: '保存 OIDC 配置' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'PUT' &&
            call.url.endsWith('/api/v1/auth/oidc/settings') &&
            JSON.parse(call.body ?? '{}').display_name === '新 OIDC'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('OIDC 配置已保存')).toBeInTheDocument();
    await waitFor(() => expect(screen.getByDisplayValue('新 OIDC')).toBeInTheDocument());
  });

  it('surfaces save failures as an inline alert', async () => {
    const { fetchMock } = installFetch({ failSave: true });
    vi.stubGlobal('fetch', fetchMock);
    renderCard();

    await screen.findByDisplayValue('公司 OIDC');
    await userEvent.click(screen.getByRole('button', { name: '保存 OIDC 配置' }));
    expect(await screen.findByText('Issuer 不可达')).toBeInTheDocument();
  });

  it('copies the callback URL to the clipboard', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    renderCard();

    await screen.findByDisplayValue('公司 OIDC');
    await userEvent.click(screen.getByRole('button', { name: /复\s*制/ }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith('https://gateway.example.test/api/v1/auth/oidc/callback')
    );
    expect(await screen.findByText('已复制回调地址')).toBeInTheDocument();
  });
});