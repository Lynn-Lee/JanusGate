import { PreferencesCard as GovernancePreferenceCard } from '../profile/PreferencesCard';
import { GovernanceReportCard } from './ReportCard';
import { PreferencesProvider } from '../../theme/Preferences';
import { I18nProvider } from '../../i18n';
import { App as AntApp } from 'antd';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import {
  GovernanceLabelPanels,
  GovernanceLeakPasswordCard,
  GovernanceSettingCard
} from './GovernancePanels';

function installFetch(options?: { failRun?: boolean; failBinding?: boolean; failEdit?: boolean; failDelete?: boolean }) {
  const calls: { url: string; method: string; body?: string; reason?: string }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined,
      reason: new Headers(init?.headers).get('reason') ?? undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true, permissions: ['admin'] });
    }
    if (url.endsWith('/api/v1/governance/preferences')) {
      if (method === 'PUT') return Response.json({ items: [] });
      return Response.json({
        items: [
          { key: 'locale', value: 'zh-CN' },
          { key: 'page_size', value: 50 },
          { key: 'theme', value: 'dark' }
        ]
      });
    }
    if (url.endsWith('/api/v1/governance/settings')) {
      if (method === 'PUT') return Response.json({ items: [] });
      return Response.json({
        items: [
          { key: 'session_idle_timeout_minutes', value: 15 },
          { key: 'password_min_length', value: 12 },
          { key: 'weak_password_check_enabled', value: true },
          { key: 'ui_timezone', value: 'Asia/Shanghai' }
        ]
      });
    }
    if (url.includes('/api/v1/governance/labels/')) {
      if (method === 'POST') return Response.json({ id: 4 });
      if (method === 'DELETE') {
        if (options?.failDelete) return Response.json({ detail: 'LABEL_NOT_FOUND' }, { status: 404 });
        return new Response(null, { status: 204 });
      }
      if (method === 'PATCH') {
        if (options?.failEdit) return Response.json({ detail: 'LABEL_COLOR_INVALID' }, { status: 400 });
        return Response.json({ id: 1, name: '改名', color: 'red', asset_ids: [101, 102], bindings: [] });
      }
      if (method === 'PUT') {
        if (options?.failBinding) {
          return Response.json({ detail: 'ACCOUNT_NOT_FOUND' }, { status: 404 });
        }
        return Response.json({ id: 1, name: '生产', color: 'red', asset_ids: [101, 102], bindings: [] });
      }
      return Response.json({
        items: [
          {
            id: 1,
            name: '生产',
            color: 'red',
            asset_ids: [101, 102],
            bindings: [
              { resource_type: 'asset', resource_id: '101' },
              { resource_type: 'asset', resource_id: '102' },
              { resource_type: 'account', resource_id: '11' }
            ]
          }
        ],
        total: 1
      });
    }
    if (url.includes('/api/v1/governance/leak-passwords')) {
      if (method === 'POST') return Response.json({ id: 2 });
      return Response.json({
        items: [{ id: 1, sha256: 'a'.repeat(64), created_at: '2026-12-17 09:00:00' }],
        total: 1,
        builtin_count: 1200
      });
    }
    if (url.endsWith('/api/v1/governance/reports/run')) {
      if (options?.failRun) {
        return Response.json({ code: 'REPORT_SIGNER_UNAVAILABLE', message: '签章服务不可用' }, { status: 500 });
      }
      return Response.json({ template_key: 'soc2-access', result: { report_signature: 'sig-e2e' } });
    }
    if (url.endsWith('/api/v1/governance/reports')) {
      return Response.json({
        items: [
          { id: null, name: 'SOC2 访问报告', template_key: 'soc2-access', description: '', builtin: true },
          { id: 8, name: '已保存报告', template_key: 'custom', description: '', builtin: false }
        ],
        total: 2
      });
    }
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderWith(children: ReactNode) {
  render(
    <AuthProvider>
      <AntApp>{children}</AntApp>
    </AuthProvider>
  );
}

async function selectResourceType(modal: HTMLElement, label: string) {
  fireEvent.mouseDown(within(modal).getByRole('combobox', { name: '资源类型' }));
  await userEvent.click(await screen.findByText(label, { selector: '.ant-select-item-option-content' }));
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('GovernancePreferenceCard', () => {
  it('applies local preferences immediately and hides unsupported options', async () => {
    vi.stubGlobal('fetch', installFetch().fetchMock);
    renderWith(<I18nProvider><PreferencesProvider><GovernancePreferenceCard /></PreferencesProvider></I18nProvider>);
    expect(screen.queryByText('每页条数')).toBeNull();
    fireEvent.mouseDown(screen.getByRole('combobox', { name: '主题' }));
    await userEvent.click(await screen.findByText('深色', { selector: '.ant-select-item-option-content' }));
    expect(localStorage.getItem('jg.theme')).toBe('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');
  });
});

describe('GovernanceSettingCard', () => {
  it('loads system settings and saves them via PUT', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceSettingCard />);

    expect(await screen.findByDisplayValue('15')).toBeInTheDocument();
    expect(screen.queryByText('界面时区')).toBeNull();
    await userEvent.click(screen.getByRole('button', { name: '保存系统配置' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'PUT' &&
            call.url.endsWith('/api/v1/governance/settings') &&
            JSON.parse(call.body ?? '{}').items.some(
              (item: { key: string; value: unknown }) => item.key === 'password_min_length' && item.value === 12
            )
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已保存系统配置')).toBeInTheDocument();
  });
});

describe('GovernanceSettingCard watermark', () => {
  it('collects an audit reason before changing the watermark switch', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceSettingCard />);

    await userEvent.click(await screen.findByTestId('watermark-switch'));
    await userEvent.click(screen.getByRole('button', { name: '保存系统配置' }));
    const dialog = await screen.findByRole('dialog');
    const confirm = within(dialog).getByRole('button', { name: /确\s?认/ });
    expect(confirm).toBeDisabled();
    expect(calls.some((call) => call.method === 'PUT')).toBe(false);

    await userEvent.type(within(dialog).getByRole('textbox'), '合规豁免');
    await userEvent.click(confirm);

    await waitFor(() => expect(calls.find((call) => call.method === 'PUT')?.reason).toBe(encodeURIComponent('合规豁免')));
    const body = JSON.parse(calls.find((call) => call.method === 'PUT')!.body!);
    expect(body.items).toContainEqual({ key: 'terminal_watermark_enabled', value: false });
  });
});

describe('GovernanceLabelPanels', () => {
  it('lists labels with asset counts and creates a label', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    expect(within(row).getByText('2')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '创建标签' }));
    const modal = await screen.findByRole('dialog', { name: '创建标签' });
    await userEvent.type(within(modal).getByLabelText('名称'), '测试标签');
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/governance/labels/') &&
            JSON.parse(call.body ?? '{}').name === '测试标签'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已创建标签')).toBeInTheDocument();
  });

  it('hides creation for read-only viewers', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite={false} />);

    await screen.findByRole('row', { name: /生产/ });
    expect(screen.queryByRole('button', { name: '创建标签' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '绑定' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
  });

  it('shows per-type counts and saves asset bindings via the legacy endpoint', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    expect(within(row).getByText('2')).toBeInTheDocument(); // 资产数
    expect(within(row).getByText('1')).toBeInTheDocument(); // 账号数
    expect(within(row).getByText('0')).toBeInTheDocument(); // 会话数

    await userEvent.click(within(row).getByRole('button', { name: '绑定' }));
    const modal = await screen.findByRole('dialog', { name: /维护绑定/ });
    // 默认资产类型，回填既有资产 ID。
    expect(within(modal).getByText('101')).toBeInTheDocument();
    await userEvent.click(within(modal).getByRole('button', { name: '保存绑定' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'PUT' &&
            call.url.endsWith('/api/v1/governance/labels/1/assets') &&
            JSON.parse(call.body ?? '{}').asset_ids.length === 2
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已保存绑定')).toBeInTheDocument();
  });

  it('switches resource type and saves account bindings via the generic endpoint', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    await userEvent.click(within(row).getByRole('button', { name: '绑定' }));
    const modal = await screen.findByRole('dialog', { name: /维护绑定/ });

    await selectResourceType(modal, '账号');
    // 切换到账号后回填账号绑定 ID。
    expect(await within(modal).findByText('11')).toBeInTheDocument();

    const idInput = within(modal).getByRole('combobox', { name: '资源 ID' });
    await userEvent.type(idInput, '22{Enter}');
    await userEvent.click(within(modal).getByRole('button', { name: '保存绑定' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'PUT' &&
            call.url.endsWith('/api/v1/governance/labels/1/bindings/account') &&
            JSON.parse(call.body ?? '{}').resource_ids.includes('22')
        )
      ).toBe(true)
    );
  });

  it('surfaces a stable error code when binding save fails', async () => {
    const { fetchMock } = installFetch({ failBinding: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    await userEvent.click(within(row).getByRole('button', { name: '绑定' }));
    const modal = await screen.findByRole('dialog', { name: /维护绑定/ });
    await selectResourceType(modal, '会话');
    await userEvent.click(within(modal).getByRole('button', { name: '保存绑定' }));

    expect(await screen.findByText('ACCOUNT_NOT_FOUND')).toBeInTheDocument();
  });

  it('edits a label name via PATCH', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const modal = await screen.findByRole('dialog', { name: '编辑标签' });
    const nameInput = within(modal).getByLabelText('名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '改名');
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'PATCH' &&
            call.url.endsWith('/api/v1/governance/labels/1') &&
            JSON.parse(call.body ?? '{}').name === '改名'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已更新标签')).toBeInTheDocument();
  });

  it('deletes a label after confirmation', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    await userEvent.type(await screen.findByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /删\s*除/ }));

    await waitFor(() =>
      expect(
        calls.some((call) => call.method === 'DELETE' && call.url.endsWith('/api/v1/governance/labels/1'))
      ).toBe(true)
    );
    expect(await screen.findByText('已删除标签')).toBeInTheDocument();
  });

  it('surfaces a stable error code when label edit fails', async () => {
    const { fetchMock } = installFetch({ failEdit: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const modal = await screen.findByRole('dialog', { name: '编辑标签' });
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));

    expect(await screen.findByText('LABEL_COLOR_INVALID')).toBeInTheDocument();
  });

  it('surfaces a stable error code when label delete fails', async () => {
    const { fetchMock } = installFetch({ failDelete: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLabelPanels canWrite />);

    const row = await screen.findByRole('row', { name: /生产/ });
    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    await userEvent.type(await screen.findByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: /删\s*除/ }));

    expect(await screen.findByText('LABEL_NOT_FOUND')).toBeInTheDocument();
  });
});

describe('GovernanceLeakPasswordCard', () => {
  it('shows builtin count and writes a hash without echoing plaintext', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceLeakPasswordCard />);

    expect(await screen.findByText('内置 1200 条')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: '添加哈希' }));
    const modal = await screen.findByRole('dialog', { name: '添加泄露密码哈希' });
    await userEvent.type(within(modal).getByLabelText('明文（仅用于计算哈希，不会回显）'), 'PlainText123!');
    await userEvent.click(within(modal).getByRole('button', { name: 'OK' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/governance/leak-passwords') &&
            JSON.parse(call.body ?? '{}').password === 'PlainText123!'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('已写入哈希，未保存明文')).toBeInTheDocument();
  });
});

describe('GovernanceReportCard', () => {
  it('runs a builtin report by template key and shows the signature', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceReportCard />);

    const row = await screen.findByRole('row', { name: /SOC2 访问报告/ });
    expect(within(row).getByText('内置')).toBeInTheDocument();
    await userEvent.click(within(row).getByRole('button', { name: '运行' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/governance/reports/run') &&
            JSON.parse(call.body ?? '{}').template_key === 'soc2-access'
        )
      ).toBe(true)
    );
    expect(await screen.findByText('报表已生成')).toBeInTheDocument();
    expect(await screen.findByText('sig-e2e')).toBeInTheDocument();
  });

  it('runs a saved report by id and surfaces run failures', async () => {
    const { fetchMock, calls } = installFetch({ failRun: true });
    vi.stubGlobal('fetch', fetchMock);
    renderWith(<GovernanceReportCard />);

    const row = await screen.findByRole('row', { name: /已保存报告/ });
    expect(within(row).getByText('已保存')).toBeInTheDocument();
    await userEvent.click(within(row).getByRole('button', { name: '运行' }));

    await waitFor(() =>
      expect(
        calls.some(
          (call) =>
            call.method === 'POST' &&
            call.url.endsWith('/api/v1/governance/reports/run') &&
            JSON.parse(call.body ?? '{}').report_id === 8
        )
      ).toBe(true)
    );
    expect(await screen.findByText('签章服务不可用')).toBeInTheDocument();
  });
});
