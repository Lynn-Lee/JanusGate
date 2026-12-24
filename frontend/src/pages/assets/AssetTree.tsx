import { MenuFoldOutlined } from '@ant-design/icons';
import { Button, Input, Tree } from 'antd';
import { useState, type Key } from 'react';
import { useI18n } from '../../i18n';
import { useAuth } from '../../auth/AuthContext';
import type { AssetNode, TreeAsset } from '../types';
import { buildTree } from './treeUtils';

export function AssetTree({ nodes, assets, nodeCounts, value, onSelect, onCollapse, manage }: {
  nodes: AssetNode[]; assets?: Pick<TreeAsset, 'node_id'>[]; nodeCounts?: Record<string, number>; value: string;
  onSelect: (key: string) => void; onCollapse?: () => void; manage?: boolean
}) {
  const { t } = useI18n();
  const [search, setSearch] = useState('');
  const { user } = useAuth();
  const storageKey = ['jg', manage ? 'console' : 'workspace', 'expandedFolders', user?.tenant_id, user?.id].join('.');
  const [expanded, setExpanded] = useState<Key[] | undefined>(() => {
    const saved = localStorage.getItem(storageKey);
    if (!saved) return undefined;
    try {
      const keys = JSON.parse(saved);
      return Array.isArray(keys) ? keys.filter(key => typeof key === 'string') : undefined;
    } catch { return undefined; }
  });
  const root = nodes.find(n => n.is_root);
  const matches = nodes.filter(n => n.name.toLowerCase().includes(search.toLowerCase()));
  const visible = new Set(matches.flatMap(n => [n.id, ...n.ancestor_ids]));
  const counts = new Map<string, number>();
  const index = new Map(nodes.map(n => [n.id, n]));
  const direct = new Map(Object.entries(nodeCounts ?? {}).filter(([, n]) => typeof n === 'number'));
  for (const row of assets ?? []) {
    const key = row.node_id || 'ungrouped';
    direct.set(key, (direct.get(key) ?? 0) + 1);
  }
  let totalAssets = 0;
  for (const [node_id, count] of direct) {
    totalAssets += count;
    const keys = node_id ? [node_id, ...(manage ? [] : index.get(node_id)?.ancestor_ids ?? [])] : ['ungrouped'];
    for (const key of keys) counts.set(key, (counts.get(key) ?? 0) + count);
  }
  const badge = (total: number) => <span className="jg-w2-count jg-tabular">{total}</span>;
  return <div className="jg-stack-sm">
    <div className="jg-row jg-folder-search">
      <Input size="small" allowClear placeholder={t('workspace.assets.treeSearch')} aria-label={t('workspace.assets.treeSearch')}
        value={search} onChange={e => setSearch(e.target.value)} />
      {onCollapse && <Button type="text" size="small" icon={<MenuFoldOutlined />}
        aria-label={t('workspace.assets.toggleTree')} onClick={onCollapse} />}
    </div>
    {!manage && <>
      <Button type="text" aria-pressed={!value} onClick={() => onSelect('')}>{t('workspace.assets.allAssets')} {badge(totalAssets)}</Button>
      <Button type="text" aria-pressed={value === 'ungrouped'} onClick={() => onSelect('ungrouped')}>
        {t('workspace.assets.ungrouped')} {badge(counts.get('ungrouped') ?? 0)}</Button>
    </>}
    <Tree blockNode expandedKeys={search ? [...visible] : expanded ?? (root ? [root.id] : [])}
      onExpand={keys => { setExpanded(keys); localStorage.setItem(storageKey, JSON.stringify(keys)); }}
      selectedKeys={[value]} treeData={buildTree(nodes.filter(n => visible.has(n.id)))}
      titleRender={item => <span className="jg-w2-between"><span>{String(item.title)}</span>
        {badge(item.key === root?.id ? totalAssets : counts.get(String(item.key)) ?? 0)}</span>}
      onSelect={keys => onSelect(String(keys[0] ?? ''))} />
  </div>;
}
