import { render, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider, useAuth } from './AuthContext';

const TOKEN_KEYS = ['janusgate-access-token', 'janusgate-refresh-token'];

let auth: ReturnType<typeof useAuth>;

function Probe() {
  auth = useAuth();
  return null;
}

function renderProvider() {
  return render(
    <AuthProvider>
      <Probe />
    </AuthProvider>
  );
}

function meResponse(): Response {
  return Response.json({
    id: 1,
    username: 'admin',
    display_name: '管理员',
    email: 'admin@example.com',
    is_superuser: true,
    totp_enabled: false,
    menu_permissions: ['dashboard', 'assets', 'accounts', 'sessions', 'audits', 'workflows', 'tenancy', 'rbac', 'settings']
  });
}

function refreshResponse(access = 'access-1'): Response {
  return Response.json({ access_token: access, refresh_token: 'refresh-1' });
}

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
  vi.restoreAllMocks();
});

describe('AuthProvider cookie session restore', () => {
  it('restores the session from the HttpOnly cookie on mount and loads /me', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        expect(init?.credentials).toBe('include');
        return refreshResponse('restored-access');
      }
      if (url.endsWith('/api/v1/auth/me')) {
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer restored-access');
        return meResponse();
      }
      throw new TypeError(`unexpected ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);
    renderProvider();

    await waitFor(() => expect(auth.restoring).toBe(false));
    await waitFor(() => expect(auth.isAuthenticated).toBe(true));
    await waitFor(() => expect(auth.user?.username).toBe('admin'));
    expect(auth.token).toBe('restored-access');
    for (const key of TOKEN_KEYS) {
      expect(localStorage.getItem(key)).toBeNull();
      expect(sessionStorage.getItem(key)).toBeNull();
    }
  });

  it('stays unauthenticated without redirect loops when cookie refresh fails', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
      }
      throw new TypeError(`unexpected ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);
    renderProvider();

    await waitFor(() => expect(auth.restoring).toBe(false));
    expect(auth.isAuthenticated).toBe(false);
    expect(auth.user).toBeNull();
  });
});

describe('AuthProvider logout', () => {
  async function restoreSession(fetchMock: ReturnType<typeof vi.fn>) {
    vi.stubGlobal('fetch', fetchMock);
    renderProvider();
    await waitFor(() => expect(auth.isAuthenticated).toBe(true));
    await waitFor(() => expect(auth.user).not.toBeNull());
  }

  it('clears the in-memory session even when the logout request fails with a network error', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return refreshResponse('expired-access');
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return meResponse();
      }
      if (url.endsWith('/api/v1/auth/logout')) {
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer expired-access');
        expect(init?.credentials).toBe('include');
      }
      throw new TypeError('network down');
    });
    await restoreSession(fetchMock);

    await auth.logout();
    await waitFor(() => expect(auth.isAuthenticated).toBe(false));
    expect(auth.token).toBeNull();
    expect(auth.user).toBeNull();
    const logoutCalls = fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/v1/auth/logout'));
    expect(logoutCalls).toHaveLength(1);
  });

  it('clears the in-memory session even when the logout endpoint returns 503', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return refreshResponse('expired-access');
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return meResponse();
      }
      return Response.json({ detail: '暂时无法登出' }, { status: 503 });
    });
    await restoreSession(fetchMock);

    await auth.logout();
    await waitFor(() => expect(auth.isAuthenticated).toBe(false));
    expect(auth.token).toBeNull();
  });

  it('dedupes concurrent logout calls into one backend request', async () => {
    let resolveLogout: (value: Response) => void = () => undefined;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return refreshResponse();
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return meResponse();
      }
      return new Promise<Response>((resolve) => {
        resolveLogout = resolve;
      });
    });
    await restoreSession(fetchMock);

    const first = auth.logout();
    const second = auth.logout();
    resolveLogout(new Response(null, { status: 204 }));
    await Promise.all([first, second]);
    const logoutCalls = fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/v1/auth/logout'));
    expect(logoutCalls).toHaveLength(1);
    await waitFor(() => expect(auth.token).toBeNull());
  });

  it('clears the session when a business request 401s and refresh fails', async () => {
    let refreshCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        refreshCalls += 1;
        if (refreshCalls === 1) {
          return refreshResponse('expired-access');
        }
        return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return meResponse();
      }
      if (url.endsWith('/api/v1/auth/logout')) {
        expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer expired-access');
        return new Response(null, { status: 204 });
      }
      return Response.json({ detail: '无法验证凭据' }, { status: 401 });
    });
    await restoreSession(fetchMock);

    await expect(auth.api.get('/api/v1/assets/')).rejects.toMatchObject({ status: 401 });
    await waitFor(() => expect(auth.isAuthenticated).toBe(false));
    expect(auth.token).toBeNull();
    const logoutCalls = fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/v1/auth/logout'));
    expect(logoutCalls).toHaveLength(1);
    // 恢复 + 透明刷新各一次，失败后不再递归。
    expect(refreshCalls).toBe(2);
  });

  it('keeps the session authenticated after a successful transparent refresh', async () => {
    let refreshCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        refreshCalls += 1;
        expect(init?.credentials).toBe('include');
        expect(JSON.parse(String(init?.body))).toEqual({});
        return refreshResponse(refreshCalls === 1 ? 'expired-access' : 'new-access');
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return meResponse();
      }
      if (new Headers(init?.headers).get('Authorization') === 'Bearer new-access') {
        return Response.json({ items: [] });
      }
      return Response.json({ detail: '无法验证凭据' }, { status: 401 });
    });
    await restoreSession(fetchMock);

    await expect(auth.api.get('/api/v1/assets/')).resolves.toEqual({ items: [] });
    await waitFor(() => expect(auth.token).toBe('new-access'));
    expect(auth.isAuthenticated).toBe(true);
    const logoutCalls = fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/v1/auth/logout'));
    expect(logoutCalls).toHaveLength(0);
  });

  it('login keeps tokens in memory only and never touches web storage', async () => {
    const localSpy = vi.spyOn(localStorage, 'setItem');
    const sessionSpy = vi.spyOn(sessionStorage, 'setItem');
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/auth/token/refresh')) {
        return Response.json({ detail: 'refresh_token 无效或已过期' }, { status: 401 });
      }
      if (url.endsWith('/api/v1/auth/login')) {
        return Response.json({ access_token: 'login-access', refresh_token: 'login-refresh', token_type: 'Bearer' });
      }
      if (url.endsWith('/api/v1/auth/me')) {
        return meResponse();
      }
      throw new TypeError(`unexpected ${url}`);
    });
    vi.stubGlobal('fetch', fetchMock);
    renderProvider();
    await waitFor(() => expect(auth.restoring).toBe(false));

    await expect(auth.login('admin', 'password')).resolves.toEqual({ status: 'authenticated' });
    await waitFor(() => expect(auth.token).toBe('login-access'));
    for (const spy of [localSpy, sessionSpy]) {
      for (const call of spy.mock.calls) {
        expect(TOKEN_KEYS).not.toContain(call[0]);
      }
    }
    for (const key of TOKEN_KEYS) {
      expect(localStorage.getItem(key)).toBeNull();
      expect(sessionStorage.getItem(key)).toBeNull();
    }
  });
});