import { Card, Typography } from 'antd';
import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useI18n } from '../../i18n';
import { QueryBlock } from '../QueryBlock';
import { useResource } from '../queries';
import type { AssetNode, ListResponse, TreeAsset } from '../types';
import { AssetTree } from './AssetTree';
import { CreateNodeButton } from './CreateNodeButton';
import { Inventory } from './Inventory';
import { NodeWorkspace } from './NodeWorkspace';

export function AssetManagePanel() {
  const { t } = useI18n();
  const [params, setParams] = useSearchParams();
  const [revision, setRevision] = useState(0);
  const nodesQuery = useResource<ListResponse<AssetNode>>('/api/v1/asset-nodes/', revision);
  const mapping = useResource<ListResponse<TreeAsset>>('/api/v1/asset-nodes/ungrouped-assets', revision);
  const [rightTab, setRightTab] = useState('assets');
  const [focusAssetId, setFocusAssetId] = useState<number | null>(null);
  const nodes = nodesQuery.data?.items ?? [];
  const node = nodes.find(n => n.id === params.get('node')) ?? nodes.find(n => n.is_root);
  const reload = () => setRevision(v => v + 1);
  const inventory = { nodes, node, revision, reload, action: params.get('action') ?? undefined,
    assetId: params.get('assetId')?.match(/^\d+$/)?.[0],
    change: (action?: string, id?: number) => {
      const next = new URLSearchParams(params);
      if (action) next.set('action', action);
      else next.delete('action');
      if (id) next.set('assetId', String(id));
      else next.delete('assetId');
      setParams(next, { replace: true });
    } };
  return <div className="jg-asset-layout">
    <Card className="jg-asset-tree" title={t('console.assets.tree')}>
      <QueryBlock query={nodesQuery}>
        {nodes.length ? <AssetTree manage nodes={nodes} assets={mapping.data?.items ?? []} value={node?.id ?? ''}
          onSelect={id => { setParams(id ? { node: id } : {}); setFocusAssetId(null); setRightTab('assets'); }} />
          : <CreateNodeButton parentId={null} onDone={reload} />}
      </QueryBlock>
    </Card>
    <Card>{node && !node.is_root ? <NodeWorkspace key={node.id} node={node} nodes={nodes}
      rightTab={rightTab} focusAssetId={focusAssetId} onTab={setRightTab} onFocusAsset={setFocusAssetId}
      onTreeChanged={reload} inventory={inventory} /> : <div className="jg-stack-md">
      {node && <div className="jg-w2-between"><Typography.Text type="secondary">{t('console.assets.root')}</Typography.Text>
        <CreateNodeButton parentId={node.id} onDone={reload} /></div>}
      <Inventory {...inventory} />
    </div>}</Card>
  </div>;
}
