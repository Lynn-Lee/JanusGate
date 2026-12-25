import { PlusOutlined } from '@ant-design/icons';
import { Button } from 'antd';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useAuth } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { PageHeader } from '../ui';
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

export function AssetsPage({ manage = false }: { manage?: boolean }) {
  const { t } = useI18n();
  const { user } = useAuth();
  const navigate = useNavigate();
  const grants = useLocation().pathname === '/console/grants';
  const [params, setParams] = useSearchParams();
  return (
    <section className="jg-page">
      <PageHeader title={t(grants ? 'nav.menu.grants' : manage ? 'nav.menu.manage' : 'nav.menu.assets')}
        subtitle={t(manage ? 'console.assets.subtitle' : 'workspace.assets.subtitle')}
        actions={manage ? <Button type="primary" icon={<PlusOutlined />} onClick={() => {
          const next = new URLSearchParams(params);
          next.set('action', 'create');
          next.delete('assetId');
          setParams(next);
        }}>{t('console.assets.create')}</Button> : user?.menu_permissions?.includes('workflows') &&
          <Button type="primary" onClick={() => navigate('/workspace/requests')}>{t('workspace.assets.request')}</Button>} />
      {manage ? <AssetManagePanel /> : <AssetConnectPanel />}
    </section>
  );
}
