import { DetailDrawer, Overlay } from '../../ui/Overlay';
import { AppstoreOutlined, ApartmentOutlined, ReloadOutlined, TableOutlined } from '@ant-design/icons';
import { Button, Card, Input, Segmented, Select, Switch, Tag, Tooltip } from 'antd';
import { useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataState, DataTable, EntityRef, RowActions, StatusBadge } from '../../ui';
import { useApiData } from '../pageUtils';
import { QueryBlock } from '../QueryBlock';
import { useAccess, useResource } from '../queries';
import type { Asset, AssetNode, ListResponse, Platform, TreeAsset } from '../types';
import { useAssetActions } from './assetActions';
import { AssetCard, Labels, Star, type Label } from './AssetCard';
import { AssetTree } from './AssetTree';
import { ConnectDrawer } from './ConnectDrawer';
import { connectProtocolsForAsset } from './connectProtocols';

export function AssetConnectPanel() {
  const { t } = useI18n();
  const { api } = useAuth();
  const { menu, can } = useAccess();
  const [params, setParams] = useSearchParams();
  const set = (key: string, value?: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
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
  const favorites = params.get('favorite') === '1';
  const term = params.get('q') ?? '';
  const node = params.get('node') ?? '';
  const protocol = params.get('protocol') || undefined;
  const label = params.get('label') || undefined;
  const [version, setVersion] = useState(0);
  const reload = () => setVersion(v => v + 1);
  const loadAssets = async (only: boolean) => {
    const rows: Asset[] = [];
    for (;;) {
      const page = await api.get<Asset[]>('/api/v1/assets/?' + (only ? 'favorite=true&' : '') + 'skip=' + rows.length + '&limit=200');
      rows.push(...page);
      if (page.length < 200) return rows;
    }
  };
  const assets = useApiData(() => loadAssets(false), [version]);
  const starred = useApiData(() => favorites ? loadAssets(true) : Promise.resolve([]), [favorites, version]);
  const platforms = useResource<Platform[]>('/api/v1/assets/platforms', version);
  const labels = useResource<ListResponse<Label>>('/api/v1/governance/labels/', version);
  const nodes = useResource<ListResponse<AssetNode>>('/api/v1/asset-nodes/', version);
  const mapping = useResource<ListResponse<TreeAsset>>('/api/v1/asset-nodes/ungrouped-assets', version);
  const actions = useAssetActions(reload);
  const platform = new Map(platforms.data?.map(p => [p.id, p]));
  const folders = nodes.data?.items ?? [];
  const locations = new Map(mapping.data?.items.map(a => [a.id, a.node_id]));
  const descendants = new Set(folders.filter(n => n.id === node || n.ancestor_ids.includes(node)).map(n => n.id));
  const isRoot = folders.some(n => n.id === node && n.is_root);
  const tags = (a: Asset) => (labels.data?.items ?? []).filter(l => l.asset_ids.includes(a.id));
  const protocols = (a: Asset) => connectProtocolsForAsset(a, platform.get(a.platform_id));
  const all = assets.data ?? [];
  const rows = ((favorites ? starred : assets).data ?? []).filter(a => {
    const folder = locations.get(a.id);
    return (!favorites || actions.favorite(a)) && (!protocol || protocols(a).includes(protocol))
      && (!node || isRoot || (node === 'ungrouped' ? !folder : descendants.has(folder ?? '')))
      && (!label || labels.failure?.status === 403 || tags(a).some(l => String(l.id) === label))
      && [a.name, a.address, a.description].some(s => s.toLowerCase().includes(term.trim().toLowerCase()));
  });
  const tree = <QueryBlock query={nodes.error || nodes.loading ? nodes : mapping} rows={6}>
    <AssetTree nodes={folders} assets={all.map(a => ({ node_id: locations.get(a.id) ?? null }))} value={node}
      onSelect={v => { set('node', v); setDrawer(false); }} onCollapse={mobile ? undefined : () => collapse(true)} />
  </QueryBlock>;
  const filters = <>
    {(mobile || collapsed) && <Button icon={<ApartmentOutlined />} aria-label={t('workspace.assets.toggleTree')}
      onClick={() => mobile ? setDrawer(true) : collapse(false)}>{t('workspace.assets.toggleTree')}</Button>}
    <Input.Search value={term} placeholder={t('common.actions.search')} aria-label={t('common.actions.search')}
      allowClear onChange={e => set('q', e.target.value)} />
    <Select allowClear aria-label={t('workspace.assets.filterProtocol')} placeholder={t('workspace.assets.filterProtocol')}
      value={protocol} onChange={v => set('protocol', v)} options={[...new Set(all.flatMap(protocols))].map(value => ({ value, label: value.toUpperCase() }))} />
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
  const empty = !all.length ? { title: t('workspace.assets.none'), description: t('workspace.assets.contact') }
    : { ...(favorites && !starred.data?.length ? { title: t('workspace.assets.noFavorites'), description: t('workspace.assets.star') }
      : { title: t('workspace.assets.noMatch') }), action: <Button onClick={() => setParams({})}>{t('common.actions.reset')}</Button> };
  const query = assets.error || !favorites ? assets : starred;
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
          {rows.map(a => <AssetCard key={a.id} asset={a} platform={platform.get(a.platform_id)} actions={actions} labels={tags(a)} />)}
        </div> : <DataState variant="empty" {...empty} />}</QueryBlock>
      </> : <DataTable rowKey="id" dataSource={rows} filters={filters} toolbarExtra={views} empty={empty}
        className="jg-asset-table" tableLayout="fixed" scroll={{ x: mobile ? '100%' : 570 }}
        loading={assets.loading || (favorites && starred.loading)} error={query.error} errorRequestId={query.requestId} onRefresh={reload}
        columns={[
          { key: 'star', width: 48, render: (_, a) => <Star asset={a} actions={actions} /> },
          { title: t('workspace.assets.name'), render: (_, a) => <>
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
          { title: t('workspace.assets.labels'), hidden: mobile, width: '13%', render: (_, a) => <Labels items={tags(a)} /> },
          { title: t('common.table.status'), hidden: mobile, width: 96, render: (_, a) => <StatusBadge domain="account" status={a.is_active} /> },
          { title: t('common.table.action'), width: 80, render: (_, a) => menu('workflows') || can('sessions:connect')
            ? <RowActions actions={[{ label: t('workspace.assets.connect'), disabled: !a.is_active,
              onClick: () => actions.open(a, platform.get(a.platform_id)) }]} /> : t('workspace.assets.permission') }
        ]} />}
    </Card>
    <Overlay value={actions.selection}>{selection => <ConnectDrawer {...selection} onClose={actions.close} />}</Overlay>
  </div>;
}
