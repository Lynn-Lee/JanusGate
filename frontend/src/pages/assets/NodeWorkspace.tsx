import { useI18n } from '../../i18n';
import { useConfirm } from '../../hooks/useConfirm';
import { Button, Input, Select, Space, Tabs, Typography } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { useApiData } from '../pageUtils';
import type { AssetGrant, AssetNode, ConnectImpact } from '../types';
import { impactCopy } from './treeUtils';
import { CreateNodeButton } from './CreateNodeButton';
import type { InventoryProps } from './Inventory';
import { DirectAssetsTab } from './DirectAssetsTab';
import { WhoCanConnectTab } from './WhoCanConnectTab';

export function NodeWorkspace({
  node,
  inventory,
  nodes,
  rightTab,
  focusAssetId,
  onTab,
  onFocusAsset,
  onTreeChanged
}: {
  node: AssetNode;
  inventory: InventoryProps;
  nodes: AssetNode[];
  rightTab: string;
  focusAssetId: number | null;
  onTab: (tab: string) => void;
  onFocusAsset: (id: number | null) => void;
  onTreeChanged: () => void;
}) {
  const { confirm, confirmAudited } = useConfirm();
  const { t } = useI18n();
  const { api } = useAuth();
  const grantsPath =
    focusAssetId != null
      ? `/api/v1/asset-permissions/by-asset/${focusAssetId}`
      : `/api/v1/asset-nodes/${node.id}/permissions`;
  const grants = useApiData(() => api.get<{ items: AssetGrant[] }>(grantsPath), [grantsPath]);

  const rename = () => {
    let name = node.name;
    void confirm({
      title: t('console.assets.rename'),
      description: <Input defaultValue={node.name} onChange={(event) => { name = event.target.value; }} />,
      onConfirm: async () => {
        if (!name.trim()) throw new Error(t('console.assets.nameRequired'));
        await api.patch(`/api/v1/asset-nodes/${node.id}`, { name: name.trim() });
        onTreeChanged();
      }
    });
  };

  const moveTo = () => {
    const options = nodes
      .filter((item) => item.id !== node.id && !item.ancestor_ids.includes(node.id))
      .map((item) => ({ value: item.id, label: item.name }));
    let parentId = options[0]?.value as string | undefined;
    void confirm({
      title: t('console.assets.move'),
      description: (
        <Select
          className="jg-w2-wide"
          defaultValue={parentId}
          options={options}
          onChange={(value) => {
            parentId = value;
          }}
        />
      ),
      onConfirm: async () => {
        if (!parentId) {
          return;
        }
        const impact = await api.get<ConnectImpact>(
          `/api/v1/asset-nodes/${node.id}/move-impact?parent_id=${encodeURIComponent(parentId)}`
        );
        void confirmAudited({
          title: t('console.assets.confirmMove'),
          description: <pre className="jg-impact-preview">{impactCopy(impact, t)}</pre>,
          onConfirm: async ({ reason }) => {
            await api.post(`/api/v1/asset-nodes/${node.id}/move`, { parent_id: parentId }, reason);
            onTreeChanged();
          }
        });
      }
    });
  };

  const removeNode = () => confirmAudited({
    title: t('console.assets.delete'), severity: 'critical', requireMatchText: node.name,
    description: t('console.assets.deleteImpactNode', { name: node.name }), okText: t('common.actions.delete'),
    onConfirm: async ({ reason }) => {
      await api.delete(`/api/v1/asset-nodes/${node.id}`, reason);
      onTreeChanged();
    }
  });

  return (
    <Space direction="vertical" size={16} className="jg-w2-wide">
      <Space wrap>
        <Typography.Title level={4} className="jg-node-title">
          {node.name}
        </Typography.Title>
        <CreateNodeButton parentId={node.id} onDone={onTreeChanged} label={t('console.assets.child')} />
        <Button onClick={rename}>{t('console.assets.rename')}</Button>
        <Button onClick={moveTo}>{t('console.assets.move')}</Button>
        <Button danger onClick={() => void removeNode()}>
          {t('common.actions.delete')}
        </Button>
      </Space>
      <Tabs
        activeKey={inventory.action || inventory.assetId ? 'assets' : rightTab}
        onChange={(key) => {
          if (key === 'assets') {
            onFocusAsset(null);
          }
          onTab(key);
        }}
        items={[
          {
            key: 'assets',
            label: t('console.assets.direct'),
            children: (
              <DirectAssetsTab
                node={node}
                inventory={inventory}
                onWhoCanConnect={(assetId) => {
                  onFocusAsset(assetId);
                  onTab('grants');
                }}
              />
            )
          },
          {
            key: 'grants',
            label: t('console.assets.access'),
            children: (
              <WhoCanConnectTab
                node={node}
                assetId={focusAssetId}
                items={grants.data?.items ?? []}
                loading={grants.loading}
                error={grants.error}
                requestId={grants.requestId}
                onReload={grants.reload}
              />
            )
          }
        ]}
      />
    </Space>
  );
}
