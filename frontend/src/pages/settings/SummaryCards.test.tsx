import { App as AntApp } from 'antd';
import type { ReactNode } from 'react';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { DeploymentSummaryCard, RuntimeStatusCard, SecuritySummaryCard } from './RuntimeSummaryCards';
import { LicenseSummaryCard } from './LicenseSummaryCard';

const licenseSummary = {
  configured_edition: 'enterprise',
  effective_edition: 'community',
  license_status: 'invalid',
  enabled_features: ['audit_reports'],
  disabled_features: ['license_management'],
  expires_at: null
};

function installFetch(options?: { failHealth?: boolean; failLicense?: boolean; failPost?: boolean; totp?: boolean }) {
  const calls: { url: string; method: string; body?: string }[] = [];
  let healthFailed = false;
  let licenseFailed = false;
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
    if (url.endsWith('/api/v1/admin/license-summary')) {
      if (options?.failLicense && !licenseFailed) {
        licenseFailed = true;
        return Response.json({ code: 'LICENSE_FAILED', message: 'License 摘要失败' }, { status: 500 });
      }
      return Response.json(licenseSummary);
    }
    if (url.endsWith('/api/v1/admin/license-config') && method === 'POST') {
      if (options?.failPost) {
        return Response.json({ code: 'LICENSE_INVALID', message: 'License 校验失败' }, { status: 400 });
      }
      return Response.json({ ...licenseSummary, license_status: 'active', effective_edition: 'enterprise' });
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

describe('RuntimeStatusCard / SecuritySummaryCard / DeploymentSummaryCard', () => {
  it('renders health, security and deployment summaries', async () => {
    renderCards(
      <>
        <RuntimeStatusCard />
        <SecuritySummaryCard />
        <DeploymentSummaryCard />
      </>
    );
    expect(await screen.findByText('运行时状态')).toBeInTheDocument();
    expect(await screen.findByText('0.1.0')).toBeInTheDocument();
    expect(screen.getByText('ok')).toBeInTheDocument();
    expect(screen.getByText('同源 / Vite 代理')).toBeInTheDocument();
    expect(screen.getByText('MFA 未启用')).toBeInTheDocument();
    expect(screen.getByText('JWT Bearer 访问令牌')).toBeInTheDocument();
    expect(screen.getByText('PostgreSQL / SQLAlchemy async')).toBeInTheDocument();
    expect(screen.getByText('不展示或编辑真实密钥、Token、连接串')).toBeInTheDocument();
  });

  it('shows MFA enabled tag when the user has TOTP', async () => {
    const { fetchMock } = installFetch({ totp: true });
    vi.stubGlobal('fetch', fetchMock);
    renderCards(<SecuritySummaryCard />);
    expect(await screen.findByText('MFA 已启用')).toBeInTheDocument();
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

describe('LicenseSummaryCard', () => {
  it('renders edition boundary with feature tags and null expiry copy', async () => {
    renderCards(<LicenseSummaryCard />);
    expect(await screen.findByText('configured: enterprise')).toBeInTheDocument();
    expect(screen.getByText('effective: community')).toBeInTheDocument();
    expect(screen.getByText('invalid')).toBeInTheDocument();
    expect(screen.getByText('未配置')).toBeInTheDocument();
    expect(screen.getByText('audit_reports')).toBeInTheDocument();
    expect(screen.getByText('license_management')).toBeInTheDocument();
  });

  it('saves license config without echoing secrets and refreshes the summary', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderCards(<LicenseSummaryCard />);
    await userEvent.click(await screen.findByRole('button', { name: '保存 License 配置' }));
    await userEvent.type(screen.getByLabelText('License key'), 'signed.license.key');
    await userEvent.type(screen.getByLabelText('Signing secret'), 'signing-secret-value');
    await userEvent.click(screen.getByRole('button', { name: '激活 License' }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/admin/license-config') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({
        configured_edition: 'enterprise',
        license_verifier: 'hmac',
        license_key: 'signed.license.key',
        license_signing_secret: 'signing-secret-value',
        license_public_key: ''
      });
    });
    expect(await screen.findByText('active')).toBeInTheDocument();
    expect(screen.getByText('effective: enterprise')).toBeInTheDocument();
    expect(screen.queryByText('signed.license.key')).not.toBeInTheDocument();
    expect(screen.queryByText('signing-secret-value')).not.toBeInTheDocument();
  });

  it('shows a submit error alert when activation fails', async () => {
    const { fetchMock } = installFetch({ failPost: true });
    vi.stubGlobal('fetch', fetchMock);
    renderCards(<LicenseSummaryCard />);
    await userEvent.click(await screen.findByRole('button', { name: '保存 License 配置' }));
    await userEvent.type(screen.getByLabelText('License key'), 'bad-license');
    await userEvent.click(screen.getByRole('button', { name: '激活 License' }));
    const alert = await screen.findByRole('alert');
    expect(within(alert).getByText('License 校验失败')).toBeInTheDocument();
    // 表单保持打开，可修正后重试。
    expect(screen.getByRole('button', { name: '激活 License' })).toBeInTheDocument();
  });

  it('surfaces summary load errors with a retry that reloads', async () => {
    const { fetchMock } = installFetch({ failLicense: true });
    vi.stubGlobal('fetch', fetchMock);
    renderCards(<LicenseSummaryCard />);
    expect(await screen.findByText('License 摘要失败')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByText('configured: enterprise')).toBeInTheDocument();
  });
});