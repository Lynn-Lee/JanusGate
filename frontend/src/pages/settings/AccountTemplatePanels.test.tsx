import { App as AntApp } from 'antd';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { AccountTemplatePanels } from './AccountTemplatePanels';

const templates = [
  { id: 3, name: '运维模板', protocol: 'ssh', default_username: 'ops' },
  { id: 4, name: '部署模板', protocol: 'ssh', default_username: 'deploy' }
];

function installFetch(options?: { failList?: boolean; empty?: boolean }) {
  const calls: { url: string; method: string; body?: string }[] = [];
  let listFailed = false;
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true });
    }
    if (url.includes('/api/v1/account-templates/') && method === 'GET') {
      if (options?.failList && !listFailed) {
        listFailed = true;
        return Response.json({ code: 'TEMPLATE_LIST_FAILED', message: '模板列表失败' }, { status: 500 });
      }
      const items = options?.empty ? [] : templates;
      return Response.json({ items, total: items.length });
    }
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderPanel(canWrite = true) {
  render(
    <AuthProvider>
      <AntApp>
        <AccountTemplatePanels canWrite={canWrite} />
      </AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch().fetchMock);
});

describe('AccountTemplatePanels', () => {
  it('lists templates and creates a new one with ssh protocol fixed', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    expect(await screen.findByText('运维模板')).toBeInTheDocument();
    expect(screen.getByText('deploy')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '创建模板' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('创建账号模板')).toBeInTheDocument();
    expect(within(dialog).getByDisplayValue('ssh')).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText('名称'), '审计模板');
    await userEvent.type(within(dialog).getByLabelText('默认用户名'), 'audit');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/account-templates/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({ name: '审计模板', default_username: 'audit' });
    });
  });

  it('edits a template via PATCH', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    const row = (await screen.findByText('运维模板')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('编辑账号模板')).toBeInTheDocument();
    const nameInput = within(dialog).getByLabelText('名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '改名模板');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await waitFor(() => {
      const patch = calls.find((call) => call.url.endsWith('/api/v1/account-templates/3') && call.method === 'PATCH');
      expect(patch).toBeTruthy();
      expect(JSON.parse(patch!.body!)).toEqual({ name: '改名模板', default_username: 'ops' });
    });
  });

  it('deletes a template after confirm', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    const row = (await screen.findByText('部署模板')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    const confirmTexts = await screen.findAllByText('确定删除这个模板？');
    const confirm = confirmTexts[confirmTexts.length - 1].closest('.ant-modal') as HTMLElement;
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/account-templates/4') && call.method === 'DELETE')).toBe(true);
    });
  });

  it('shows the empty state with create CTA only for writers', async () => {
    const { fetchMock } = installFetch({ empty: true });
    vi.stubGlobal('fetch', fetchMock);
    renderPanel(true);
    expect(await screen.findByText('还没有账号模板')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: '创建模板' }).length).toBe(2);
  });

  it('hides write controls without canWrite', async () => {
    renderPanel(false);
    expect(await screen.findByText('运维模板')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '创建模板' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
  });

  it('surfaces list errors with a retry that reloads', async () => {
    const { fetchMock } = installFetch({ failList: true });
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    expect(await screen.findByText('模板列表失败')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByText('运维模板')).toBeInTheDocument();
  });
});
