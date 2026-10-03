import { render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { OAuth2SettingsCard } from './OAuth2SettingsCard';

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
});
