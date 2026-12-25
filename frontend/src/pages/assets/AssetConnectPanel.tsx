import { DetailDrawer, Overlay } from '../../ui/Overlay';
import { AppstoreOutlined, ApartmentOutlined, ReloadOutlined, TableOutlined } from '@ant-design/icons';
import { Button, Card, Input, Pagination, Segmented, Select, Switch, Tag, Tooltip } from 'antd';
import { useState } from 'react';
import { useUrlFilters } from '../../hooks/useUrlFilters';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataState, DataTable, EntityRef, RowActions, StatusBadge } from '../../ui';
import { assetPage } from './assetQueries';
import { QueryBlock } from '../QueryBlock';
import { useAccess, useResource } from '../queries';
import type { Asset, AssetNode, JitGrant, ListResponse, Platform } from '../types';
import { useAssetActions } from './assetActions';
import { AssetCard, Labels, Star, type Label } from './AssetCard';
import { AssetTree } from './AssetTree';
import { ConnectDrawer } from './ConnectDrawer';
import { connectProtocolsForAsset, connectProtocolsForPlatform } from './connectProtocols';

export function AssetConnectPanel() {
  const { t } = useI18n();
  const { menu, can } = useAccess();
  const { params, update, page: current } = useUrlFilters({ favorite: ['1', 'true'], view: ['card', 'table', 'list'] });
  const set = (key: string, value?: string) => {
    update({ ...(key === 'page' || key === 'view' ? {} : { page: 1 }), [key]: value });
  };
  const mobile = useMedia('(max-width: 767px)');
  const stackAddress = useMedia('(max-width: 1399px)');
  const [drawer, setDrawer] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem('jg.workspace.assetTreeCollapsed') === 'true');
  const collapse = (value: boolean) => {
    setCollapsed(value);
    localStorage.setItem('jg.workspace.assetTreeCollapsed', String(value));
  };
  const cards = (params.get('view') ?? localStorage.getItem('jg.workspace.assetsView')) === 'card';
  const favorites = params.has('favorite');
  const term = params.get('q') ?? '';
  const node = params.get('node') ?? '';
  const protocol = params.get('protocol') || undefined;
  const label = params.get('label') || undefined;
  const [version, setVersion] = useState(0);
  const reload = () => setVersion(v => v + 1);
  const platforms = useResource<Platform[]>('/api/v1/assets/platforms', version);
  const labels = useResource<ListResponse<Label>>('/api/v1/governance/labels/', version);
  const nodes = useResource<ListResponse<AssetNode>>('/api/v1/asset-nodes/', version);
  const counts = useResource<Record<string, number>>('/api/v1/assets/node-counts', version);
  const grants = useResource<ListResponse<JitGrant>>(cards && menu('workflows') && '/api/v1/workflows/grants/active', version);
  const actions = useAssetActions(reload);
  const platform = new Map(platforms.data?.map(p => [p.id, p]));
  const folders = nodes.data?.items ?? [];
  const isRoot = folders.some(n => n.id === node && n.is_root);
  const tags = (a: Asset) => (labels.data?.items ?? []).filter(l => l.asset_ids.includes(a.id));
  const protocols = (a: Asset) => connectProtocolsForAsset(a, platform.get(a.platform_id));
  const pageSize = 25;
  const filtersQuery = new URLSearchParams();
  if (favorites) filtersQuery.set('favorite', 'true');
  filtersQuery.set('limit', String(pageSize));
  filtersQuery.set('offset', String((current - 1) * pageSize));
  if (term.trim()) filtersQuery.set('q', term.trim());
  if (protocol) filtersQuery.set('protocol', protocol);
  if (node === 'ungrouped') filtersQuery.set('ungrouped', 'true');
  else if (node && !isRoot) filtersQuery.set('subtree', node);
  if (label && labels.failure?.status !== 403) filtersQuery.set('label_id', label);
  const query = useResource<ListResponse<Asset> | Asset[]>('/api/v1/assets/?' + filtersQuery, version);
  const { items: rows, total } = assetPage(query.data ?? []);
  const methods = new Set([...(platforms.data ?? []).flatMap(connectProtocolsForPlatform), ...rows.flatMap(protocols)]);
  const pagination = { current, pageSize, total, showSizeChanger: false, hideOnSinglePage: true,
    onChange: (n: number) => set('page', n > 1 ? String(n) : '') };
  const tree = <QueryBlock query={nodes.error || nodes.loading ? nodes : counts} rows={6}>
    <AssetTree nodes={folders} nodeCounts={counts.data ?? {}} value={node}
      onSelect={v => { set('node', v); setDrawer(false); }} onCollapse={mobile ? undefined : () => collapse(true)} />
  </QueryBlock>;
  const filters = <>
    {(mobile || collapsed) && <Button icon={<ApartmentOutlined />} aria-label={t('workspace.assets.toggleTree')}
      onClick={() => mobile ? setDrawer(true) : collapse(false)}>{t('workspace.assets.toggleTree')}</Button>}
    <Input.Search value={term} placeholder={t('common.actions.search')} aria-label={t('common.actions.search')}
      allowClear onChange={e => set('q', e.target.value)} />
    <Select allowClear aria-label={t('workspace.assets.filterProtocol')} placeholder={t('workspace.assets.filterProtocol')}
      value={protocol} onChange={v => set('protocol', v)} options={[...methods].map(value => ({ value, label: value.toUpperCase() }))} />
    {!!labels.data?.items.length && <Select allowClear aria-label={t('workspace.assets.filterLabel')} placeholder={t('workspace.assets.filterLabel')}
      value={label} onChange={v => set('label', v)} options={labels.data.items.map(l => ({ value: String(l.id),
        label: <span><span className="jg-w2-dot" style={/* jg-dynamic-style */ { backgroundColor: l.color }} />{l.name}</span> }))} />}
    <Switch aria-label={t('workspace.assets.favorites')} checked={favorites} onChange={v => set('favorite', v ? '1' : '')} />
    {t('workspace.assets.favorites')}
  </>;
  const views = <Segmented name="asset-view" value={cards ? 'card' : 'table'} onChange={v => {
    localStorage.setItem('jg.workspace.assetsView', v); set('view', v);
  }} options={[{ value: 'table', icon: <TableOutlined aria-label={t('workspace.assets.viewTable')} /> },
    { value: 'card', icon: <AppstoreOutlined aria-label={t('workspace.assets.viewCard')} /> }]} />;
  const unfiltered = !favorites && !term && !node && !label && !protocol;
  const noAccess = !total && (unfiltered || (counts.data && !Object.values(counts.data).some(n => n > 0)));
  const empty = noAccess ? { title: t('workspace.assets.none'), description: t('workspace.assets.contact') }
    : { ...(favorites && !total ? { title: t('workspace.assets.noFavorites'), description: t('workspace.assets.star') }
      : { title: t('workspace.assets.noMatch') }), action: <Button onClick={() => update({ q: '', node: '', label: '', protocol: '', favorite: '', page: 1 })}>{t('common.actions.reset')}</Button> };
  return <div className="jg-connect-layout">
    <DetailDrawer open={mobile && drawer} onClose={() => setDrawer(false)} placement="left" title={t('workspace.assets.toggleTree')}
      width={280}>{tree}</DetailDrawer>
    {!mobile && !collapsed && <aside className="jg-asset-connect-tree">{tree}</aside>}
    <Card>
      {labels.error && labels.failure?.status !== 403 && <DataState variant="error" message={labels.error} requestId={labels.requestId} onRetry={labels.reload} />}
      {platforms.error && <DataState variant="error" message={platforms.error} requestId={platforms.requestId} onRetry={platforms.reload} />}
      {cards ? <>
        <div className="jg-row jg-table-tools">{filters}<Button aria-label={t('common.actions.refresh')} icon={<ReloadOutlined />} onClick={reload} />{views}</div>
        <QueryBlock query={query} layout="card">{rows.length ? <div className="jg-asset-grid">
          {rows.map(a => <AssetCard activeGrants={grants.data?.items} key={a.id} asset={a} platform={platform.get(a.platform_id)} actions={actions} labels={tags(a)} />)}
        </div> : <DataState variant="empty" {...empty} />}</QueryBlock>
        <Pagination {...pagination} />
      </> : <DataTable rowKey="id" dataSource={rows} filters={filters} toolbarExtra={views} empty={empty}
        className="jg-asset-table" tableLayout="fixed" scroll={{ x: mobile ? '100%' : 570 }}
        pagination={pagination} loading={query.loading} error={query.error} errorRequestId={query.requestId} onRefresh={reload}
        columns={[
          { priority: 'essential', key: 'star', width: 48, render: (_, a) => <Star asset={a} actions={actions} /> },
          { priority: 'essential', title: t('workspace.assets.name'), render: (_, a) => <>
            <Tooltip title={a.description}><span><EntityRef kind="asset" id={a.id} name={a.name} copyable={!stackAddress} /></span></Tooltip>
            {stackAddress && <div className="jg-mono">{a.address}:{a.port}</div>}
            {mobile && <>
              <div>{platform.get(a.platform_id)?.name} {protocols(a).map(p => <Tag key={p}>{p.toUpperCase()}</Tag>)}</div>
              <Labels items={tags(a)} /> <StatusBadge domain="account" status={a.is_active} />
            </>}
          </> },
          { title: t('workspace.assets.address'), hidden: stackAddress, width: 122, render: (_, a) => <span className="jg-mono">{a.address}:{a.port}</span> },
          { title: t('workspace.assets.platform'), hidden: mobile, width: '19%', render: (_, a) => <div className="jg-row">
            <span>{platform.get(a.platform_id)?.name ?? t('workspace.assets.platformId', { id: a.platform_id })}</span>
            {protocols(a).map(p => <Tag key={p}>{p.toUpperCase()}</Tag>)}</div> },
          { priority: 'secondary', title: t('workspace.assets.labels'), hidden: mobile, width: '13%', render: (_, a) => <Labels items={tags(a)} /> },
          { priority: 'essential', title: t('common.table.status'), hidden: mobile, width: 96, render: (_, a) => <StatusBadge domain="account" status={a.is_active} /> },
          { priority: 'essential', title: t('common.table.action'), width: 80, render: (_, a) => menu('workflows') || can('sessions:connect')
            ? <RowActions actions={[{ label: t('workspace.assets.connect'), disabled: !a.is_active,
              onClick: () => actions.open(a, platform.get(a.platform_id)) }]} /> : t('workspace.assets.permission') }
        ]} />}
    </Card>
    <Overlay value={actions.selection}>{selection => <ConnectDrawer key={selection.asset.id + ':' + (selection.initialReady?.id || selection.initialError?.code || 'manual')} {...selection} onClose={actions.close} />}</Overlay>
  </div>;
}
