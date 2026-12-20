import { App as AntApp } from 'antd';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { ZonePanels } from './ZonePanels';

const zones = [
  { id: 7, name: '生产网域', gateway_count: 2, gateway_asset_ids: [11] },
  { id: 8, name: '测试网域', gateway_count: 0, gateway_asset_ids: [] }
];
const candidates = [{ id: 11, name: 'gw-1', address: '10.0.0.11' }];

function installFetch(options?: { failList?: boolean }) {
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
    if (url.includes('/api/v1/zones/gateway-candidates/')) return Response.json(candidates);
    if (url.includes('/api/v1/zones/') && method === 'GET') {
      if (options?.failList && !listFailed) {
        listFailed = true;
        return Response.json({ code: 'ZONE_LIST_FAILED', message: '网域列表失败' }, { status: 500 });
      }
      return Response.json({ items: zones, total: zones.length });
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
        <ZonePanels canWrite={canWrite} />
      </AntApp>
    </AuthProvider>
  );
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch().fetchMock);
});

describe('ZonePanels', () => {
  it('lists zones with gateway counts and creates a zone with gateway members', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    expect(await screen.findByText('生产网域')).toBeInTheDocument();
    expect(screen.getByText('2 台')).toBeInTheDocument();
    expect(screen.getByText('0 台')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '创建网域' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('创建网域', { selector: '.ant-modal-title' })).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText('名称'), '新网域');
    fireEvent.mouseDown(within(dialog).getByRole('combobox', { name: '网关成员' }));
    const option = await screen.findByText('gw-1（10.0.0.11）', { selector: '.ant-select-item-option-content' });
    fireEvent.click(option);
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/zones/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({ name: '新网域', gateway_asset_ids: [11] });
    });
  });

  it('edits a zone via PATCH with existing gateway members', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    const row = (await screen.findByText('生产网域')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('编辑网域')).toBeInTheDocument();
    const nameInput = within(dialog).getByLabelText('名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '改名网域');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await waitFor(() => {
      const patch = calls.find((call) => call.url.endsWith('/api/v1/zones/7') && call.method === 'PATCH');
      expect(patch).toBeTruthy();
      expect(JSON.parse(patch!.body!)).toEqual({ name: '改名网域', gateway_asset_ids: [11] });
    });
  });

  it('deletes a zone after confirm', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    const row = (await screen.findByText('测试网域')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    const confirmTexts = await screen.findAllByText('确定删除这个网域？资产上的所属网域会清空。');
    const confirm = confirmTexts[confirmTexts.length - 1].closest('.ant-modal') as HTMLElement;
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/zones/8') && call.method === 'DELETE')).toBe(true);
    });
  });

  it('shows empty state and hides write controls without canWrite', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.includes('/api/v1/zones/') && !url.includes('gateway-candidates') && (init?.method ?? 'GET') === 'GET') {
        return Response.json({ items: [], total: 0 });
      }
      return fetchMock(input, init);
    }));
    renderPanel(false);
    expect(await screen.findByText('还没有网域')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '创建网域' })).not.toBeInTheDocument();
  });

  it('surfaces list errors with a retry that reloads', async () => {
    const { fetchMock, calls } = installFetch({ failList: true });
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    expect(await screen.findByText('网域列表失败')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /重\s*试/ }));
    expect(await screen.findByText('生产网域')).toBeInTheDocument();
    expect(calls.filter((call) => call.url.includes('/api/v1/zones/') && call.method === 'GET').length).toBeGreaterThanOrEqual(2);
  });
});
