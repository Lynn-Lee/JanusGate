import { Button, Select } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { useApiMessage } from '../pageUtils';
import type { AssetNode, ConnectImpact, TreeAsset } from '../types';
import { Inventory, type InventoryProps } from './Inventory';
import { impactCopy } from './treeUtils';

export function DirectAssetsTab({ node, inventory, onWhoCanConnect }: {
  node: AssetNode; inventory: InventoryProps; onWhoCanConnect: (id: number) => void
}) {
  const { confirm, confirmLocal } = useConfirm();
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const notify = useApiMessage();
  const onReload = inventory.reload;

  const hang = async () => {
    const picker = await api.get<{ items: TreeAsset[] }>('/api/v1/asset-nodes/ungrouped-assets');
    const options = picker.items
      .filter((item) => item.node_id !== node.id)
      .map((item) => ({ value: item.id, label: locale === 'en-US' ? item.name : `${item.name}（${item.location_label}）` }));
    let assetId = options[0]?.value as number | undefined;
    void confirm({
      title: t('console.assets.assign'),
      description: (
        <Select
          className="jg-w2-wide"
          defaultValue={assetId}
          options={options}
          onChange={(value) => {
            assetId = value;
          }}
        />
      ),
      onConfirm: async () => {
        if (assetId == null) {
          return;
        }
        const impact = await api.get<ConnectImpact>(
          `/api/v1/asset-nodes/${node.id}/hang-impact?asset_id=${assetId}`
        );
        void confirm({
          title: t('console.assets.confirmAssign'),
          description: <pre className="jg-impact-preview">{impactCopy(impact, t)}</pre>,
          onConfirm: async () => {
            await api.post(`/api/v1/asset-nodes/${node.id}/assets`, { asset_id: assetId });
            onReload();
          }
        });
      }
    });
  };

  const ungroup = async (assetId: number) => {
    const impact = await api.get<ConnectImpact>(
      `/api/v1/asset-nodes/ungroup-impact?asset_id=${assetId}`
    );
    void confirmLocal({
      title: t('common.actions.remove'), impacts: [String(assetId)],
      description: <pre className="jg-impact-preview">{impactCopy(impact, t)}</pre>,
      onConfirm: async () => {
        await api.post('/api/v1/asset-nodes/ungroup', { asset_id: assetId });
        onReload();
      }
    });
  };

  return <div className="jg-stack-sm">
    <div><Button onClick={() => void hang().catch(notify.error)}>{t('console.assets.assign')}</Button></div>
    <Inventory {...inventory} onWhoCanConnect={onWhoCanConnect} onUngroup={id => void ungroup(id).catch(notify.error)} />
  </div>;
}
