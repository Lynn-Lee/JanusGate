import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { OAuth2SettingsCard } from './OAuth2SettingsCard';

const settingsFixture = {
  enabled: true,
  display_name: '公司 OAuth2',
  authorization_endpoint: 'https://idp.example.test/authorize',
  token_endpoint: 'https://idp.example.test/token',
  userinfo_endpoint: 'https://idp.example.test/userinfo',
  client_id: 'client-1',
  client_secret_configured: true,
  scopes: 'openid profile email',
  callback_url: 'https://gateway.example.test/api/v1/auth/oauth2/callback'
};

function installFetch(options: { failPut?: boolean } = {}) {
  const calls: { url: string; method: string; body?: string }[] = [];
  let saved = false;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/v1/auth/oauth2/settings') && method === 'PUT') {
      if (options.failPut) {
        return Response.json({ code: 'OAUTH2_INVALID', message: 'OAuth2 配置无效' }, { status: 400 });
      }
      saved = true;
      return Response.json({ ...settingsFixture, display_name: '改名 OAuth2' });
    }
    if (url.endsWith('/api/v1/auth/oauth2/settings')) {
      return Response.json(saved ? { ...settingsFixture, display_name: '改名 OAuth2' } : settingsFixture);
    }
    return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
  });
  return { fetchMock, calls };
}

describe('OAuth2SettingsCard', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('loads endpoint settings without exposing the client secret', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/v1/auth/oauth2/settings')) {
          return Response.json({
            enabled: true,
            display_name: '公司 OAuth2',
            authorization_endpoint: 'https://idp.example.test/authorize',
            token_endpoint: 'https://idp.example.test/token',
            userinfo_endpoint: 'https://idp.example.test/userinfo',
            client_id: 'client-1',
            client_secret_configured: true,
            scopes: 'openid profile email',
            callback_url: 'https://gateway.example.test/api/v1/auth/oauth2/callback'
          });
        }
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );

    render(
      <AuthProvider>
        <OAuth2SettingsCard />
      </AuthProvider>
    );

    expect(await screen.findByDisplayValue('公司 OAuth2')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('已保存，输入则更新')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('plain-secret')).not.toBeInTheDocument();
  });

  it('saves settings via PUT without echoing the submitted secret', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    render(
      <AuthProvider>
        <AntApp>
          <OAuth2SettingsCard />
        </AntApp>
      </AuthProvider>
    );
    const nameInput = await screen.findByDisplayValue('公司 OAuth2');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '改名 OAuth2');
    await userEvent.type(screen.getByLabelText('Client Secret'), 'new-secret-value');
    await userEvent.click(screen.getByRole('button', { name: '保存 OAuth2 配置' }));
    await waitFor(() => {
      const put = calls.find((call) => call.method === 'PUT');
      expect(put).toBeTruthy();
      expect(JSON.parse(put!.body!)).toMatchObject({
        display_name: '改名 OAuth2',
        client_id: 'client-1',
        client_secret: 'new-secret-value',
        scopes: 'openid profile email'
      });
    });
    await waitFor(() => expect(screen.getByDisplayValue('改名 OAuth2')).toBeInTheDocument());
    expect(screen.queryByText('new-secret-value')).not.toBeInTheDocument();
  });

  it('shows a submit error alert when saving fails', async () => {
    const { fetchMock } = installFetch({ failPut: true });
    vi.stubGlobal('fetch', fetchMock);
    render(
      <AuthProvider>
        <AntApp>
          <OAuth2SettingsCard />
        </AntApp>
      </AuthProvider>
    );
    await screen.findByDisplayValue('公司 OAuth2');
    await userEvent.click(screen.getByRole('button', { name: '保存 OAuth2 配置' }));
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('OAuth2 配置无效')).toBeInTheDocument();
  });

  it('copies the callback url to the clipboard', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText } });
    render(
      <AuthProvider>
        <AntApp>
          <OAuth2SettingsCard />
        </AntApp>
      </AuthProvider>
    );
    await screen.findByDisplayValue('公司 OAuth2');
    await userEvent.click(screen.getByRole('button', { name: /复\s*制/ }));
    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith('https://gateway.example.test/api/v1/auth/oauth2/callback')
    );
  });
});