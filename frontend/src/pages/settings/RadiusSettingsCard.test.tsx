import { App } from 'antd';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { RadiusSettingsCard } from './RadiusSettingsCard';

describe('RadiusSettingsCard', () => {
  beforeEach(() => {
    localStorage.setItem('janusgate-access-token', 'token-1');
  });

  it('saves radius settings without rendering the shared secret', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = init?.method ?? 'GET';
      if (url.endsWith('/api/v1/auth/me')) {
        return Response.json({ id: 1, username: 'admin', is_superuser: true, permissions: ['admin'] });
      }
      if (url.endsWith('/api/v1/auth/radius/settings') && method === 'PUT') {
        return Response.json({
          enabled: true,
          host: 'radius.example.test',
          port: 1812,
          timeout_seconds: 5,
          nas_identifier: 'janusgate',
          secret_configured: true
        });
      }
      if (url.endsWith('/api/v1/auth/radius/settings')) {
        return Response.json({
          enabled: false,
          host: '',
          port: 1812,
          timeout_seconds: 5,
          nas_identifier: 'janusgate',
          secret_configured: false
        });
      }
      return Response.json({});
    });
    vi.stubGlobal('fetch', fetchMock);
    render(
      <App>
        <AuthProvider>
          <RadiusSettingsCard />
        </AuthProvider>
      </App>
    );
    expect(await screen.findByText('RADIUS 认证源')).toBeInTheDocument();
    expect(screen.queryByDisplayValue('radius-secret')).not.toBeInTheDocument();
    await userEvent.type(screen.getByLabelText('服务器'), 'radius.example.test');
    await userEvent.type(screen.getByLabelText('共享密钥'), 'radius-secret');
    await userEvent.click(screen.getByRole('button', { name: '保存 RADIUS' }));
    await waitFor(() =>
      expect(fetchMock).toHaveBeenCalledWith(
        '/api/v1/auth/radius/settings',
        expect.objectContaining({
          method: 'PUT',
          body: expect.stringContaining('"shared_secret":"radius-secret"')
        })
      )
    );
    await waitFor(() => expect(screen.getByLabelText(/共享密钥/)).toHaveValue(''));
    expect(screen.queryByText('radius-secret')).not.toBeInTheDocument();
  });
});
