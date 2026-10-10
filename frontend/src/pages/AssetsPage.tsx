import { useMemo, useState, type MouseEvent, type ReactNode } from 'react';
import { StarFilled, StarOutlined } from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  DatePicker,
  Empty,
  Form,
  Input,
  Modal,
  Radio,
  Segmented,
  Select,
  Space,
  Switch,
  Table,
  Tabs,
  Tag,
  Tooltip,
  Tree,
  Typography
} from 'antd';
import type { DataNode } from 'antd/es/tree';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { ErrorState, LoadingState } from '../components/StatusView';
import { UserSelect } from '../components/UserSelect';
import type { ApiError } from '../api/client';
import { getErrorMessage, useApiData, useApiMessage } from './pageUtils';
import type {
  Asset,
  AssetGrant,
  AssetNode,
  ConnectImpact,
  ListResponse,
  Platform,
  TreeAsset,
  UserGroup,
  Zone
} from './types';

type Surface = 'manage' | 'connect';

/** 已接线可建连通道（与 backend WIRED_CONNECT_PROTOCOLS 对齐）。未接线灰显「尚未支持」。 */
export const WIRED_CONNECT_PROTOCOLS = new Set([
  'ssh',
  'sftp',
  'rdp',
  'vnc',
  'k8s',
  'kubernetes',
  'postgresql',
  'mysql',
  'mariadb',
  'sqlserver',
  'oracle'
]);

export function isWiredConnectProtocol(protocol: string): boolean {
  return WIRED_CONNECT_PROTOCOLS.has(protocol.toLowerCase());
}


function tokenPermissions(token: string | null): string[] {
  if (!token) {
    return [];
  }
  const payload = token.split('.')[1];
  if (!payload) {
    return [];
  }
  try {
    const normalized = payload.replace(/-/g, '+').replace(/_/g, '/');
    const json = JSON.parse(atob(normalized)) as { permissions?: unknown };
    return Array.isArray(json.permissions) ? json.permissions.map(String) : [];
  } catch {
    return [];
  }
}

function canManageAssets(isSuperuser: boolean, token: string | null): boolean {
  const permissions = tokenPermissions(token);
  return isSuperuser || permissions.includes('admin');
}

export function connectProtocolsForPlatform(platform?: Platform | null): string[] {
  if (platform?.protocols) {
    try {
      const parsed = JSON.parse(platform.protocols) as unknown;
      if (Array.isArray(parsed) && parsed.length) {
        return parsed.map(String);
      }
    } catch {
      return ['ssh'];
    }
  }
  return ['ssh'];
}

export function connectProtocolsForAsset(asset: Asset, platform?: Platform | null): string[] {
  if (Array.isArray(asset.connect_protocols)) {
    return asset.connect_protocols;
  }
  return connectProtocolsForPlatform(platform);
}

function isK8sProtocol(protocol: string): boolean {
  const value = protocol.toLowerCase();
  return value === 'k8s' || value === 'kubernetes';
}

export function k8sConnectBlockedCopy(asset: Asset): string | null {
  const address = (asset.address || '').trim();
  const lowered = address.toLowerCase();
  if (!address || lowered.startsWith('http://') || !asset.has_server_ca) {
    return '无法连接（需要 HTTPS 和 CA）';
  }
  if (!(asset.namespace || '').trim()) {
    return '无法连接';
  }
  return null;
}

type K8sPodItem = { name: string; containers: string[] };
type K8sPodList = { namespace: string; items: K8sPodItem[]; total: number };

function impactCopy(impact: ConnectImpact): string {
  if (!impact.lost.length) {
    return '没有人会因此失去连接。';
  }
  return impact.lost
    .map((row) => `${row.subject_id} 将无法连接 ${row.asset_name}`)
    .join('\n');
}

export function AssetsPage() {
  const { user, token } = useAuth();
  const canManage = canManageAssets(Boolean(user?.is_superuser), token);
  const [surface, setSurface] = useState<Surface>('manage');
  const showManage = canManage && surface === 'manage';

  return (
    <section className="jg-page">
      <div className="jg-page-header">
        <div>
          <Typography.Title level={2}>资产列表</Typography.Title>
          <Typography.Text type="secondary">
            {showManage ? '把资产挂到树上，给人开通 connect。' : '选择当前可连接的资产。'}
          </Typography.Text>
        </div>
        <Space>
          {canManage ? (
            <Segmented
              value={surface}
              onChange={(value) => setSurface(value as Surface)}
              options={[
                { label: '管理', value: 'manage' },
                { label: '连接', value: 'connect' }
              ]}
            />
          ) : null}
          {!showManage ? (
            <Link to="/workflow">
              <Button type="primary">发起 JIT 申请</Button>
            </Link>
          ) : null}
        </Space>
      </div>
      {showManage ? <AssetManagePanel /> : <AssetConnectPanel />}
    </section>
  );
}

function AssetConnectPanel() {
  const { api } = useAuth();
  const message = useApiMessage();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const onlyFavorites = searchParams.get('favorite') === '1';
  const assets = useApiData(() => api.get<Asset[]>('/api/v1/assets/'), []);
  const favorites = useApiData(
    () => (onlyFavorites ? api.get<Asset[]>('/api/v1/assets/?favorite=true') : Promise.resolve([] as Asset[])),
    [onlyFavorites]
  );
  const platforms = useApiData(() => api.get<Platform[]>('/api/v1/assets/platforms'), []);
  const platformMap = new Map((platforms.data ?? []).map((item) => [item.id, item]));
  const [pendingFavorites, setPendingFavorites] = useState<Record<number, boolean>>({});
  const withProtocols = (items: Asset[]) =>
    items.filter((asset) => connectProtocolsForAsset(asset, platformMap.get(asset.platform_id)).length > 0);
  const isFavorite = (asset: Asset) =>
    Object.prototype.hasOwnProperty.call(pendingFavorites, asset.id)
      ? pendingFavorites[asset.id]
      : Boolean(asset.is_favorite);
  const catalogRows = withProtocols(assets.data ?? []);
  const rows = onlyFavorites
    ? withProtocols(favorites.data ?? []).filter((asset) => isFavorite(asset))
    : catalogRows;
  const waitingForFavorites = onlyFavorites && catalogRows.length > 0 && favorites.loading;
  const showNoConnectable = !assets.loading && !assets.error && catalogRows.length === 0;
  const showFavoriteEmpty =
    onlyFavorites &&
    !showNoConnectable &&
    !waitingForFavorites &&
    !favorites.error &&
    rows.length === 0;

  const setOnlyFavorites = (checked: boolean) => {
    const next = new URLSearchParams(searchParams);
    if (checked) {
      next.set('favorite', '1');
    } else {
      next.delete('favorite');
    }
    setSearchParams(next, { replace: true });
  };

  const toggleFavorite = async (asset: Asset) => {
    const previous = isFavorite(asset);
    setPendingFavorites((current) => ({ ...current, [asset.id]: !previous }));
    try {
      if (previous) {
        await api.delete(`/api/v1/assets/${asset.id}/favorite`);
      } else {
        await api.put(`/api/v1/assets/${asset.id}/favorite`);
      }
      assets.reload();
      favorites.reload();
    } catch {
      setPendingFavorites((current) => ({ ...current, [asset.id]: previous }));
      message.error('操作失败');
    }
  };

  const [connectError, setConnectError] = useState('');
  const [assetLoginReview, setAssetLoginReview] = useState<{
    assetId: string;
    accountId: string;
    protocol: string;
  } | null>(null);
  const [assetApplyLoading, setAssetApplyLoading] = useState(false);
  const [k8sOpen, setK8sOpen] = useState(false);
  const [k8sLoading, setK8sLoading] = useState(false);
  const [k8sAsset, setK8sAsset] = useState<Asset | null>(null);
  const [k8sProtocol, setK8sProtocol] = useState('k8s');
  const [k8sNamespace, setK8sNamespace] = useState('');
  const [k8sPods, setK8sPods] = useState<K8sPodItem[]>([]);
  const [pod, setPod] = useState<string | undefined>();
  const [container, setContainer] = useState<string | undefined>();
  const [k8sStreamMode, setK8sStreamMode] = useState<'pty' | 'attach'>('pty');

  const openK8sModal = async (asset: Asset, protocol: string) => {
    setConnectError('');
    setAssetLoginReview(null);
    const blocked = k8sConnectBlockedCopy(asset);
    if (blocked) {
      setConnectError(blocked);
      setK8sOpen(false);
      return;
    }
    setK8sLoading(true);
    try {
      const accountId = asset.username || 'default';
      const data = await api.get<K8sPodList>(
        `/api/v1/assets/${asset.id}/k8s/pods?account_id=${encodeURIComponent(accountId)}`
      );
      setK8sAsset(asset);
      setK8sProtocol(protocol);
      setK8sNamespace(data.namespace || asset.namespace || '');
      setK8sPods(data.items ?? []);
      setPod(undefined);
      setContainer(undefined);
      setK8sStreamMode('pty');
      setK8sOpen(true);
    } catch (err) {
      const apiErr = err as ApiError;
      const detail = apiErr?.detail;
      const code =
        apiErr?.code ||
        (detail && typeof detail === 'object' && detail !== null && 'code' in detail
          ? String((detail as { code?: string }).code || '')
          : '');
      if (code === 'ASSET_LOGIN_REVIEW_REQUIRED') {
        setConnectError(
          (detail && typeof detail === 'object' && detail !== null && 'message' in detail
            ? String((detail as { message?: string }).message || '')
            : '') || '资产登录待复核'
        );
        setAssetLoginReview({
          assetId: String(asset.id),
          accountId: asset.username || 'default',
          protocol
        });
      } else {
        setConnectError(getErrorMessage(err));
        setAssetLoginReview(null);
      }
      setK8sOpen(false);
    } finally {
      setK8sLoading(false);
    }
  };

  const confirmK8s = () => {
    if (!k8sAsset || !pod) {
      return;
    }
    setK8sOpen(false);
    navigate('/workflow', {
      state: {
        assetId: String(k8sAsset.id),
        accountId: k8sAsset.username || 'default',
        protocol: k8sProtocol,
        pod,
        container: container || '',
        k8sStreamMode
      }
    });
  };

  const selectedPod = k8sPods.find((item) => item.name === pod);
  const containerOptions = selectedPod?.containers ?? [];

  return (
    <Card>
      <div className="asset-favorite-toolbar">
        <span>只看收藏</span>
        <Switch aria-label="只看收藏" checked={onlyFavorites} onChange={setOnlyFavorites} />
      </div>
      {assets.loading || waitingForFavorites ? <LoadingState /> : null}
      {assets.error ? <ErrorState message={assets.error} onRetry={assets.reload} /> : null}
      {!assets.error && onlyFavorites && favorites.error ? (
        <ErrorState message={favorites.error} onRetry={favorites.reload} />
      ) : null}
      {connectError ? (
        <Alert
          type={assetLoginReview ? 'warning' : 'error'}
          showIcon
          message={connectError}
          style={{ marginBottom: 16 }}
          action={
            assetLoginReview ? (
              <Button
                size="small"
                type="primary"
                loading={assetApplyLoading}
                onClick={async () => {
                  setAssetApplyLoading(true);
                  try {
                    await api.post('/api/v1/workflows/asset-login-reviews', {
                      asset_id: assetLoginReview.assetId,
                      account_id: assetLoginReview.accountId,
                      protocol: assetLoginReview.protocol,
                      action: 'asset_login.review',
                      reason: '资产登录复核',
                      requested_ttl_seconds: 28800,
                      metadata: {}
                    });
                    setConnectError('资产登录待复核');
                  } catch (err) {
                    setConnectError(getErrorMessage(err));
                  } finally {
                    setAssetApplyLoading(false);
                  }
                }}
              >
                申请资产登录复核
              </Button>
            ) : undefined
          }
        />
      ) : null}
      {showNoConnectable ? (
        <Empty
          description={
            <Space direction="vertical" size={0}>
              <span>没有可连接的资产</span>
              <Typography.Text type="secondary">请联系管理员授权</Typography.Text>
            </Space>
          }
        />
      ) : null}
      {showFavoriteEmpty ? (
        <Empty
          description={
            <Space direction="vertical" size={0}>
              <span>还没有收藏的资产</span>
              <Typography.Text type="secondary">在资产行点星标即可收藏</Typography.Text>
            </Space>
          }
        />
      ) : null}
      {!assets.loading && !waitingForFavorites && !assets.error && !favorites.error && rows.length > 0 ? (
        <Table
          rowKey="id"
          dataSource={rows}
          pagination={{ pageSize: 10 }}
          onRow={() => ({
            onClick: (event) => {
              const target = event.target as HTMLElement | null;
              if (target?.closest('[data-asset-favorite="true"]')) {
                event.preventDefault();
                event.stopPropagation();
              }
            }
          })}
          columns={[
            {
              title: '',
              key: 'favorite',
              width: 48,
              render: (_: unknown, record: Asset) => {
                const favorited = isFavorite(record);
                const label = favorited ? '取消收藏' : '收藏';
                return (
                  <Tooltip title={label}>
                    <Button
                      type="text"
                      htmlType="button"
                      aria-label={label}
                      data-asset-favorite="true"
                      icon={
                        favorited ? (
                          <StarFilled
                            className="asset-favorite-star asset-favorite-star--filled"
                            style={{ color: '#d97706' }}
                          />
                        ) : (
                          <StarOutlined
                            className="asset-favorite-star asset-favorite-star--empty"
                            style={{ color: '#8c8c8c' }}
                          />
                        )
                      }
                      onClick={(event: MouseEvent<HTMLElement>) => {
                        event.preventDefault();
                        event.stopPropagation();
                        void toggleFavorite(record);
                      }}
                    />
                  </Tooltip>
                );
              }
            },
            { title: '资产名称', dataIndex: 'name' },
            { title: '地址', dataIndex: 'address' },
            {
              title: '平台',
              dataIndex: 'platform_id',
              render: (id: number) => platformMap.get(id)?.name ?? `平台 #${id}`
            },
            { title: '端口', dataIndex: 'port' },
            {
              title: '状态',
              dataIndex: 'is_active',
              render: (active: boolean) => (
                <Tag color={active ? 'green' : 'red'}>{active ? '可访问' : '停用'}</Tag>
              )
            },
            {
              title: '操作',
              render: (_: unknown, record: Asset) => {
                const protocols = connectProtocolsForAsset(record, platformMap.get(record.platform_id));
                return (
                  <Space>
                    {protocols.map((protocol) => {
                      const label = protocols.length === 1 ? '连接' : `连接 ${protocol}`;
                      if (!isWiredConnectProtocol(protocol)) {
                        return (
                          <Tooltip key={protocol} title="尚未支持">
                            <Button type="link" disabled>
                              {label}
                            </Button>
                          </Tooltip>
                        );
                      }
                      if (isK8sProtocol(protocol)) {
                        return (
                          <Button
                            key={protocol}
                            type="link"
                            loading={k8sLoading}
                            onClick={() => void openK8sModal(record, protocol)}
                          >
                            {label}
                          </Button>
                        );
                      }
                      return (
                        <Link
                          key={protocol}
                          to="/workflow"
                          state={{
                            assetId: String(record.id),
                            accountId: record.username || 'default',
                            protocol
                          }}
                        >
                          <Button type="link">{label}</Button>
                        </Link>
                      );
                    })}
                  </Space>
                );
              }
            }
          ]}
        />
      ) : null}
      <Modal
        title="连接"
        open={k8sOpen}
        onOk={confirmK8s}
        onCancel={() => setK8sOpen(false)}
        okText="连接"
        cancelText="取消"
        okButtonProps={{ disabled: !pod, autoInsertSpace: false }}
        cancelButtonProps={{ autoInsertSpace: false }}
        destroyOnHidden
      >
        <Form layout="vertical">
          <Form.Item label="方式" htmlFor="k8s-connect-mode">
            <Radio.Group
              id="k8s-connect-mode"
              aria-label="方式"
              value={k8sStreamMode}
              onChange={(event) => setK8sStreamMode(event.target.value)}
              optionType="button"
              buttonStyle="solid"
              options={[
                { label: '交互终端', value: 'pty' },
                { label: '附加到容器', value: 'attach' }
              ]}
            />
          </Form.Item>
          <Form.Item label="Namespace" htmlFor="k8s-connect-namespace">
            <Input id="k8s-connect-namespace" value={k8sNamespace} readOnly />
          </Form.Item>
          <Form.Item label="Pod" required htmlFor="k8s-connect-pod">
            <Select
              id="k8s-connect-pod"
              value={pod}
              placeholder="选择 Pod"
              onChange={(value) => {
                setPod(value);
                setContainer(undefined);
              }}
              notFoundContent="没有可执行的 Pod"
              options={k8sPods.map((item) => ({ label: item.name, value: item.name }))}
            />
          </Form.Item>
          <Form.Item label="容器" htmlFor="k8s-connect-container">
            <Select
              id="k8s-connect-container"
              allowClear
              value={container}
              placeholder="默认容器"
              onChange={(value) => setContainer(value)}
              options={containerOptions.map((name) => ({ label: name, value: name }))}
            />
          </Form.Item>
        </Form>
      </Modal>
    </Card>
  );
}

function AssetManagePanel() {
  const { api } = useAuth();
  const nodesQuery = useApiData(() => api.get<{ items: AssetNode[] }>('/api/v1/asset-nodes/'), []);
  const [selectedId, setSelectedId] = useState<string>('');
  const [rightTab, setRightTab] = useState('assets');
  const [focusAssetId, setFocusAssetId] = useState<number | null>(null);
  const nodes = useMemo(() => nodesQuery.data?.items ?? [], [nodesQuery.data]);
  const selected = nodes.find((node) => node.id === selectedId) ?? nodes.find((node) => node.is_root);

  const treeData = useMemo(() => buildTree(nodes), [nodes]);

  const reloadAll = () => {
    nodesQuery.reload();
  };

  return (
    <div className="jg-asset-layout">
      <Card className="jg-asset-tree" title="树">
        {nodesQuery.loading ? <LoadingState /> : null}
        {nodesQuery.error ? <ErrorState message={nodesQuery.error} onRetry={nodesQuery.reload} /> : null}
        {!nodesQuery.loading && nodes.length === 0 ? (
          <Empty
            description="还没有节点"
            image={Empty.PRESENTED_IMAGE_SIMPLE}
          >
            <CreateNodeButton parentId={null} onDone={reloadAll} />
          </Empty>
        ) : null}
        {treeData.length ? (
          <Tree
            blockNode
            selectedKeys={selected ? [selected.id] : []}
            treeData={treeData}
            defaultExpandAll
            onSelect={(keys) => {
              const id = String(keys[0] || '');
              setSelectedId(id);
              setFocusAssetId(null);
              setRightTab('assets');
            }}
          />
        ) : null}
      </Card>
      <Card>
        {selected?.is_root ? (
          <Space direction="vertical" size={16} style={{ width: '100%' }}>
            <Typography.Paragraph>根节点只用于组织树，不能挂资产或授权。</Typography.Paragraph>
            <CreateNodeButton parentId={selected.id} onDone={reloadAll} label="创建节点" />
          </Space>
        ) : selected ? (
          <NodeWorkspace
            node={selected}
            nodes={nodes}
            rightTab={rightTab}
            focusAssetId={focusAssetId}
            onTab={setRightTab}
            onFocusAsset={setFocusAssetId}
            onTreeChanged={reloadAll}
          />
        ) : (
          <Empty description="还没有节点" />
        )}
      </Card>
    </div>
  );
}

function NodeWorkspace({
  node,
  nodes,
  rightTab,
  focusAssetId,
  onTab,
  onFocusAsset,
  onTreeChanged
}: {
  node: AssetNode;
  nodes: AssetNode[];
  rightTab: string;
  focusAssetId: number | null;
  onTab: (tab: string) => void;
  onFocusAsset: (id: number | null) => void;
  onTreeChanged: () => void;
}) {
  const { api } = useAuth();
  const notify = useApiMessage();
  const assets = useApiData(
    () => api.get<{ items: TreeAsset[] }>(`/api/v1/asset-nodes/${node.id}/assets`),
    [node.id]
  );
  const grantsPath =
    focusAssetId != null
      ? `/api/v1/asset-permissions/by-asset/${focusAssetId}`
      : `/api/v1/asset-nodes/${node.id}/permissions`;
  const grants = useApiData(() => api.get<{ items: AssetGrant[] }>(grantsPath), [grantsPath]);

  const rename = () => {
    let name = node.name;
    Modal.confirm({
      title: '重命名',
      content: <Input defaultValue={node.name} onChange={(event) => { name = event.target.value; }} />,
      onOk: async () => {
        await api.patch(`/api/v1/asset-nodes/${node.id}`, { name });
        onTreeChanged();
      }
    });
  };

  const moveTo = () => {
    const options = nodes
      .filter((item) => item.id !== node.id && !item.ancestor_ids.includes(node.id))
      .map((item) => ({ value: item.id, label: item.name }));
    let parentId = options[0]?.value as string | undefined;
    Modal.confirm({
      title: '移动到…',
      content: (
        <Select
          style={{ width: '100%' }}
          defaultValue={parentId}
          options={options}
          onChange={(value) => {
            parentId = value;
          }}
        />
      ),
      onOk: async () => {
        if (!parentId) {
          return;
        }
        const impact = await api.get<ConnectImpact>(
          `/api/v1/asset-nodes/${node.id}/move-impact?parent_id=${encodeURIComponent(parentId)}`
        );
        await new Promise<void>((resolve, reject) => {
          Modal.confirm({
            title: '确认移动',
            content: <pre style={{ whiteSpace: 'pre-wrap' }}>{impactCopy(impact)}</pre>,
            onOk: async () => {
              await api.post(`/api/v1/asset-nodes/${node.id}/move`, { parent_id: parentId });
              onTreeChanged();
              resolve();
            },
            onCancel: () => reject(new Error('cancelled'))
          });
        }).catch(() => undefined);
      }
    });
  };

  const removeNode = async () => {
    try {
      await api.delete(`/api/v1/asset-nodes/${node.id}`);
      onTreeChanged();
    } catch (error) {
      notify.error(getErrorMessage(error));
    }
  };

  return (
    <Space direction="vertical" size={16} style={{ width: '100%' }}>
      <Space wrap>
        <Typography.Title level={4} style={{ margin: 0 }}>
          {node.name}
        </Typography.Title>
        <CreateNodeButton parentId={node.id} onDone={onTreeChanged} label="创建子节点" />
        <Button onClick={rename}>重命名</Button>
        <Button onClick={moveTo}>移动到…</Button>
        <Button danger onClick={() => void removeNode()}>
          删除
        </Button>
      </Space>
      <Tabs
        activeKey={rightTab}
        onChange={(key) => {
          if (key === 'assets') {
            onFocusAsset(null);
          }
          onTab(key);
        }}
        items={[
          {
            key: 'assets',
            label: '直属资产',
            children: (
              <DirectAssetsTab
                node={node}
                items={assets.data?.items ?? []}
                loading={assets.loading}
                error={assets.error}
                onReload={() => {
                  assets.reload();
                  onTreeChanged();
                }}
                onWhoCanConnect={(assetId) => {
                  onFocusAsset(assetId);
                  onTab('grants');
                }}
              />
            )
          },
          {
            key: 'grants',
            label: '谁能连',
            children: (
              <WhoCanConnectTab
                node={node}
                assetId={focusAssetId}
                items={grants.data?.items ?? []}
                loading={grants.loading}
                error={grants.error}
                onReload={grants.reload}
              />
            )
          }
        ]}
      />
    </Space>
  );
}

function DirectAssetsTab({
  node,
  items,
  loading,
  error,
  onReload,
  onWhoCanConnect
}: {
  node: AssetNode;
  items: TreeAsset[];
  loading: boolean;
  error: string;
  onReload: () => void;
  onWhoCanConnect: (assetId: number) => void;
}) {
  const { api } = useAuth();
  const notify = useApiMessage();
  const zones = useApiData(() => api.get<{ items: Zone[]; total: number }>('/api/v1/zones/'), []);
  const [editOpen, setEditOpen] = useState(false);
  const [editing, setEditing] = useState<TreeAsset | null>(null);
  const [editForm] = Form.useForm<{ zone_id?: number | null }>();

  const hang = async () => {
    const picker = await api.get<{ items: TreeAsset[] }>('/api/v1/asset-nodes/ungrouped-assets');
    const options = picker.items
      .filter((item) => item.node_id !== node.id)
      .map((item) => ({ value: item.id, label: `${item.name}（${item.location_label}）` }));
    let assetId = options[0]?.value as number | undefined;
    Modal.confirm({
      title: '挂已有资产',
      content: (
        <Select
          style={{ width: '100%' }}
          defaultValue={assetId}
          options={options}
          onChange={(value) => {
            assetId = value;
          }}
        />
      ),
      onOk: async () => {
        if (assetId == null) {
          return;
        }
        const impact = await api.get<ConnectImpact>(
          `/api/v1/asset-nodes/${node.id}/hang-impact?asset_id=${assetId}`
        );
        await new Promise<void>((resolve, reject) => {
          Modal.confirm({
            title: '确认挂载',
            content: <pre style={{ whiteSpace: 'pre-wrap' }}>{impactCopy(impact)}</pre>,
            onOk: async () => {
              await api.post(`/api/v1/asset-nodes/${node.id}/assets`, { asset_id: assetId });
              onReload();
              resolve();
            },
            onCancel: () => reject(new Error('cancelled'))
          });
        }).catch(() => undefined);
      }
    });
  };

  const ungroup = async (assetId: number) => {
    const impact = await api.get<ConnectImpact>(
      `/api/v1/asset-nodes/ungroup-impact?asset_id=${assetId}`
    );
    Modal.confirm({
      title: '移出',
      content: <pre style={{ whiteSpace: 'pre-wrap' }}>{impactCopy(impact)}</pre>,
      onOk: async () => {
        await api.post('/api/v1/asset-nodes/ungroup', { asset_id: assetId });
        onReload();
      }
    });
  };

  const openEdit = (record: TreeAsset) => {
    setEditing(record);
    editForm.setFieldsValue({
      zone_id: record.zone_id ?? undefined
    });
    setEditOpen(true);
  };

  const zoneName = (zoneId: number | null | undefined) => {
    if (zoneId == null) {
      return '直连';
    }
    const match = (zones.data?.items ?? []).find((item) => item.id === zoneId);
    return match?.name ?? `网域 #${zoneId}`;
  };

  if (loading) {
    return <LoadingState />;
  }
  if (error) {
    return <ErrorState message={error} onRetry={onReload} />;
  }
  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <Button onClick={() => void hang()}>挂已有资产</Button>
      {items.length === 0 ? (
        <Empty description="这个节点下还没有资产" />
      ) : (
        <Table
          rowKey="id"
          dataSource={items}
          pagination={false}
          columns={[
            { title: '资产', dataIndex: 'name' },
            { title: '地址', dataIndex: 'address' },
            {
              title: '所属网域',
              render: (_: unknown, record: TreeAsset) => zoneName(record.zone_id)
            },
            {
              title: '操作',
              render: (_: unknown, record: TreeAsset) => (
                <Space>
                  <Button type="link" onClick={() => openEdit(record)}>
                    编辑
                  </Button>
                  <Button type="link" onClick={() => onWhoCanConnect(record.id)}>
                    谁能连
                  </Button>
                  <Button type="link" onClick={() => void ungroup(record.id)}>
                    移出
                  </Button>
                </Space>
              )
            }
          ]}
        />
      )}
      <Modal
        title="编辑资产"
        open={editOpen}
        onCancel={() => setEditOpen(false)}
        onOk={() => editForm.submit()}
        destroyOnHidden
      >
        <Form
          form={editForm}
          layout="vertical"
          onFinish={async (values) => {
            if (!editing) {
              return;
            }
            try {
              await api.patch(`/api/v1/assets/${editing.id}`, {
                zone_id: values.zone_id ?? null
              });
              notify.success('已保存');
              setEditOpen(false);
              onReload();
            } catch (err) {
              notify.error(getErrorMessage(err));
            }
          }}
        >
          <Form.Item label="所属网域" name="zone_id">
            <Select
              allowClear
              placeholder="直连"
              options={(zones.data?.items ?? []).map((item) => ({
                value: item.id,
                label: item.name
              }))}
            />
          </Form.Item>
        </Form>
      </Modal>
    </Space>
  );
}

function WhoCanConnectTab({
  node,
  assetId,
  items,
  loading,
  error,
  onReload
}: {
  node: AssetNode;
  assetId: number | null;
  items: AssetGrant[];
  loading: boolean;
  error: string;
  onReload: () => void;
}) {
  const { api } = useAuth();
  const [open, setOpen] = useState(false);
  const groups = useApiData(() => api.get<ListResponse<UserGroup>>('/api/v1/user-groups/'), []);
  const directoryUsers = useApiData(
    () => api.get<{ items: Array<{ id: number | string; username: string; display_name?: string }>; total: number }>(
      '/api/v1/users/'
    ),
    []
  );
  const groupById = useMemo(() => {
    const map = new Map<string, UserGroup>();
    for (const group of groups.data?.items ?? []) {
      map.set(group.id, group);
    }
    return map;
  }, [groups.data]);
  const userById = useMemo(() => {
    const map = new Map<string, string>();
    for (const user of directoryUsers.data?.items ?? []) {
      map.set(String(user.id), user.display_name ? `${user.username}（${user.display_name}）` : user.username);
    }
    return map;
  }, [directoryUsers.data]);

  const subjectLabel = (record: AssetGrant): { text: ReactNode; disabled: boolean } => {
    if (record.subject_type === 'user_group') {
      const group = groupById.get(record.subject_id);
      const name = group?.name ?? record.subject_id;
      const disabled = group ? !group.enabled : false;
      return {
        text: (
          <Space>
            <span style={disabled ? { color: 'rgba(0,0,0,0.45)' } : undefined}>{`组 ${name}`}</span>
            {disabled ? <Tag>已停用</Tag> : null}
          </Space>
        ),
        disabled
      };
    }
    const label = userById.get(record.subject_id) ?? record.subject_id;
    return { text: `用户 ${label}`, disabled: false };
  };

  const remove = async (grant: AssetGrant) => {
    if (grant.inherited) {
      return;
    }
    if (grant.subject_type === 'user_group') {
      const group = groupById.get(grant.subject_id);
      const name = group?.name ?? grant.subject_id;
      const count = group?.member_count ?? 0;
      Modal.confirm({
        title: `确定移出 组 ${name}（${count} 人）？`,
        okText: '移出',
        okType: 'danger',
        cancelText: '取消',
        onOk: async () => {
          await api.delete(`/api/v1/asset-permissions/${grant.id}`);
          onReload();
        }
      });
      return;
    }
    await api.delete(`/api/v1/asset-permissions/${grant.id}`);
    onReload();
  };

  return (
    <Space direction="vertical" style={{ width: '100%' }}>
      <Button type="primary" onClick={() => setOpen(true)}>
        添加
      </Button>
      {loading ? <LoadingState /> : null}
      {error ? <ErrorState message={error} onRetry={onReload} /> : null}
      {!loading && !error && items.length === 0 ? <Empty description="还没有人能连" /> : null}
      {!loading && !error && items.length > 0 ? (
        <Table
          rowKey="id"
          dataSource={items}
          pagination={false}
          columns={[
            {
              title: '主体',
              render: (_: unknown, record: AssetGrant) => subjectLabel(record).text
            },
            {
              title: '来源',
              render: (_: unknown, record: AssetGrant) =>
                record.inherited && record.inherited_from_node_name
                  ? `来自节点 ${record.inherited_from_node_name}`
                  : '直接授权'
            },
            {
              title: '到期',
              render: (_: unknown, record: AssetGrant) =>
                record.expired ? <Tag>已过期</Tag> : record.expires_at || '长期'
            },
            {
              title: '操作',
              render: (_: unknown, record: AssetGrant) =>
                record.inherited ? null : (
                  <Button type="link" danger onClick={() => void remove(record)}>
                    移出
                  </Button>
                )
            }
          ]}
        />
      ) : null}
      <AddGrantModal
        open={open}
        nodeId={node.id}
        assetId={assetId}
        onClose={() => setOpen(false)}
        onDone={() => {
          setOpen(false);
          onReload();
        }}
      />
    </Space>
  );
}

function AddGrantModal({
  open,
  nodeId,
  assetId,
  onClose,
  onDone
}: {
  open: boolean;
  nodeId: string;
  assetId: number | null;
  onClose: () => void;
  onDone: () => void;
}) {
  const { api } = useAuth();
  const notify = useApiMessage();
  const [form] = Form.useForm();
  const allGroups = useApiData(() => api.get<ListResponse<UserGroup>>('/api/v1/user-groups/'), []);
  const enabledOptions = (allGroups.data?.items ?? [])
    .filter((group) => group.enabled)
    .map((group) => ({
      value: group.id,
      label: `组 ${group.name}`
    }));

  return (
    <Modal
      title="谁能连接"
      open={open}
      onCancel={onClose}
      onOk={() => {
        form.submit();
      }}
    >
      <Form
        form={form}
        layout="vertical"
        onFinish={async (values: {
          subject_id: string;
          subject_type: 'user' | 'user_group';
          expires_at?: { toISOString?: () => string };
          from_ticket?: string;
        }) => {
          const body = {
            subject_id: String(values.subject_id),
            subject_type: values.subject_type,
            expires_at: values.expires_at?.toISOString?.() ?? null,
            from_ticket: values.from_ticket?.trim() || null
          };
          try {
            if (assetId != null) {
              await api.post(`/api/v1/asset-permissions/by-asset/${assetId}`, body);
            } else {
              await api.post(`/api/v1/asset-nodes/${nodeId}/permissions`, body);
            }
            form.resetFields();
            onDone();
          } catch (error) {
            notify.error(getErrorMessage(error));
          }
        }}
      >
        <Form.Item name="subject_type" label="主体" initialValue="user">
          <Select options={[{ value: 'user', label: '用户' }, { value: 'user_group', label: '用户组' }]} />
        </Form.Item>
        <Form.Item noStyle shouldUpdate={(prev, next) => prev.subject_type !== next.subject_type}>
          {({ getFieldValue }) =>
            getFieldValue('subject_type') === 'user_group' ? (
              <Form.Item name="subject_id" label="用户组" rules={[{ required: true, message: '请选择用户组' }]}>
                <Select
                  showSearch
                  optionFilterProp="label"
                  placeholder="只列启用组"
                  options={enabledOptions}
                  loading={allGroups.loading}
                />
              </Form.Item>
            ) : (
              <Form.Item name="subject_id" label="用户" rules={[{ required: true, message: '请选择用户' }]}>
                <UserSelect />
              </Form.Item>
            )
          }
        </Form.Item>
        <Form.Item name="expires_at" label="到期">
          <DatePicker showTime placeholder="长期" style={{ width: '100%' }} />
        </Form.Item>
        <Form.Item name="from_ticket" label="来源工单">
          <Input placeholder="可选，例如 ticket-64" />
        </Form.Item>
      </Form>
    </Modal>
  );
}

function CreateNodeButton({
  parentId,
  onDone,
  label = '创建节点'
}: {
  parentId: string | null;
  onDone: () => void;
  label?: string;
}) {
  const { api } = useAuth();
  return (
    <Button
      type="primary"
      onClick={() => {
        let name = '';
        Modal.confirm({
          title: label,
          content: <Input placeholder="节点名称" onChange={(event) => { name = event.target.value; }} />,
          onOk: async () => {
            if (!name.trim()) {
              throw new Error('请填写名称');
            }
            await api.post('/api/v1/asset-nodes/', { name: name.trim(), parent_id: parentId });
            onDone();
          }
        });
      }}
    >
      {label}
    </Button>
  );
}

function buildTree(nodes: AssetNode[]): DataNode[] {
  const children = new Map<string | null, AssetNode[]>();
  for (const node of nodes) {
    const key = node.parent_id;
    const list = children.get(key) ?? [];
    list.push(node);
    children.set(key, list);
  }
  const walk = (parentId: string | null): DataNode[] =>
    (children.get(parentId) ?? []).map((node) => ({
      key: node.id,
      title: node.name,
      children: walk(node.id)
    }));
  const roots = nodes.filter((node) => node.is_root);
  if (roots.length) {
    return roots.map((root) => ({
      key: root.id,
      title: root.name,
      children: walk(root.id)
    }));
  }
  return walk(null);
}
