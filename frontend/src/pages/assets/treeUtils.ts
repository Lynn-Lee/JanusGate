import type { DataNode } from 'antd/es/tree';
import type { AssetNode, ConnectImpact } from '../types';

export function impactCopy(impact: ConnectImpact): string {
  if (!impact.lost.length) {
    return '没有人会因此失去连接。';
  }
  return impact.lost
    .map((row) => `${row.subject_id} 将无法连接 ${row.asset_name}`)
    .join('\n');
}

export function buildTree(nodes: AssetNode[]): DataNode[] {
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