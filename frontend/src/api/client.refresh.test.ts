import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiClient } from './client';

const REFRESH_PATH = '/api/v1/auth/token/refresh';
const TOKEN_KEYS = ['janusgate-access-token', 'janusgate-refresh-token'];

function jsonResponse(body: unknown, status = 200): Response {
  return Response.json(body, { status });
}

function unauthorized(): Response {
  return jsonResponse({ detail: '无法验证凭据' }, 401);
}

// C-7：access token 只存内存；refresh 凭据是 HttpOnly cookie，JS 不读取。
function makeClient(onUnauthorized = vi.fn(), initialToken: string | null = 'old-access') {
  let accessToken: string | null = initialToken;
  const client = new ApiClient({
    getToken: () => accessToken,
    onTokensRefreshed: (tokens) => {
      accessToken = tokens.access_token;
    },
    onUnauthorized
  });
  return { client, onUnauthorized, currentToken: () => accessToken };
}

function bearer(init?: RequestInit): string {
  return new Headers(init?.headers).get('Authorization') ?? '';
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('ApiClient refresh on 401', () => {
  it('refreshes via cookie credentials with empty JSON body and retries once', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        expect(init?.method).toBe('POST');
        expect(init?.credentials).toBe('include');
        expect(JSON.parse(String(init?.body))).toEqual({});
        expect(new Headers(init?.headers).get('Content-Type')).toBe('application/json');
        return jsonResponse({ access_token: 'new-access', refresh_token: 'new-refresh' });
      }
      if (bearer(init) === 'Bearer new-access') {
        return jsonResponse({ items: [] });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized, currentToken } = makeClient();

    await expect(client.get('/api/v1/assets/')).resolves.toEqual({ items: [] });
    expect(currentToken()).toBe('new-access');
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith(REFRESH_PATH))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/v1/assets/'))).toHaveLength(2);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('never writes access or refresh tokens to localStorage or sessionStorage', async () => {
    const localSpy = vi.spyOn(localStorage, 'setItem');
    const sessionSpy = vi.spyOn(sessionStorage, 'setItem');
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        return jsonResponse({ access_token: 'new-access', refresh_token: 'new-refresh' });
      }
      if (url.endsWith('/api/v1/assets/')) {
        return jsonResponse({ items: [] });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client } = makeClient();

    await expect(client.get('/api/v1/assets/')).resolves.toEqual({ items: [] });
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

  it('single-flight: concurrent 401s share one refresh and all retry with the new token', async () => {
    let refreshCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        refreshCalls += 1;
        await new Promise((resolve) => setTimeout(resolve, 10));
        return jsonResponse({ access_token: 'new-access', refresh_token: 'new-refresh' });
      }
      if (bearer(init) === 'Bearer new-access') {
        return jsonResponse({ ok: true });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized } = makeClient();

    const results = await Promise.all([
      client.get('/api/v1/assets/'),
      client.get('/api/v1/sessions/'),
      client.get('/api/v1/audits/events')
    ]);
    expect(results).toEqual([{ ok: true }, { ok: true }, { ok: true }]);
    expect(refreshCalls).toBe(1);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('clears the session when refresh fails and does not retry the original request', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        return jsonResponse({ detail: 'refresh_token 无效或已过期' }, 401);
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized } = makeClient();

    await expect(client.get('/api/v1/assets/')).rejects.toMatchObject({ status: 401 });
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith(REFRESH_PATH))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/v1/assets/'))).toHaveLength(1);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('does not recurse when the refresh endpoint itself returns 401', async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ detail: 'refresh_token 无效或已过期' }, 401));
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized } = makeClient();

    await expect(client.post(REFRESH_PATH, {})).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('logs out without calling refresh when no in-memory access token exists', async () => {
    const fetchMock = vi.fn(async () => unauthorized());
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized } = makeClient(vi.fn(), null);

    await expect(client.get('/api/v1/assets/')).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('does not refresh or log out on login/2FA/exempt endpoint 401', async () => {
    const fetchMock = vi.fn(async () => jsonResponse({ detail: '用户名或密码错误' }, 401));
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized } = makeClient();

    await expect(
      client.post('/api/v1/auth/login', { username: 'a', password: 'b' })
    ).rejects.toMatchObject({ status: 401 });
    await expect(
      client.post('/api/v1/auth/login/2fa', { two_fa_token: 't', totp_code: '123456' })
    ).rejects.toMatchObject({ status: 401 });
    await expect(client.post('/api/v1/auth/logout')).rejects.toMatchObject({ status: 401 });
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(onUnauthorized).not.toHaveBeenCalled();
  });

  it('gives up after one retry when the retried request is still 401', async () => {
    let refreshCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        refreshCalls += 1;
        return jsonResponse({ access_token: 'new-access', refresh_token: 'new-refresh' });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized } = makeClient();

    await expect(client.get('/api/v1/assets/')).rejects.toMatchObject({ status: 401 });
    expect(refreshCalls).toBe(1);
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith('/api/v1/assets/'))).toHaveLength(2);
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('preserves method and JSON body on the retried request', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        return jsonResponse({ access_token: 'new-access', refresh_token: 'new-refresh' });
      }
      if (bearer(init) === 'Bearer new-access') {
        expect(init?.method).toBe('POST');
        expect(JSON.parse(String(init?.body))).toEqual({ name: '资产' });
        return jsonResponse({ id: 1 });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client } = makeClient();

    await expect(client.post('/api/v1/assets/', { name: '资产' })).resolves.toEqual({ id: 1 });
  });

  it('refreshes for blob requests too', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        return jsonResponse({ access_token: 'new-access', refresh_token: 'new-refresh' });
      }
      if (bearer(init) === 'Bearer new-access') {
        return new Response('record-data', { status: 200 });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client, currentToken } = makeClient();

    const blob = await client.getBlob('/api/v1/session-recordings/1/download');
    expect(blob.size).toBe('record-data'.length);
    expect(currentToken()).toBe('new-access');
  });

  it('treats a refresh response without access token as failure and clears the session', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        return jsonResponse({ access_token: '', refresh_token: '' });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client, onUnauthorized } = makeClient();

    await expect(client.get('/api/v1/assets/')).rejects.toMatchObject({ status: 401 });
    expect(onUnauthorized).toHaveBeenCalledTimes(1);
  });

  it('refreshSession restores a session from cookie without any stored token', async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith(REFRESH_PATH)) {
        expect(init?.credentials).toBe('include');
        return jsonResponse({ access_token: 'restored-access', refresh_token: 'restored-refresh' });
      }
      return unauthorized();
    });
    vi.stubGlobal('fetch', fetchMock);
    const { client, currentToken } = makeClient(vi.fn(), null);

    await expect(client.refreshSession()).resolves.toBe('restored-access');
    expect(currentToken()).toBe('restored-access');
    expect(localStorage.getItem('janusgate-access-token')).toBeNull();
    expect(localStorage.getItem('janusgate-refresh-token')).toBeNull();
  });
});