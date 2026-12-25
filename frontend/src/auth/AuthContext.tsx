import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import { ApiClient } from '../api/client';

// C-7（基线 S-08）：access token 只存内存（state + ref），refresh token 由
// 后端 HttpOnly cookie 承载。本文件不读写 localStorage/sessionStorage 令牌。

export type UserMeOrganization = {
  id: string;
  name: string;
  status: string;
};

export type UserMe = {
  id: number;
  tenant_id?: string;
  username: string;
  display_name: string;
  email: string;
  is_superuser: boolean;
  totp_enabled: boolean;
  sms_mfa_enabled?: boolean;
  email_mfa_enabled?: boolean;
  auth_type?: string;
  timezone?: string;
  watermark_enabled?: boolean;
  permissions?: string[];
  menu_permissions?: string[];
  // E-5d：当前有效激活组织与可访问组织列表（后端 /auth/me 返回）。
  active_organization_id?: string | null;
  organizations?: UserMeOrganization[];
};

type LoginResult = {
  access_token: string;
  refresh_token: string;
  token_type: string;
  requires_2fa?: boolean;
  two_fa_token?: string;
  mfa_method?: string;
};

export type LoginOutcome = { status: 'authenticated' } | { status: 'requires_2fa' };

export type SecurityKeyLoginOptions = {
  challenge_id: string;
  challenge: string;
  rp_id: string;
  allow_credentials: { id: string; type: string }[];
  timeout_ms: number;
};

export type SecurityKeyAssertion = {
  challenge_id: string;
  credential_id: string;
  client_data_json: string;
  authenticator_data: string;
  signature: string;
};

type AuthContextValue = {
  token: string | null;
  user: UserMe | null;
  api: ApiClient;
  isAuthenticated: boolean;
  restoring: boolean;
  pendingTwoFa: boolean;
  mfaMethod: string;
  login: (username: string, password: string, tenant_id?: string) => Promise<LoginOutcome>;
  completePasskeyLogin: (assertion: SecurityKeyAssertion) => Promise<LoginOutcome>;
  completeOidcTicket: (ticket: string) => Promise<LoginOutcome>;
  completeOAuth2Ticket: (ticket: string) => Promise<LoginOutcome>;
  completeCasTicket: (ticket: string) => Promise<LoginOutcome>;
  completeSamlTicket: (ticket: string) => Promise<LoginOutcome>;
  verifyTwoFa: (totpCode: string) => Promise<void>;
  prepareSecurityKeyLogin: () => Promise<SecurityKeyLoginOptions>;
  completeSecurityKeyLogin: (assertion: SecurityKeyAssertion) => Promise<void>;
  cancelTwoFa: () => void;
  logout: () => Promise<void>;
  setUser: (user: UserMe | null) => void;
  // E-5d：切换当前激活组织，成功后刷新 /auth/me 更新权限/菜单/当前组织。
  switchOrganization: (organizationId: string) => Promise<void>;
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState<string | null>(null);
  const tokenRef = useRef<string | null>(null);
  const [restoring, setRestoring] = useState(true);
  const [twoFaToken, setTwoFaToken] = useState('');
  const [mfaMethod, setMfaMethod] = useState('totp');
  const [user, setUser] = useState<UserMe | null>(null);

  const saveAccessToken = useCallback((accessToken: string) => {
    tokenRef.current = accessToken;
    setToken(accessToken);
  }, []);

  const clearSession = useCallback(() => {
    tokenRef.current = null;
    setToken(null);
    setTwoFaToken('');
    setUser(null);
  }, []);

  const logoutInFlight = useRef<Promise<void> | null>(null);
  const logout = useCallback(() => {
    if (logoutInFlight.current) {
      return logoutInFlight.current;
    }
    const accessToken = tokenRef.current;
    const finish = () => {
      clearSession();
      setMfaMethod('totp');
    };
    if (!accessToken) {
      finish();
      return Promise.resolve();
    }
    const baseUrl = import.meta.env.VITE_API_BASE_URL ?? '';
    // 后端允许过期 access 登出吊销 sid，并在响应上清 refresh cookie；
    // 无论成功、失败还是网络异常都清理内存会话。
    const pending = fetch(`${baseUrl}/api/v1/auth/logout`, {
      method: 'POST',
      credentials: 'include',
      headers: { Authorization: `Bearer ${accessToken}` }
    })
      .catch(() => undefined)
      .finally(() => {
        finish();
        logoutInFlight.current = null;
      })
      .then(() => undefined);
    logoutInFlight.current = pending;
    return pending;
  }, [clearSession]);

  const api = useMemo(
    () =>
      new ApiClient({
        getToken: () => tokenRef.current,
        onTokensRefreshed: (tokens) => {
          saveAccessToken(tokens.access_token);
        },
        onUnauthorized: logout
      }),
    [logout, saveAccessToken]
  );

  // 初始化：内存没有 access token 时尝试一次 cookie 刷新恢复会话。
  // restoring 期间路由守卫不跳登录页；失败则回到未登录态。
  useEffect(() => {
    let cancelled = false;
    api
      .refreshSession()
      .catch(() => undefined)
      .finally(() => {
        if (!cancelled) {
          setRestoring(false);
        }
      });
    return () => {
      cancelled = true;
    };
  }, [api]);

  useEffect(() => {
    if (!token) {
      return;
    }
    let cancelled = false;
    api
      .get<UserMe>('/api/v1/auth/me')
      .then((current) => {
        if (!cancelled) {
          setUser(current);
        }
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [api, token]);

  const acceptLogin = useCallback(async (result: LoginResult): Promise<LoginOutcome> => {
    if (result.requires_2fa) {
      if (!result.two_fa_token) {
        throw new Error('MFA 登录响应缺少二步验证凭证');
      }
      clearSession();
      setMfaMethod(result.mfa_method || 'totp');
      setTwoFaToken(result.two_fa_token);
      return { status: 'requires_2fa' };
    }
    if (!result.access_token) throw new Error('无法登录');
    setTwoFaToken('');
    setMfaMethod('totp');
    saveAccessToken(result.access_token);
    const currentUser = await api.get<UserMe>('/api/v1/auth/me');
    setUser(currentUser);
    return { status: 'authenticated' };
  }, [api, clearSession, saveAccessToken]);

  const login = useCallback(async (username: string, password: string, tenant_id?: string) =>
    acceptLogin(await api.post<LoginResult>('/api/v1/auth/login', { username, password, tenant_id })), [api, acceptLogin]);

  const completePasskeyLogin = useCallback(async (assertion: SecurityKeyAssertion) =>
    acceptLogin(await api.post<LoginResult>('/api/v1/auth/passkeys/login', assertion)), [api, acceptLogin]);

  const completeExternalTicket = useCallback(async (ticket: string, provider: 'oidc' | 'oauth2' | 'cas' | 'saml') =>
    acceptLogin(await api.post<LoginResult>(`/api/v1/auth/${provider}/exchange`, { ticket })), [api, acceptLogin]);

  const completeOidcTicket = useCallback(
    (ticket: string) => completeExternalTicket(ticket, 'oidc'),
    [completeExternalTicket]
  );

  const completeOAuth2Ticket = useCallback(
    (ticket: string) => completeExternalTicket(ticket, 'oauth2'),
    [completeExternalTicket]
  );

  const completeCasTicket = useCallback(
    (ticket: string) => completeExternalTicket(ticket, 'cas'),
    [completeExternalTicket]
  );

  const completeSamlTicket = useCallback(
    (ticket: string) => completeExternalTicket(ticket, 'saml'),
    [completeExternalTicket]
  );

  const verifyTwoFa = useCallback(
    async (totpCode: string) => {
      if (!twoFaToken) {
        throw new Error('请先完成用户名和密码验证');
      }
      const result = await api.post<LoginResult>('/api/v1/auth/login/2fa', {
        two_fa_token: twoFaToken,
        totp_code: totpCode
      });
      setTwoFaToken('');
      saveAccessToken(result.access_token);
      const currentUser = await api.get<UserMe>('/api/v1/auth/me');
      setUser(currentUser);
    },
    [api, twoFaToken, saveAccessToken]
  );

  const prepareSecurityKeyLogin = useCallback(async () => {
    if (!twoFaToken) {
      throw new Error('无法登录');
    }
    return api.post<SecurityKeyLoginOptions>('/api/v1/auth/security-keys/login/options', {
      two_fa_token: twoFaToken
    });
  }, [api, twoFaToken]);

  const completeSecurityKeyLogin = useCallback(
    async (assertion: SecurityKeyAssertion) => {
      if (!twoFaToken) {
        throw new Error('无法登录');
      }
      const result = await api.post<LoginResult>('/api/v1/auth/security-keys/login', {
        two_fa_token: twoFaToken,
        ...assertion
      });
      if (!result.access_token) {
        throw new Error('无法登录');
      }
      setTwoFaToken('');
      saveAccessToken(result.access_token);
      const currentUser = await api.get<UserMe>('/api/v1/auth/me');
      setUser(currentUser);
    },
    [api, twoFaToken, saveAccessToken]
  );

  const cancelTwoFa = useCallback(() => {
    setTwoFaToken('');
    setMfaMethod('totp');
  }, []);

  const switchOrganization = useCallback(
    async (organizationId: string) => {
      await api.post('/api/v1/tenancy/active-organization', { organization_id: organizationId });
      const currentUser = await api.get<UserMe>('/api/v1/auth/me');
      setUser(currentUser);
    },
    [api]
  );

  const value = useMemo(
    () => ({
      token,
      user,
      api,
      isAuthenticated: Boolean(token),
      restoring,
      pendingTwoFa: Boolean(twoFaToken),
      mfaMethod,
      login,
      completePasskeyLogin,
      completeOidcTicket,
      completeOAuth2Ticket,
      completeCasTicket,
      completeSamlTicket,
      verifyTwoFa,
      prepareSecurityKeyLogin,
      completeSecurityKeyLogin,
      cancelTwoFa,
      logout,
      setUser,
      switchOrganization
    }),
    [token, user, api, restoring, twoFaToken, mfaMethod, login, completePasskeyLogin, completeOidcTicket, completeOAuth2Ticket, completeCasTicket, completeSamlTicket, verifyTwoFa, prepareSecurityKeyLogin, completeSecurityKeyLogin, cancelTwoFa, logout, switchOrganization]
  );

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const value = useContext(AuthContext);
  if (!value) {
    throw new Error('useAuth must be used within AuthProvider');
  }
  return value;
}
