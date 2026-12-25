import { confirmAudit } from '../../test/confirmAudit';
import { App as AntApp } from 'antd';
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../../auth/AuthContext';
import { OverlayAclPanels } from './OverlayAclPanels';

const loginAcls = [
  { id: 'la-1', name: '夜间拒绝', priority: 10, action: 'reject', subject_id: '2', subject_username: 'alice' }
];
const loginAssetAcls = [
  {
    id: 'aa-1',
    name: '资产时段',
    priority: 20,
    action: 'review',
    resource_type: 'asset',
    resource_id: '5',
    ip_cidr: '10.0.0.0/8',
    time_start: '22:00',
    time_end: '01:00',
    reviewer_subject_ids: ['3']
  },
  {
    id: 'aa-2',
    name: '全天任意',
    priority: 30,
    action: 'accept',
    resource_type: 'node',
    resource_id: 'n-1',
    ip_cidr: null,
    time_start: null,
    time_end: null
  }
];
const connectMethodAcls = [
  { id: 'ma-1', name: '禁 SFTP', priority: 40, action: 'reject', protocol: 'sftp', resource_type: null, resource_id: null }
];
const nodes = {
  items: [
    { id: 'n-root', tenant_id: 't', parent_id: null, name: '根', is_root: true, ancestor_ids: [] },
    { id: 'n-1', tenant_id: 't', parent_id: 'n-root', name: '生产节点', is_root: false, ancestor_ids: ['n-root'] }
  ],
  total: 2
};
const assets = [{ id: 5, name: '核心主机', address: '10.0.0.5', platform_id: 1, port: 22, is_active: true }];
const directory = { items: [{ id: 2, username: 'alice', display_name: '爱丽丝' }, { id: 3, username: 'bob' }], total: 2 };

function installFetch() {
  const calls: { url: string; method: string; body?: string }[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    if (['POST', 'PATCH', 'DELETE'].includes(method)) {
      const header = new Headers(init?.headers).get('reason');
      expect(header).toBeTruthy();
      if (method !== 'DELETE') expect(decodeURIComponent(header!)).toBe('权限复核');
    }
    calls.push({ url, method, body: typeof init?.body === 'string' ? init.body : undefined });
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true, permissions: ['admin'] });
    }
    if (url.includes('/api/v1/login-acls/') && method === 'GET') return Response.json({ items: loginAcls, total: 1 });
    if (url.includes('/api/v1/login-asset-acls/') && method === 'GET') return Response.json({ items: loginAssetAcls, total: 2 });
    if (url.includes('/api/v1/connect-method-acls/') && method === 'GET') return Response.json({ items: connectMethodAcls, total: 1 });
    if (url.includes('/api/v1/users/')) return Response.json(directory);
    if (url.includes('/api/v1/asset-nodes/')) return Response.json(nodes);
    if (url.startsWith('/api/v1/assets/?')) return Response.json(assets);
    if (method === 'GET') return Response.json({ items: [], total: 0 });
    return Response.json({});
  });
  return { fetchMock, calls };
}

function renderPanels(canWrite = true) {
  render(
    <AuthProvider>
      <AntApp>
        <OverlayAclPanels canWrite={canWrite} />
      </AntApp>
    </AuthProvider>
  );
}

async function openAddModal(index: number) {
  await userEvent.click((await screen.findAllByRole('tab'))[index]);
  const buttons = await screen.findAllByRole('button', { name: /新\s*增/ });
  await userEvent.click(buttons[0]);
  return screen.findByRole('dialog');
}

async function selectOption(combobox: HTMLElement, optionText: string) {
  fireEvent.mouseDown(combobox);
  // 多个下拉可能同时挂载，取最新打开 dropdown 中的选项。
  const options = await screen.findAllByText(optionText, { selector: '.ant-select-item-option-content' });
  fireEvent.click(options[options.length - 1]);
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
  vi.stubGlobal('fetch', installFetch().fetchMock);
});

// jsdom 下 antd 关闭动画回调可能晚于测试清理触发 removeChild，收尾先 flush 一轮宏任务。
afterEach(async () => {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, 30));
  });
});

describe('OverlayAclPanels', () => {
  it('renders three ACL tables with readable user/action/target/time labels', async () => {
    renderPanels();
    expect(await screen.findByText('夜间拒绝')).toBeInTheDocument();
    expect(screen.getByText('alice')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '资产登录 ACL' }));
    expect(screen.getByText('资产时段')).toBeInTheDocument();
    expect(screen.getByText('asset:5')).toBeInTheDocument();
    expect(screen.getByText('10.0.0.0/8')).toBeInTheDocument();
    expect(screen.getByText('22:00-01:00')).toBeInTheDocument();
    expect(screen.getByText('全天任意')).toBeInTheDocument();
    expect(screen.getByText('node:n-1')).toBeInTheDocument();
    expect(screen.getByText('任意 IP')).toBeInTheDocument();
    expect(screen.getByText('全天')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('tab', { name: '连接方式 ACL' }));
    expect(screen.getByText('禁 SFTP')).toBeInTheDocument();
    expect(screen.getByText('全部资产')).toBeInTheDocument();
    expect(screen.getAllByText('拒绝').length).toBeGreaterThan(0);
    expect(screen.getByText('复核')).toBeInTheDocument();
    expect(screen.getByText('允许')).toBeInTheDocument();
  });

  it('creates a login ACL with review action and reviewers', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanels();
    const dialog = await openAddModal(0);
    expect(within(dialog).getByText('新增登录 ACL')).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText('名称'), '复核登录');
    // UserSelect 不转发 Form.Item 注入的 id，按序取第一个 combobox（用户）。
    await selectOption(within(dialog).getAllByRole('combobox')[0], 'alice（爱丽丝）');
    await selectOption(within(dialog).getByRole('combobox', { name: '动作' }), '复核');
    expect(await within(dialog).findByText('复核人')).toBeInTheDocument();
    const combos = within(dialog).getAllByRole('combobox');
    await selectOption(combos[combos.length - 1], 'bob');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await confirmAudit();
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/login-acls/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toMatchObject({
        name: '复核登录',
        action: 'review',
        subject_id: '2',
        reviewer_subject_ids: ['3']
      });
    });
  });

  it('edits and deletes a login ACL through confirm dialog', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanels();
    const row = (await screen.findByText('夜间拒绝')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('编辑登录 ACL')).toBeInTheDocument();
    const nameInput = within(dialog).getByLabelText('名称');
    await userEvent.clear(nameInput);
    await userEvent.type(nameInput, '改名拒绝');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await confirmAudit();
    await waitFor(() => {
      const patch = calls.find((call) => call.url.endsWith('/api/v1/login-acls/la-1') && call.method === 'PATCH');
      expect(patch).toBeTruthy();
      expect(JSON.parse(patch!.body!)).toMatchObject({ name: '改名拒绝', subject_id: '2' });
    });

    await userEvent.click(within(row).getByRole('button', { name: '删除' }));
    const confirmTexts = await screen.findAllByText('确定删除这条？');
    const confirm = confirmTexts[confirmTexts.length - 1].closest('.ant-modal') as HTMLElement;
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/login-acls/la-1') && call.method === 'DELETE')).toBe(true);
    });
  });

  it('creates an asset login ACL scoped to a node', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanels();
    const dialog = await openAddModal(1);
    expect(within(dialog).getByText('新增资产登录 ACL')).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText('名称'), '节点时段');
    await selectOption(within(dialog).getByRole('combobox', { name: '作用对象类型' }), '节点');
    await selectOption(within(dialog).getByRole('combobox', { name: '作用对象' }), '生产节点');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await confirmAudit();
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/login-asset-acls/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toMatchObject({
        name: '节点时段',
        resource_type: 'node',
        resource_id: 'n-1',
        ip_cidr: null,
        time_start: null,
        time_end: null,
        reviewer_subject_ids: []
      });
    });
  });

  it('rejects a cross-midnight time window on edit without calling the API', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanels();
    await userEvent.click(await screen.findByRole('tab', { name: '资产登录 ACL' }));
    const row = (await screen.findByText('资产时段')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('编辑资产登录 ACL')).toBeInTheDocument();
    // review 动作编辑态应展示复核人字段。
    expect(await within(dialog).findByText('复核人')).toBeInTheDocument();
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    expect(await screen.findByText('时间窗口不能跨午夜')).toBeInTheDocument();
    expect(calls.some((call) => call.url.includes('/api/v1/login-asset-acls/') && call.method === 'PATCH')).toBe(false);
  });

  it('deletes asset and method ACLs through confirm dialog', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanels();
    await userEvent.click(await screen.findByRole('tab', { name: '资产登录 ACL' }));
    const assetRow = (await screen.findByText('全天任意')).closest('tr') as HTMLElement;
    await userEvent.click(within(assetRow).getByRole('button', { name: '删除' }));
    let confirm = await screen.findByRole('dialog');
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/login-asset-acls/aa-2') && call.method === 'DELETE')).toBe(true);
    });

    await userEvent.click(screen.getByRole('tab', { name: '连接方式 ACL' }));
    const methodRow = (await screen.findByText('禁 SFTP')).closest('tr') as HTMLElement;
    await userEvent.click(within(methodRow).getByRole('button', { name: '删除' }));
    confirm = await screen.findByRole('dialog');
    await userEvent.type(within(confirm).getByLabelText('操作理由'), '不再使用');
    await userEvent.click(within(confirm).getByRole('button', { name: /删\s*除/ }));
    await waitFor(() => {
      expect(calls.some((call) => call.url.endsWith('/api/v1/connect-method-acls/ma-1') && call.method === 'DELETE')).toBe(true);
    });
  });

  it('creates a connect-method ACL for all assets and edits it to a single asset', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    renderPanels();
    const dialog = await openAddModal(2);
    expect(within(dialog).getByText('新增连接方式 ACL')).toBeInTheDocument();
    await userEvent.type(within(dialog).getByLabelText('名称'), '全局禁 SFTP');
    await userEvent.click(within(dialog).getByRole('button', { name: 'OK' }));
    await confirmAudit();
    await waitFor(() => {
      const post = calls.find((call) => call.url.endsWith('/api/v1/connect-method-acls/') && call.method === 'POST');
      expect(post).toBeTruthy();
      expect(JSON.parse(post!.body!)).toMatchObject({
        name: '全局禁 SFTP',
        protocol: 'ssh',
        resource_type: null,
        resource_id: null
      });
    });

    const row = (await screen.findByText('禁 SFTP')).closest('tr') as HTMLElement;
    await userEvent.click(within(row).getByRole('button', { name: '编辑' }));
    const editDialog = await screen.findByRole('dialog');
    expect(within(editDialog).getByText('编辑连接方式 ACL')).toBeInTheDocument();
    await selectOption(within(editDialog).getByRole('combobox', { name: '作用对象' }), '资产');
    await selectOption(within(editDialog).getByRole('combobox', { name: '节点或资产' }), '核心主机 · 10.0.0.5:22');
    await userEvent.click(within(editDialog).getByRole('button', { name: 'OK' }));
    await confirmAudit();
    await waitFor(() => {
      const patch = calls.find((call) => call.url.endsWith('/api/v1/connect-method-acls/ma-1') && call.method === 'PATCH');
      expect(patch).toBeTruthy();
      expect(JSON.parse(patch!.body!)).toMatchObject({ resource_type: 'asset', resource_id: '5' });
    });
  });

  it('hides write buttons when canWrite is false', async () => {
    renderPanels(false);
    expect(await screen.findByText('夜间拒绝')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /新\s*增/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '编辑' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: '删除' })).not.toBeInTheDocument();
  });
});
