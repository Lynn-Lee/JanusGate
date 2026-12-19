import { useState } from 'react';
import { Button, Segmented, Space, Typography } from 'antd';
import { Link } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { AssetConnectPanel } from './assets/AssetConnectPanel';
import { AssetManagePanel } from './assets/AssetManagePanel';

// 兼容既有引用：协议辅助函数拆到 assets/connectProtocols，导出契约保持在 AssetsPage。
export {
  WIRED_CONNECT_PROTOCOLS,
  isWiredConnectProtocol,
  connectProtocolsForPlatform,
  connectProtocolsForAsset,
  k8sConnectBlockedCopy
} from './assets/connectProtocols';

type Surface = 'manage' | 'connect';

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
              aria-label="资产视图切换"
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