import { Button, Input, Modal, Select, Space, Tabs, Typography } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { getErrorMessage, useApiData, useApiMessage } from '../pageUtils';
import type { AssetGrant, AssetNode, ConnectImpact, TreeAsset } from '../types';
import { impactCopy } from './treeUtils';
import { CreateNodeButton } from './CreateNodeButton';
import { DirectAssetsTab } from './DirectAssetsTab';
import { WhoCanConnectTab } from './WhoCanConnectTab';

export function NodeWorkspace({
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