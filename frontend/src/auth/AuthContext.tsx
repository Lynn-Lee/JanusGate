import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { ApiClient } from '../api/client';

const ACCESS_TOKEN_KEY = 'janusgate-access-token';
const REFRESH_TOKEN_KEY = 'janusgate-refresh-token';

export type UserMe = {
  id: number;
  username: string;
  display_name: string;
  email: string;
  is_superuser: boolean;
  totp_enabled: boolean;
  permissions?: string[];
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
  pendingTwoFa: boolean;
  mfaMethod: string;
  login: (username: string, password: string) => Promise<LoginOutcome>;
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
};

const AuthContext = createContext<AuthContextValue | null>(null);

export function AuthProvider({ children }: { children: ReactNode }) {
  const [token, setToken] = useState(() => localStorage.getItem(ACCESS_TOKEN_KEY));
  const [twoFaToken, setTwoFaToken] = useState('');
  const [mfaMethod, setMfaMethod] = useState('totp');
  const [user, setUser] = useState<UserMe | null>(null);

  const logout = useCallback(() => {
    const accessToken = localStorage.getItem(ACCESS_TOKEN_KEY);
    const finish = () => {
      localStorage.removeItem(ACCESS_TOKEN_KEY);
      localStorage.removeItem(REFRESH_TOKEN_KEY);
      setToken(null);
      setTwoFaToken('');
      setUser(null);
    };
    if (!accessToken) {
      finish();
      return Promise.resolve();
    }
    const baseUrl = import.meta.env.VITE_API_BASE_URL ?? '';
    return fetch(`${baseUrl}/api/v1/auth/logout`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${accessToken}` }
    })
      .catch(() => undefined)
      .finally(finish)
      .then(() => undefined);
  }, []);

  const api = useMemo(
    () =>
      new ApiClient({
        getToken: () => localStorage.getItem(ACCESS_TOKEN_KEY),
        onUnauthorized: logout
      }),
    [logout]
  );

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

  const login = useCallback(async (username: string, password: string): Promise<LoginOutcome> => {
    const result = await api.post<LoginResult>('/api/v1/auth/login', { username, password });
    if (result.requires_2fa) {
      if (!result.two_fa_token) {
        throw new Error('MFA 登录响应缺少二步验证凭证');
      }
      localStorage.removeItem(ACCESS_TOKEN_KEY);
      localStorage.removeItem(REFRESH_TOKEN_KEY);
      setToken(null);
      setUser(null);
      setMfaMethod(result.mfa_method || 'totp');
      setTwoFaToken(result.two_fa_token);
      return { status: 'requires_2fa' };
    }
    localStorage.setItem(ACCESS_TOKEN_KEY, result.access_token);
    localStorage.setItem(REFRESH_TOKEN_KEY, result.refresh_token);
    setTwoFaToken('');
    setMfaMethod('totp');
    setToken(result.access_token);
    const currentUser = await api.get<UserMe>('/api/v1/auth/me');
    setUser(currentUser);
    return { status: 'authenticated' };
  }, [api]);

  const completeExternalTicket = useCallback(async (ticket: string, provider: 'oidc' | 'oauth2' | 'cas' | 'saml'): Promise<LoginOutcome> => {
    const result = await api.post<LoginResult>(`/api/v1/auth/${provider}/exchange`, { ticket });
    if (result.requires_2fa) {
      if (!result.two_fa_token) {
        throw new Error('无法登录');
      }
      localStorage.removeItem(ACCESS_TOKEN_KEY);
      localStorage.removeItem(REFRESH_TOKEN_KEY);
      setToken(null);
      setUser(null);
      setMfaMethod(result.mfa_method || 'totp');
      setTwoFaToken(result.two_fa_token);
      return { status: 'requires_2fa' };
    }
    if (!result.access_token || !result.refresh_token) {
      throw new Error('无法登录');
    }
    localStorage.setItem(ACCESS_TOKEN_KEY, result.access_token);
    localStorage.setItem(REFRESH_TOKEN_KEY, result.refresh_token);
    setTwoFaToken('');
    setMfaMethod('totp');
    setToken(result.access_token);
    const currentUser = await api.get<UserMe>('/api/v1/auth/me');
    setUser(currentUser);
    return { status: 'authenticated' };
  }, [api]);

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
      localStorage.setItem(ACCESS_TOKEN_KEY, result.access_token);
      localStorage.setItem(REFRESH_TOKEN_KEY, result.refresh_token);
      setTwoFaToken('');
      setToken(result.access_token);
      const currentUser = await api.get<UserMe>('/api/v1/auth/me');
      setUser(currentUser);
    },
    [api, twoFaToken]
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
      if (!result.access_token || !result.refresh_token) {
        throw new Error('无法登录');
      }
      localStorage.setItem(ACCESS_TOKEN_KEY, result.access_token);
      localStorage.setItem(REFRESH_TOKEN_KEY, result.refresh_token);
      setTwoFaToken('');
      setToken(result.access_token);
      const currentUser = await api.get<UserMe>('/api/v1/auth/me');
      setUser(currentUser);
    },
    [api, twoFaToken]
  );

  const cancelTwoFa = useCallback(() => {
    setTwoFaToken('');
    setMfaMethod('totp');
  }, []);

  const value = useMemo(
    () => ({
      token,
      user,
      api,
      isAuthenticated: Boolean(token),
      pendingTwoFa: Boolean(twoFaToken),
      mfaMethod,
      login,
      completeOidcTicket,
      completeOAuth2Ticket,
      completeCasTicket,
      completeSamlTicket,
      verifyTwoFa,
      prepareSecurityKeyLogin,
      completeSecurityKeyLogin,
      cancelTwoFa,
      logout,
      setUser
    }),
    [token, user, api, twoFaToken, mfaMethod, login, completeOidcTicket, completeOAuth2Ticket, completeCasTicket, completeSamlTicket, verifyTwoFa, prepareSecurityKeyLogin, completeSecurityKeyLogin, cancelTwoFa, logout]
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
