export type ApiErrorPayload = {
  code?: string;
  message?: string;
  detail?: unknown;
  request_id?: string;
};

export type ApiError = Error & {
  code: string;
  status: number;
  detail?: unknown;
  requestId?: string;
};

const statusCodeMap: Record<number, string> = {
  400: 'BAD_REQUEST',
  401: 'UNAUTHORIZED',
  403: 'FORBIDDEN',
  404: 'NOT_FOUND',
  422: 'VALIDATION_ERROR'
};

export async function parseApiError(response: Response): Promise<ApiError> {
  let payload: ApiErrorPayload | undefined;
  try {
    payload = (await response.json()) as ApiErrorPayload;
  } catch {
    payload = undefined;
  }

  const detail = payload?.detail;
  const detailMessage = typeof detail === 'string' ? detail : undefined;
  const validationMessage = Array.isArray(detail)
    ? detail
        .map((item) => {
          if (item && typeof item === 'object' && 'msg' in item) {
            return String((item as { msg: unknown }).msg);
          }
          return '';
        })
        .filter(Boolean)
        .join('；')
    : undefined;

  const code = payload?.code || statusCodeMap[response.status] || `HTTP_${response.status}`;
  const message = payload?.message || detailMessage || validationMessage || response.statusText || '请求失败';
  const error = new Error(message) as ApiError;
  error.name = 'ApiError';
  error.code = code;
  error.status = response.status;
  error.detail = detail;
  error.requestId = payload?.request_id ?? response.headers.get('X-Request-Id') ?? undefined;
  return error;
}

export type RefreshedTokens = {
  access_token: string;
  refresh_token: string;
};

export type ApiClientOptions = {
  baseUrl?: string;
  getToken?: () => string | null;
  onTokensRefreshed?: (tokens: RefreshedTokens) => void;
  onUnauthorized?: () => void;
};

const REFRESH_PATH = '/api/v1/auth/token/refresh';

// 这些端点自身的 401 不触发 refresh，也不触发 onUnauthorized：
// 登录/2FA/SSO 换票/安全密钥与通行密钥登录是前认证入口，refresh/logout 不能递归。
const REFRESH_EXEMPT_PREFIXES = [
  '/api/v1/auth/login',
  '/api/v1/auth/token/refresh',
  '/api/v1/auth/logout',
  '/api/v1/auth/security-keys/login',
  '/api/v1/auth/passkeys/login',
  '/api/v1/auth/oidc/exchange',
  '/api/v1/auth/oauth2/exchange',
  '/api/v1/auth/cas/exchange',
  '/api/v1/auth/saml/exchange'
];

function isRefreshExempt(path: string): boolean {
  return REFRESH_EXEMPT_PREFIXES.some((prefix) => path.startsWith(prefix));
}

type DocsScreenshotFixture = {
  api_responses?: Record<string, unknown>;
  evidence?: Array<{
    api_responses?: Record<string, unknown>;
  }>;
};

function getDocsScreenshotFixtureResponse(path: string): unknown | undefined {
  if (!import.meta.env.DEV) {
    return undefined;
  }
  const rawFixture = globalThis.localStorage?.getItem('janusgate-doc-screenshot-fixture');
  if (!rawFixture) {
    return undefined;
  }
  try {
    const fixture = JSON.parse(rawFixture) as DocsScreenshotFixture;
    if (fixture.api_responses && path in fixture.api_responses) {
      return fixture.api_responses[path];
    }
    for (const evidence of fixture.evidence ?? []) {
      if (evidence.api_responses && path in evidence.api_responses) {
        return evidence.api_responses[path];
      }
    }
  } catch {
    return undefined;
  }
  return undefined;
}

function reasonHeaders(reason?: string) {
  return reason === undefined ? undefined : { reason: encodeURIComponent(reason.trim()) };
}

export class ApiClient {
  private readonly baseUrl: string;
  private readonly getToken?: () => string | null;
  private readonly onTokensRefreshed?: (tokens: RefreshedTokens) => void;
  private readonly onUnauthorized?: () => void;
  private refreshInFlight: Promise<string> | null = null;

  constructor(options: ApiClientOptions = {}) {
    this.baseUrl = options.baseUrl ?? import.meta.env.VITE_API_BASE_URL ?? '';
    this.getToken = options.getToken;
    this.onTokensRefreshed = options.onTokensRefreshed;
    this.onUnauthorized = options.onUnauthorized;
  }

  // 会话恢复入口：凭据是 HttpOnly refresh cookie，JS 不读取 refresh token。
  refreshSession(): Promise<string> {
    return this.refreshOnce();
  }

  async request<T>(path: string, init: RequestInit = {}): Promise<T> {
    const docsFixtureResponse = getDocsScreenshotFixtureResponse(path);
    if (docsFixtureResponse !== undefined) {
      return docsFixtureResponse as T;
    }

    const response = await this.fetchWithRefresh(path, init);
    if (!response.ok) {
      throw await this.toApiError(response, path);
    }
    if (response.status === 204) {
      return undefined as T;
    }
    return (await response.json()) as T;
  }

  async requestBlob(path: string, init: RequestInit = {}): Promise<Blob> {
    const response = await this.fetchWithRefresh(path, init);
    if (!response.ok) {
      throw await this.toApiError(response, path);
    }
    return response.blob();
  }

  private async toApiError(response: Response, path: string): Promise<ApiError> {
    const error = await parseApiError(response);
    if (error.status === 401 && !isRefreshExempt(path)) {
      this.onUnauthorized?.();
    }
    return error;
  }

  // 401 时凭 HttpOnly cookie 换新 access token 并重试原请求一次；刷新失败保留
  // 原 401，由 toApiError 触发 onUnauthorized 清理会话，不会递归刷新。
  private async fetchWithRefresh(path: string, init: RequestInit): Promise<Response> {
    const response = await this.send(path, init);
    if (response.status !== 401 || isRefreshExempt(path) || !this.getToken?.()) {
      return response;
    }
    let accessToken: string;
    try {
      accessToken = await this.refreshOnce();
    } catch {
      return response;
    }
    return this.send(path, init, accessToken);
  }

  // single-flight：并发 401 共享同一次刷新，避免良性并发触发服务端令牌族吊销。
  private refreshOnce(): Promise<string> {
    if (!this.refreshInFlight) {
      this.refreshInFlight = this.refreshTokens().finally(() => {
        this.refreshInFlight = null;
      });
    }
    return this.refreshInFlight;
  }

  private async refreshTokens(): Promise<string> {
    // DEV 截图 fixture 可以注入 refresh 响应；真实浏览器只靠 cookie。
    const fixture = getDocsScreenshotFixtureResponse(REFRESH_PATH) as
      | Partial<RefreshedTokens>
      | undefined;
    const tokens = fixture ?? (await this.fetchRefreshTokens());
    if (!tokens.access_token) {
      throw new Error('刷新响应缺少令牌');
    }
    this.onTokensRefreshed?.({
      access_token: tokens.access_token,
      refresh_token: tokens.refresh_token ?? ''
    });
    return tokens.access_token;
  }

  private async fetchRefreshTokens(): Promise<Partial<RefreshedTokens>> {
    // 直接用 fetch 而非 request()，refresh 自身的 401 不会再触发刷新。
    // credentials: 'include' 携带 HttpOnly refresh cookie；body 为空 JSON，
    // 满足后端 cookie 路径的 JSON Content-Type 约束（CSRF 防护的一部分）。
    const response = await fetch(`${this.baseUrl}${REFRESH_PATH}`, {
      method: 'POST',
      credentials: 'include',
      headers: { 'Content-Type': 'application/json' },
      body: '{}'
    });
    if (!response.ok) {
      throw await parseApiError(response);
    }
    return (await response.json()) as Partial<RefreshedTokens>;
  }

  private send(path: string, init: RequestInit, accessToken?: string): Promise<Response> {
    const headers = new Headers(init.headers);
    if (!headers.has('Content-Type') && init.body) {
      headers.set('Content-Type', 'application/json');
    }
    const token = accessToken ?? this.getToken?.();
    if (token) {
      headers.set('Authorization', `Bearer ${token}`);
    }
    return fetch(`${this.baseUrl}${path}`, { ...init, headers });
  }

  // XMLHttpRequest exposes upload progress as well as download progress.
  async transfer(path: string, file: File | undefined, signal: AbortSignal, progress: (fraction: number) => void) {
    const send = (token?: string | null) => new Promise<Blob>((resolve, reject) => {
      if (signal.aborted) return reject(signal.reason);
      const xhr = new XMLHttpRequest();
      xhr.open(file ? 'POST' : 'GET', this.baseUrl + path);
      if (token) xhr.setRequestHeader('Authorization', 'Bearer ' + token);
      xhr.responseType = 'blob';
      const cancel = () => xhr.abort();
      signal.addEventListener('abort', cancel, { once: true });
      xhr.onloadend = () => signal.removeEventListener('abort', cancel);
      xhr.onerror = () => reject(new Error('TRANSFER_FAILED'));
      xhr.onabort = () => reject(signal.reason);
      (file ? xhr.upload : xhr).onprogress = event => {
        if (event.lengthComputable && event.total) progress(event.loaded / event.total);
      };
      xhr.onload = () => {
        if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response);
        else void parseApiError(new Response(xhr.response, { status: xhr.status })).then(reject);
      };
      const form = new FormData();
      if (file) form.append('file', file);
      xhr.send(file ? form : null);
    });
    try { return await send(this.getToken?.()); }
    catch (e) {
      if ((e as ApiError).status !== 401 || !this.getToken?.()) throw e;
      return send(await this.refreshOnce());
    }
  }

  get<T>(path: string): Promise<T> {
    return this.request<T>(path);
  }

  getBlob(path: string): Promise<Blob> {
    return this.requestBlob(path);
  }

  post<T>(path: string, body?: unknown, reason?: string): Promise<T> {
    return this.request<T>(path, {
      method: 'POST', headers: reasonHeaders(reason),
      body: body === undefined ? undefined : JSON.stringify(body)
    });
  }

  put<T>(path: string, body?: unknown, reason?: string): Promise<T> {
    return this.request<T>(path, {
      method: 'PUT', headers: reasonHeaders(reason),
      body: body === undefined ? undefined : JSON.stringify(body)
    });
  }

  patch<T>(path: string, body?: unknown, reason?: string): Promise<T> {
    return this.request<T>(path, {
      method: 'PATCH', headers: reasonHeaders(reason),
      body: body === undefined ? undefined : JSON.stringify(body)
    });
  }

  delete<T>(path: string, reason?: string): Promise<T> {
    return this.request<T>(path, { method: 'DELETE', headers: reasonHeaders(reason) });
  }
}

export const createApiClient = (options?: ApiClientOptions) => new ApiClient(options);
