import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { DataTable, StatusBadge } from '../../ui';
import { useState, type MouseEvent } from 'react';
import { StarFilled, StarOutlined } from '@ant-design/icons';
import {
  Alert,
  Button,
  Card,
  Form,
  Input,
  Modal,
  Radio,
  Select,
  Space,
  Switch,
  Tooltip
} from 'antd';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import type { ApiError } from '../../api/client';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';
import type { Asset, Platform } from '../types';
import {
  connectProtocolsForAsset,
  isK8sProtocol,
  isWiredConnectProtocol,
  k8sConnectBlockedCopy
} from './connectProtocols';

type K8sPodItem = { name: string; containers: string[] };
type K8sPodList = { namespace: string; items: K8sPodItem[]; total: number };

export function AssetConnectPanel() {
  const { confirm } = useConfirm();
  const { api, user } = useAuth();
  const { t } = useI18n();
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
  const showFavoriteEmpty = onlyFavorites && catalogRows.length > 0;
  const failed = assets.error ? assets : onlyFavorites ? favorites : assets;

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
    navigate('/workspace/requests', {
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
                onClick={() => void confirm({
                  title: '申请资产登录复核', description: assetLoginReview.assetId,
                  reasonMode: 'required',
                  onConfirm: async ({ reason }) => {
                    setAssetApplyLoading(true);
                    try {
                      await api.post('/api/v1/workflows/asset-login-reviews', {
                        asset_id: assetLoginReview.assetId,
                        account_id: assetLoginReview.accountId,
                        protocol: assetLoginReview.protocol,
                        action: 'asset_login.review',
                        reason,
                        requested_ttl_seconds: 28800,
                        metadata: {}
                      });
                      setConnectError('资产登录待复核');
                    } finally {
                      setAssetApplyLoading(false);
                    }
                  }
                })}
              >
                申请资产登录复核
              </Button>
            ) : undefined
          }
        />
      ) : null}
      <DataTable
        rowKey="id"
        dataSource={rows}
        filters={<>
          <span>{t('workspace.assets.favorites')}</span>
          <Switch aria-label={t('workspace.assets.favorites')} checked={onlyFavorites} onChange={setOnlyFavorites} />
        </>}
        empty={showFavoriteEmpty
          ? { title: t('workspace.assets.noFavorites'), description: t('workspace.assets.star') }
          : { title: t('workspace.assets.none'), description: t('workspace.assets.contact') }}
        loading={assets.loading || (onlyFavorites && favorites.loading)}
        error={failed.error}
        errorRequestId={failed.requestId}
        onRefresh={() => { assets.reload(); if (onlyFavorites) favorites.reload(); }}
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
              const label = t(favorited ? 'workspace.assets.unfavorite' : 'workspace.assets.favorite');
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
                          aria-hidden
                          className="asset-favorite-star asset-favorite-star--filled"
                          style={{ color: 'var(--jg-warning-dot)' }}
                        />
                      ) : (
                        <StarOutlined
                          aria-hidden
                          className="asset-favorite-star asset-favorite-star--empty"
                          style={{ color: 'var(--jg-text-tertiary)' }}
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
          { title: t('workspace.assets.name'), dataIndex: 'name' },
          { title: t('workspace.assets.address'), dataIndex: 'address' },
          {
            title: t('workspace.assets.platform'),
            dataIndex: 'platform_id',
            render: (id: number) => platformMap.get(id)?.name ?? `平台 #${id}`
          },
          { title: t('workspace.assets.port'), dataIndex: 'port' },
          {
            title: t('common.table.status'),
            dataIndex: 'is_active',
            render: (active: boolean) => (
              <StatusBadge domain="account" status={active} />
            )
          },
          {
            title: t('common.table.action'), fixed: 'right',
            render: (_: unknown, record: Asset) => {
              if (!user?.menu_permissions?.includes('workflows')) return t('workspace.assets.permission');
              const protocols = connectProtocolsForAsset(record, platformMap.get(record.platform_id));
              return (
                <Space>
                  {protocols.map((protocol) => {
                    const label = t('workspace.assets.connect') + (protocols.length > 1 ? ' ' + protocol : '');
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
                        to="/workspace/requests"
                        state={{
                          assetId: String(record.id),
                          accountId: record.username || 'default',
                          protocol
                        }}
                      >
                        {label}
                      </Link>
                    );
                  })}
                </Space>
              );
            }
          }
        ]}
      />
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
