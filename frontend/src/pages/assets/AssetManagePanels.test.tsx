import { confirmAudit } from '../../test/confirmAudit';
import { MemoryRouter } from 'react-router-dom';
import { App as AntApp } from 'antd';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { AssetManagePanel } from './AssetManagePanel';

const nodes = {
  items: [
    { id: 'n-root', tenant_id: 't', parent_id: null, name: '根', is_root: true, ancestor_ids: [] },
    { id: 'n-1', tenant_id: 't', parent_id: 'n-root', name: '生产节点', is_root: false, ancestor_ids: ['n-root'] },
    { id: 'n-2', tenant_id: 't', parent_id: 'n-1', name: '数据库节点', is_root: false, ancestor_ids: ['n-root', 'n-1'] }
  ],
  total: 3
};
const nodeAssets = {
  items: [
    { id: 5, name: '核心主机', address: '10.0.0.5', node_id: 'n-1', location_label: '机房A', zone_id: 7 },
    { id: 6, name: '直连主机', address: '10.0.0.6', node_id: 'n-1', location_label: '机房B', zone_id: null },
    { id: 8, name: '未知网域主机', address: '10.0.0.8', node_id: 'n-1', location_label: '机房C', zone_id: 99 }
  ],
  total: 3
};
const ungroupedAssets = {
  items: [{ id: 9, name: '待挂资产', address: '10.0.0.9', node_id: null, location_label: '机房D', zone_id: null }],
  total: 1
};
const grants = {
  items: [
    { id: 'g-1', subject_type: 'user', subject_id: '2', inherited: false, inherited_from_node_name: null, expired: false, expires_at: null },
    { id: 'g-2', subject_type: 'user_group', subject_id: 'grp-1', inherited: false, inherited_from_node_name: null, expired: false, expires_at: '2027-01-01T00:00:00Z' },
    { id: 'g-3', subject_type: 'user_group', subject_id: 'grp-2', inherited: true, inherited_from_node_name: '根', expired: true, expires_at: null }
  ],
  total: 3
};
const groups = {
  items: [
    { id: 'grp-1', name: '运维组', enabled: true, member_count: 2 },
    { id: 'grp-2', name: '停用组', enabled: false, member_count: 5 }
  ],
  total: 2
};
const directory = { items: [{ id: 2, username: 'alice', display_name: '爱丽丝' }, { id: 3, username: 'bob' }], total: 2 };
const zones = { items: [{ id: 7, name: '生产网域', gateway_count: 1, gateway_asset_ids: [] }], total: 1 };

function installFetch(options: { failAssetPatch?: boolean; failNodeDelete?: boolean; failGrantPost?: boolean } = {}) {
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
    if (url.startsWith('/api/v1/admin/assets/')) {
      const items = nodeAssets.items.map(a => ({ ...a, platform_id: 1, asset_type: 'host', labels: [], port: 22,
        username: '', description: '', is_active: true, created_at: '2026-12-20T00:00:00Z' }));
      return Response.json(url.includes('?') ? { items: url.includes('node_id=n-1') ? items : [], total: 3 } :
        items.find(a => url.endsWith('/' + a.id)));
    }
    if (url.endsWith('/assets/platforms')) return Response.json([{ id: 1, name: 'Linux', asset_type: 'host', is_active: true }]);
    if (url.includes('/api/v1/asset-nodes/ungrouped-assets')) return Response.json(ungroupedAssets);
    if (url.includes('/hang-impact')) return Response.json({ lost: [] });
    if (url.includes('/ungroup-impact')) return Response.json({ lost: [{ subject_id: '2', asset_id: '5', asset_name: '核心主机' }] });
    if (url.includes('/move-impact')) return Response.json({ lost: [{ subject_id: '3', asset_id: '6', asset_name: '直连主机' }] });
    if (url.includes('/api/v1/asset-nodes/') && url.endsWith('/assets') && method === 'GET') return Response.json(nodeAssets);
    if (url.includes('/api/v1/asset-nodes/') && url.endsWith('/permissions') && method === 'GET') return Response.json(grants);
    if (url.includes('/api/v1/asset-permissions/by-asset/') && method === 'GET') return Response.json(grants);
    if (url.includes('/api/v1/asset-nodes/') && method === 'GET') return Response.json(nodes);
    if (url.includes('/api/v1/user-groups/')) return Response.json(groups);
    if (url.includes('/api/v1/users/')) return Response.json(directory);
    if (url.includes('/api/v1/zones/')) return Response.json(zones);
    if (url.includes('/api/v1/assets/') && method === 'PATCH') {
      if (options.failAssetPatch) return Response.json({ code: 'ASSET_PATCH_FAILED', message: '资产更新失败' }, { status: 400 });
      return Response.json({});
    }
    if (url.includes('/api/v1/asset-nodes/') && method === 'DELETE') {
      if (options.failNodeDelete) return Response.json({ code: 'NODE_DELETE_FAILED', message: '节点删除失败' }, { status: 400 });
      return new Response(null, { status: 204 });
    }
    if ((url.includes('/api/v1/asset-permissions/') || url.endsWith('/permissions')) && method === 'POST') {
      if (options.failGrantPost) return Response.json({ code: 'GRANT_FAILED', message: '授权失败' }, { status: 400 });
      return Response.json({ id: 'g-new' });
    }
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderPanel() {
  render(
    <AuthProvider>
      <AntApp>
        <MemoryRouter><AssetManagePanel /></MemoryRouter>
      </AntApp>
    </AuthProvider>
  );
}

async function selectNode(name: string) {
  await userEvent.click(await screen.findByText(name, { selector: '.ant-tree-title span' }));
}

async function confirmDialog(title: string) {
  // 按钮与弹窗标题可能同名，只认 .ant-modal-title，取最后一个（最新弹出的确认框）。
  await waitFor(() => {
    const titles = Array.from(document.querySelectorAll('.ant-modal-title'));
    expect(titles.some((node) => node.textContent === title)).toBe(true);
  });
  const titles = Array.from(document.querySelectorAll('.ant-modal-title')).filter(
    (node) => node.textContent === title
  );
  return titles[titles.length - 1].closest('.ant-modal') as HTMLElement;
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch().fetchMock);
});

// jsdom 下 antd 关闭动画/Tree 动效的回调可能晚于测试清理触发 removeChild，
// 每个用例收尾先 flush 一轮宏任务，避免悬挂的 DOM 异常污染后续用例。
afterEach(async () => {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
});

describe('AssetManagePanel / NodeWorkspace', () => {
  it('shows root hint and creates a node under root', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    expect(await screen.findByText('根节点只用于组织树，不能挂资产或授权。')).toBeInTheDocument();

    await userEvent.click(screen.getByRole('button', { name: '创建节点' }));
    const dialog = await confirmDialog('创建节点');
    await userEvent.type(within(dialog).getByPlaceholderText('节点名称'), '新节点');
    await userEvent.click(within(dialog).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/asset-nodes/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({ name: '新节点', parent_id: 'n-root' });
    });
  });

  it('selects a node and lists direct assets with zone name fallbacks', async () => {
    renderPanel();
    await selectNode('生产节点');
    expect(await screen.findByText('核心主机')).toBeInTheDocument();
    expect(screen.getByText('生产网域')).toBeInTheDocument();
    expect(screen.getByText('直连')).toBeInTheDocument();
    expect(screen.getByText('网域 #99')).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '直属资产' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '谁能连' })).toBeInTheDocument();
  });

  it('renames a node via PATCH', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    await userEvent.click(await screen.findByRole('button', { name: '重命名' }));
    const dialog = await confirmDialog('重命名');
    const input = within(dialog).getByDisplayValue('生产节点');
    await userEvent.clear(input);
    await userEvent.type(input, '改名节点');
    await userEvent.click(within(dialog).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => {
      const patch = calls.find((call) => call.url.endsWith('/api/v1/asset-nodes/n-1') && call.method === 'PATCH');
      expect(patch).toBeTruthy();
      expect(JSON.parse(patch!.body!)).toEqual({ name: '改名节点' });
    });
  });

  it('moves a node with impact preview excluding self and descendants', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    await userEvent.click(await screen.findByRole('button', { name: '移动到…' }));
    const dialog = await confirmDialog('移动到…');
    fireEvent.mouseDown(within(dialog).getByRole('combobox'));
    expect(await screen.findByText('根', { selector: '.ant-select-item-option-content' })).toBeInTheDocument();
    expect(screen.queryByText('数据库节点', { selector: '.ant-select-item-option-content' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByText('根', { selector: '.ant-select-item-option-content' }));
    await userEvent.click(within(dialog).getByRole('button', { name: /确\s*认/ }));

    const confirm = await confirmDialog('确认移动');
    expect(within(confirm).getByText('3 将无法连接 直连主机')).toBeInTheDocument();
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '资源调整');
    await userEvent.click(within(confirm).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/asset-nodes/n-1/move') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({ parent_id: 'n-root' });
    });
  });

  it('deletes a node and surfaces delete failures', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    await userEvent.click(await screen.findByRole('button', { name: /删\s*除/ }));
    const dialog = await confirmDialog('删除节点');
    const submit = within(dialog).getByRole('button', { name: /删\s*除/ });
    expect(submit).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText('操作理由'), '节点退役');
    expect(submit).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText('请输入 生产节点 以确认'), '生产节点');
    await userEvent.click(submit);
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/asset-nodes/n-1') && call.method === 'DELETE')).toBe(true);
    });
  });

  it('reports node delete failure via message', async () => {
    const { fetchMock } = installFetch({ failNodeDelete: true });
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    await userEvent.click(await screen.findByRole('button', { name: /删\s*除/ }));
    const dialog = await confirmDialog('删除节点');
    const submit = within(dialog).getByRole('button', { name: /删\s*除/ });
    expect(submit).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText('操作理由'), '节点退役');
    expect(submit).toBeDisabled();
    await userEvent.type(within(dialog).getByLabelText('请输入 生产节点 以确认'), '生产节点');
    await userEvent.click(submit);
    expect(await screen.findByText('节点删除失败')).toBeInTheDocument();
  });

  it('creates a child node from the workspace', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    await userEvent.click(await screen.findByRole('button', { name: '创建子节点' }));
    const dialog = await confirmDialog('创建子节点');
    await userEvent.type(within(dialog).getByPlaceholderText('节点名称'), '子节点');
    await userEvent.click(within(dialog).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/asset-nodes/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({ name: '子节点', parent_id: 'n-1' });
    });
  });
});

describe('DirectAssetsTab', () => {
  it('hangs an ungrouped asset with impact confirm', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    await userEvent.click(await screen.findByRole('button', { name: '挂已有资产' }));
    const picker = await confirmDialog('挂已有资产');
    fireEvent.mouseDown(within(picker).getByRole('combobox'));
    fireEvent.click(await screen.findByText('待挂资产 · 10.0.0.9', { selector: '.ant-select-item-option-content' }));
    await userEvent.click(within(picker).getByRole('button', { name: /确\s*认/ }));
    const confirm = await confirmDialog('确认挂载');
    expect(within(confirm).getByText('没有人会因此失去连接。')).toBeInTheDocument();
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '调整归属');
    await userEvent.click(within(confirm).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/asset-nodes/n-1/assets') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({ asset_id: 9 });
    });
  });

  it('ungroups an asset with impact preview', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    const row = (await screen.findByText('核心主机')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '更多操作' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: '移出' }));
    const confirm = await confirmDialog('移出');
    expect(within(confirm).getByText('2 将无法连接 核心主机')).toBeInTheDocument();
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '资源调整');
    await userEvent.click(within(confirm).getByRole('button', { name: /确\s*认/ }));
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/asset-nodes/ungroup') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toEqual({ asset_id: 5 });
    });
  });

  it('edits asset zone via PATCH and surfaces failures', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    const row = (await screen.findByText('直连主机')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    await screen.findByText('编辑资产');
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('编辑资产')).toBeInTheDocument();
    fireEvent.mouseDown(within(dialog).getByRole('combobox', { name: '所属网域' }));
    const option = await screen.findByText('生产网域', { selector: '.ant-select-item-option-content' });
    fireEvent.click(option);
    await userEvent.click(within(dialog).getByRole('button', { name: /保\s*存/ }));
    await waitFor(() => {
      const patch = calls.find((call) => call.url.endsWith('/api/v1/assets/6') && call.method === 'PATCH');
      expect(patch).toBeTruthy();
      expect(JSON.parse(patch!.body!)).toEqual({ zone_id: 7 });
    });
  });

  it('shows asset edit failure without closing the dialog', async () => {
    const { fetchMock } = installFetch({ failAssetPatch: true });
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    const row = (await screen.findByText('直连主机')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    await screen.findByText('编辑资产');
    const dialog = await screen.findByRole('dialog');
    await userEvent.click(within(dialog).getByRole('button', { name: /保\s*存/ }));
    expect(await screen.findByText('资产更新失败')).toBeInTheDocument();
    expect(screen.getByText('编辑资产')).toBeInTheDocument();
  });

  it('jumping to 谁能连 focuses the asset grants path', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanel();
    await selectNode('生产节点');
    const row = (await screen.findByText('核心主机')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '更多操作' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: '谁能连' }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.includes('/api/v1/asset-permissions/by-asset/5') && call.method === 'GET')).toBe(true);
    });
    expect(await screen.findByText('用户 alice（爱丽丝）')).toBeInTheDocument();
  });
});

describe('WhoCanConnectTab / AddGrantModal', () => {
  async function openGrantsTab() {
    renderPanel();
    await selectNode('生产节点');
    await userEvent.click(await screen.findByRole('tab', { name: '谁能连' }));
  }

  it('renders grants with subject/source/expiry labels and inherited rows locked', async () => {
    await openGrantsTab();
    expect(await screen.findByText('用户 alice（爱丽丝）')).toBeInTheDocument();
    expect(screen.getByText('组 运维组')).toBeInTheDocument();
    expect(screen.getByText('已停用')).toBeInTheDocument();
    expect(screen.getByText('来自节点 根')).toBeInTheDocument();
    expect(screen.getByText('已过期')).toBeInTheDocument();
    expect(screen.getByText('长期')).toBeInTheDocument();
    expect(document.querySelector('time[datetime="2027-01-01T00:00:00Z"]')).toBeInTheDocument();
    expect(screen.getAllByText('直接授权').length).toBe(2);
    // 继承行没有移出入口。
    const inheritedRow = screen.getByText('来自节点 根').closest('tr') as HTMLElement;
    expect(within(inheritedRow).queryByRole('button', { name: '移出' })).not.toBeInTheDocument();
  });

  it('confirms both user and group grant removal', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    await openGrantsTab();
    const userRow = (await screen.findByText('用户 alice（爱丽丝）')).closest('tr') as HTMLElement;
    await userEvent.click(within(userRow).getByRole('button', { name: '移出' }));
    expect(calls.some(call => call.method === 'DELETE')).toBe(false);
    const userConfirm = await screen.findByRole('dialog');
    await userEvent.type(within(userConfirm).getByLabelText('操作理由'), '授权到期');
    await userEvent.click(within(userConfirm).getByRole('button', { name: /移\s*出/ }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/asset-permissions/g-1') && call.method === 'DELETE')).toBe(true);
    });

    const groupRow = screen.getByText('组 运维组').closest('tr') as HTMLElement;
    await userEvent.click(within(groupRow).getByRole('button', { name: '移出' }));
    const confirm = await confirmDialog('确定移出 组 运维组（2 人）？');
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '授权到期');
    await userEvent.click(within(confirm).getByRole('button', { name: /移\s*出/ }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/asset-permissions/g-2') && call.method === 'DELETE')).toBe(true);
    });
  });

  async function submitWizard(panel: HTMLElement) {
    for (let i=0;i<3;i++) fireEvent.click(within(panel).getByRole('button',{name:'下一步'}));
    expect(within(panel).getByText(/预计创建 1 条/)).toBeVisible();
    fireEvent.click(within(panel).getByRole('button',{name:'确认授予权限'}));
    await confirmAudit();
  }

  it('adds a user grant to the node and a group grant to a focused asset', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    await openGrantsTab();
    await userEvent.click(await screen.findByRole('button', { name: /添\s*加/ }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('授予连接权限')).toBeInTheDocument();
    fireEvent.mouseDown(within(dialog).getByRole('combobox', { name: '用户' }));
    const option = await screen.findByText('alice（爱丽丝）', { selector: '.ant-select-item-option-content' });
    fireEvent.click(option);
    await submitWizard(dialog);
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/asset-permissions/batch') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!).items[0]).toMatchObject({ resource_type:'node',resource_id:'n-1',subject_id: '2', subject_type: 'user', expires_at: null, from_ticket: null });
    });

    // 聚焦资产后走 by-asset 授权路径，主体切换为用户组（只列启用组）。
    await userEvent.click(screen.getByRole('tab', { name: '直属资产' }));
    const row = (await screen.findByText('核心主机')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '更多操作' }));
    await userEvent.click(await screen.findByRole('menuitem', { name: '谁能连' }));
    await userEvent.click(await screen.findByRole('button', { name: /添\s*加/ }));
    const assetDialog = await screen.findByRole('dialog');
    fireEvent.click(within(assetDialog).getByRole('radio',{name:'用户组'}));
    fireEvent.mouseDown(within(assetDialog).getByRole('combobox', { name: '用户组' }));
    expect(await screen.findByText(/运维组/, { selector: '.ant-select-item-option-content' })).toBeInTheDocument();
    expect(screen.queryByText(/停用组/, { selector: '.ant-select-item-option-content' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByText(/运维组/, { selector: '.ant-select-item-option-content' }));
    await submitWizard(assetDialog);
    await waitFor(() => {
      const post = calls.filter(call => call.url.endsWith('/api/v1/asset-permissions/batch'))[1];
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!).items[0]).toMatchObject({ resource_type:'asset',resource_id:'5',subject_id: 'grp-1', subject_type: 'user_group' });
    });
  });

  it('keeps the grant dialog open and reports failures', async () => {
    const { fetchMock } = installFetch({ failGrantPost: true });
    vi.stubGlobal('fetch', fetchMock);
    await openGrantsTab();
    await userEvent.click(await screen.findByRole('button', { name: /添\s*加/ }));
    const dialog = await screen.findByRole('dialog');
    fireEvent.mouseDown(within(dialog).getByRole('combobox',{name:'用户'}));
    const option = await screen.findByText('bob', { selector: '.ant-select-item-option-content' });
    fireEvent.click(option);
    await submitWizard(dialog);
    expect(await screen.findByText('授权失败')).toBeInTheDocument();
    expect(screen.getByText('授予连接权限')).toBeInTheDocument();
  });
});
