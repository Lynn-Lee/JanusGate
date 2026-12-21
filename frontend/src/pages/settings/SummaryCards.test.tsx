import { App as AntApp } from 'antd';
import type { ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { RuntimeStatusCard } from './RuntimeSummaryCards';

function installFetch(options?: { failHealth?: boolean; totp?: boolean }) {
  const calls: { url: string; method: string; body?: string }[] = [];
  let healthFailed = false;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true, totp_enabled: Boolean(options?.totp) });
    }
    if (url.endsWith('/health')) {
      if (options?.failHealth && !healthFailed) {
        healthFailed = true;
        return Response.json({ code: 'HEALTH_FAILED', message: '健康检查失败' }, { status: 500 });
      }
      return Response.json({ status: 'ok', version: '0.1.0' });
    }
    return Response.json({ detail: `Unhandled ${url}` }, { status: 404 });
  });
  return { fetchMock, calls };
}

function renderCards(node: ReactNode) {
  render(
    <AuthProvider>
      <AntApp>{node}</AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch().fetchMock);
});

describe('RuntimeStatusCard', () => {
  it('shows the version from health without development notes', async () => {
    renderCards(<RuntimeStatusCard />);
    expect(await screen.findByText('系统运行状态')).toBeInTheDocument();
    expect(await screen.findByText('0.1.0')).toBeInTheDocument();
    expect(screen.getByText('正常')).toBeInTheDocument();
    expect(screen.queryByText(/JWT Bearer|SQLAlchemy/)).not.toBeInTheDocument();
  });

  it('surfaces health errors with a retry that reloads', async () => {
    const { fetchMock } = installFetch({ failHealth: true });
    vi.stubGlobal('fetch', fetchMock);
    renderCards(<RuntimeStatusCard />);
    expect(await screen.findByText('健康检查失败')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByText('0.1.0')).toBeInTheDocument();
  });
});
