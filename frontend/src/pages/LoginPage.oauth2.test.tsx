import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { LoginPage } from './LoginPage';

function renderLogin() {
  return render(
    <MemoryRouter initialEntries={['/login']}>
      <AuthProvider>
        <LoginPage />
      </AuthProvider>
    </MemoryRouter>
  );
}

describe('LoginPage OAuth2 button', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('shows the OAuth2 login button when the provider is enabled', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.endsWith('/api/v1/auth/oidc/login-options')) {
          return Response.json({ enabled: false, display_name: '' });
        }
        if (url.endsWith('/api/v1/auth/oauth2/login-options')) {
          return Response.json({ enabled: true, display_name: '公司 OAuth2' });
        }
        return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
      })
    );

    renderLogin();

    expect(await screen.findByRole('button', { name: '使用 公司 OAuth2 登录' })).toBeInTheDocument();
  });
});
