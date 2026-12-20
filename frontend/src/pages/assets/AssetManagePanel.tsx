import { Card, Empty, Space, Tree, Typography } from 'antd';
import { useMemo, useState } from 'react';
import { useAuth } from '../../auth/AuthContext';
import { ErrorState, LoadingState } from '../../components/StatusView';
import { useApiData } from '../pageUtils';
import type { AssetNode } from '../types';
import { buildTree } from './treeUtils';
import { CreateNodeButton } from './CreateNodeButton';
import { NodeWorkspace } from './NodeWorkspace';

export function AssetManagePanel() {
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
        {nodesQuery.error ? <ErrorState message={nodesQuery.error} requestId={nodesQuery.requestId} onRetry={nodesQuery.reload} /> : null}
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
