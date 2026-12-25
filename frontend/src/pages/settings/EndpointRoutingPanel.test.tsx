import { App as AntApp } from 'antd';
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { EndpointRoutingPanel } from './EndpointRoutingPanel';

const endpoints = [
  { id: 1, name: '默认端点', protocol: '', connector_id: 9, status: 'active' },
  { id: 2, name: 'SSH 端点', protocol: 'ssh', connector_id: 9, status: 'active' }
];
const rules = [
  { id: 5, name: '规则A', endpoint_id: 1, priority: 10, protocol: '', asset_ids: [], zone_ids: [] },
  { id: 6, name: '规则B', endpoint_id: 1, priority: 20, protocol: 'ssh', asset_ids: [10], zone_ids: [7] }
];
const connectors = [
  { id: 9, name: '主连接器', environment: 'prod', status: 'active' },
  { id: 10, name: '停用连接器', environment: 'dev', status: 'inactive' }
];

function installFetch() {
  const calls: { url: string; method: string; body?: string }[] = [];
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
    if (url.includes('/api/v1/endpoints/') && method === 'GET') return Response.json({ items: endpoints, total: 2 });
    if (url.includes('/api/v1/endpoint-rules/') && method === 'GET') return Response.json({ items: rules, total: 2 });
    if (url.includes('/api/v1/connectors/') && method === 'GET') return Response.json({ items: connectors, total: 2 });
    if (url.includes('/assets/?')) return Response.json([{ id: 10, name: 'web-a' }, { id: 11, name: 'web-b' }]);
    if (url.endsWith('/zones/')) return Response.json({ items: [{ id: 7, name: 'zone-a' }] });
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderPanel() {
  render(
    <AuthProvider>
      <AntApp>
        <EndpointRoutingPanel />
      </AntApp>
    </AuthProvider>
  );
}

async function selectOption(combobox: HTMLElement, optionText: string) {
  fireEvent.mouseDown(combobox);
  const option = await screen.findByText(optionText, { selector: '.ant-select-item-option-content' });
  fireEvent.click(option);
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch().fetchMock);
});

describe('EndpointRoutingPanel', () => {
  it('lists endpoints with matched rules and protocol fallback copy', async () => {
    renderPanel();
    expect(await screen.findByText('默认端点')).toBeInTheDocument();
    expect(screen.getByText('SSH 端点')).toBeInTheDocument();
    expect(screen.getByText('规则A (P10)、规则B (P20)')).toBeInTheDocument();
    expect(screen.getAllByText('全部').length).toBeGreaterThan(0);
    expect(screen.getByText('规则按优先级匹配协议、资产和网域；命中但 Connector 不可用时会 fail-closed，不回退到默认连接器。')).toBeInTheDocument();
  });

  it('creates an endpoint offering only active connectors', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await userEvent.click(await screen.findByRole('button', { name: '新增端点' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('新增连接端点')).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText('名称'), '新端点');
    const connectorSelect = within(dialog).getByRole('combobox', { name: 'Connector' });
    fireEvent.mouseDown(connectorSelect);
    expect(await screen.findByText('主连接器（prod）', { selector: '.ant-select-item-option-content' })).toBeInTheDocument();
    expect(screen.queryByText('停用连接器（dev）', { selector: '.ant-select-item-option-content' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('主连接器（prod）', { selector: '.ant-select-item-option-content' }));
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/endpoints/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toMatchObject({ name: '新端点', connector_id: 9 });
    });
  });

  it('creates a routing rule using real assets and zones', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await userEvent.click(await screen.findByRole('button', { name: '新增路由规则' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('新增端点路由规则')).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText('名称'), '新规则');
    await selectOption(within(dialog).getByRole('combobox', { name: '端点' }), '默认端点');
    const assets = within(dialog).getByRole('combobox', { name: '资产' });
    await selectOption(assets, 'web-a');
    fireEvent.click(await screen.findByText('web-b', { selector: '.ant-select-item-option-content' }));
    await selectOption(within(dialog).getByRole('combobox', { name: '网域' }), 'zone-a');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/endpoint-rules/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toMatchObject({
        name: '新规则',
        endpoint_id: 1,
        priority: 100,
        asset_ids: [10, 11],
        zone_ids: [7]
      });
    });
  });
});
