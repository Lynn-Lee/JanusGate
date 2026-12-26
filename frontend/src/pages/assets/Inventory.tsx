import { Overlay, DetailDrawer } from '../../ui';
import { useBatchActions } from '../../hooks/useBatchActions';
import { Alert, Button, Descriptions, Select, Tabs, Tag, Tooltip } from 'antd';
import { useState } from 'react';
import { MoveAssetModal } from './MoveAssetModal';
import { useUrlFilters } from '../../hooks/useUrlFilters';
import { Link } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { useMedia } from '../../theme/Preferences';
import { DataTable, EntityRef, RowActions, StatusBadge, TimeText } from '../../ui';
import { useAssetTypes } from '../console/assetTypes';
import { QueryBlock } from '../QueryBlock';
import { ConnectionDiagnosticsPanel } from './ConnectionDiagnosticsPanel';
import { tableState, useAccess, useResource } from '../queries';
import type { Account, Asset, AssetGrant, AssetNode, ListResponse, Platform, Zone } from '../types';
import { Labels, type Label } from './AssetCard';
import { AssetEditor } from './AssetEditor';

type InventoryAsset = Asset & { read_only?: boolean; node_id: string | null; platform: Platform | null; labels: Label[] };
export type InventoryProps = { nodes: AssetNode[]; node?: AssetNode; revision: number; reload: () => void;
  onWhoCanConnect?: (id: number) => void; onUngroup?: (id: number) => void;
  action?: string; assetId?: string; change: (action?: string, id?: number) => void };

function assetAddress(asset: Asset) {
  return <div className="jg-mono jg-asset-address" title={asset.address + ':' + asset.port}>
    <span className="jg-ellipsis">{asset.address}</span><span>:{asset.port}</span>
  </div>;
}

function Details({ item, edit, nodes, zones }: {
  item: InventoryAsset; edit: () => void; nodes: AssetNode[]; zones: Zone[]
}) {
  const { t } = useI18n();
  const { can, menu } = useAccess();
  const types = useAssetTypes();
  const grants = useResource<ListResponse<AssetGrant>>('/api/v1/asset-permissions/by-asset/' + item.id);
  const accounts = useResource<ListResponse<Account>>(can('accounts:read') && '/api/v1/accounts/');
  const [tab, setTab] = useState('basic');
  const allowed = can('assets:test');
  return <Tabs activeKey={tab} onChange={setTab} items={[
    { key: 'basic', label: t('console.assets.basic'), children: <div className="jg-stack-md">
      <Descriptions column={1} bordered size="small" items={[
        { label: t('common.table.asset'), children: <EntityRef kind="asset" id={item.id} name={item.name} showId /> },
        { label: t('workspace.assets.address'), children: <span className="jg-mono">{item.address}:{item.port}</span> },
        { label: t('common.table.username'), children: item.username },
        { label: t('console.assets.fieldType'), children: types.find(o => o.value === item.asset_type)?.label ?? '—' },
        { label: t('workspace.assets.platform'), children: <EntityRef kind="platform" id={item.platform_id} name={item.platform?.name} /> },
        { label: t('common.table.protocol'), children: item.connect_protocols?.map(p => <Tag key={p}>{p.toUpperCase()}</Tag>) },
        { label: t('console.assets.folder'), children: nodes.find(n => n.id === item.node_id)?.name ?? t('workspace.assets.ungrouped') },
        { label: t('console.assets.fieldZone'), children: item.zone_id ? zones.find(z => z.id === item.zone_id)?.name ??
          t('console.assets.zoneId', { id: item.zone_id }) : t('console.assets.zoneDirect') },
        { label: t('workspace.assets.namespace'), children: item.namespace || '—' },
        { label: t('console.assets.ca'), children: <StatusBadge status={item.has_server_ca ? 'configured' : 'not_configured'} /> },
        { label: t('workspace.assets.labels'), children: <Labels items={item.labels} /> },
        { label: t('console.assets.created'), children: <TimeText value={item.created_at} /> },
        { label: t('common.table.status'), children: <StatusBadge status={item.is_active} domain="account" /> },
        { label: t('common.table.description'), children: item.description }
      ].map((field, key) => ({ ...field, key }))} />
      <div className="jg-row"><Button type="primary" onClick={edit}>{t('common.actions.edit')}</Button>
        {allowed && <Button onClick={() => setTab('diagnose')}>{t('console.assets.testConnection')}</Button>}</div>
    </div> },
    { key: 'diagnose', disabled: !allowed, label: <Tooltip title={!allowed && t('console.onboarding.denied')}>
      {t('console.diagnostics.title')}</Tooltip>, children: tab === 'diagnose' && <ConnectionDiagnosticsPanel assetId={item.id} /> },
    { key: 'access', label: t('console.assets.access'), children: <DataTable rowKey="id" dataSource={grants.data?.items}
      {...tableState(grants)} columns={[
        { title: t('console.audit.subject'), render: (_, g) => <EntityRef kind={g.subject_type} id={g.subject_id} /> },
        { title: t('console.assets.source'), render: (_, g) => g.inherited ?
          t('console.assets.inherited', { name: g.inherited_from_node_name ?? '' }) : t('console.assets.directGrant') },
        { title: t('console.assets.expires'), render: (_, g) => <TimeText value={g.expires_at} emptyText={t('console.assets.permanent')} /> }
      ]} /> },
    ...(can('accounts:read') ? [{ key: 'accounts', label: t('console.assets.accounts'), children: <>
      {menu('accounts') && <Link to="/console/accounts">{t('nav.menu.accounts')}</Link>}
      <DataTable rowKey="id" dataSource={accounts.data?.items.filter(a => a.asset_id === item.id)} {...tableState(accounts)} columns={[
        { title: t('common.table.account'), render: (_, a) => <EntityRef kind="account" id={a.id} name={a.username} /> },
        { title: t('common.table.protocol'), dataIndex: 'protocol' },
        { title: t('common.table.status'), render: (_, a) => <StatusBadge domain="account" status={a.status} /> }
      ]} /></> }] : [])
  ]} />;
}

export function Inventory({ nodes, node, revision, reload, action, assetId, change, onWhoCanConnect, onUngroup }: InventoryProps) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { can } = useAccess();
  const { confirmAudited } = useConfirm();
  const [moving, setMoving] = useState<InventoryAsset>();
  const mobile = useMedia('(max-width: 767px)');
  const compact = useMedia('(max-width: 1279px)');
  const stackAddress = useMedia('(max-width: 1399px)');
  const { params: filters, filter, update, pagination, q: term, page } = useUrlFilters({ grouped: ['true', 'false'] });
  const zone = Number(filters.get('zone')) || undefined, grouped = filters.get('grouped') || undefined;
  const limit = pagination.pageSize;
  const params = new URLSearchParams({ limit: String(limit), offset: String((page - 1) * limit), q: term });
  if (zone) params.set('zone_id', String(zone));
  if (grouped) params.set('grouped', grouped);
  if (node && !node.is_root) params.set('node_id', node.id);
  const query = useResource<ListResponse<InventoryAsset>>('/api/v1/admin/assets/?' + params, revision);
  const zones = useResource<ListResponse<Zone>>('/api/v1/zones/');
  const diagnosing = action === 'diagnose';
  const detail = useResource<InventoryAsset>(!!assetId && !diagnosing && '/api/v1/admin/assets/' + assetId);
  const [target, setTarget] = useState<string>();
  const destinations = nodes.filter(n => !n.is_root);
  const destination = destinations.find(n => n.id === target);
  const batch = useBatchActions<InventoryAsset>({
    rows: query.data?.items ?? [], reload, name: a => a.name, eligible: a => a.read_only !== true,
    controls: busy => can('assets:write') && !!destinations.length &&
      <Select aria-label={t('console.assets.moveTarget')} placeholder={t('console.assets.moveTarget')}
        value={destination?.id} disabled={busy} onChange={setTarget}
        options={destinations.map(n => ({ label: n.name, value: n.id }))} />,
    actions: [
      ...(can('assets:write') && destinations.length ? [{
        key: 'move' as const, description: t('console.assets.moveTarget') + ' · ' + destination?.name,
        disabled: !destination,
        single: (a: InventoryAsset, reason: string) =>
          api.post('/api/v1/asset-nodes/' + encodeURIComponent(destination!.id) + '/assets', { asset_id: a.id }, reason)
      }] : []),
      ...(can('assets:test') ? [{
        key: 'test' as const, description: t('console.assets.testConnection'),
        single: async (a: InventoryAsset, reason: string) => {
          const result = await api.post<{ reachable: boolean }>('/api/v1/assets/test-connection?asset_id=' + a.id, undefined, reason);
          if (!result.reachable) throw new Error(t('console.assets.unreachable'));
        }
      }] : []),
      ...(can('assets:write') ? [{
        key: 'delete' as const, danger: true, description: t('console.assets.deleteImpact') + ' ' + t('console.assets.grantImpact'),
        endpoint: '/api/v1/admin/assets/batch-delete',
        single: (a: InventoryAsset, reason: string) => api.delete('/api/v1/assets/' + a.id, reason)
      }] : [])
    ]
  });
  const item = detail.data?.id === Number(assetId) ? detail.data : null;
  const close = () => change();
  const test = (a: Asset) => change('diagnose', a.id);
  return <>
    {diagnosing && !assetId && can('assets:test') && <Alert type="info" showIcon closable onClose={close}
      message={t('console.onboarding.diagnose')} action={<Link to="/workspace/assets">{t('nav.menu.assets')}</Link>} />}
    <DataTable rowKey="id" {...batch} {...tableState(query)} dataSource={query.data?.items}
      className="jg-asset-table" tableLayout="fixed" scroll={{ x: mobile ? '100%' : compact ? 570 : 650 }}
      pagination={{ ...pagination, total: query.data?.total }}
      search={{ value: term, onChange: filter('q') }}
      filters={<>
        <Select allowClear placeholder={t('console.assets.fieldZone')} value={zone} onChange={filter('zone')}
          options={zones.data?.items.map(z => ({ value: z.id, label: z.name }))} />
        {!node || node.is_root ? <Select allowClear placeholder={t('console.assets.grouping')} value={grouped}
          onChange={filter('grouped')} options={[{ value: 'true', label: t('console.assets.grouped') },
            { value: 'false', label: t('workspace.assets.ungrouped') }]} /> : null}
      </>} empty={{ title: t('common.state.empty'), action: <Button onClick={() => change('create')}>{t('console.assets.create')}</Button> }}
      columns={[
        { priority: 'essential', title: t('common.table.asset'), render: (_, a) => <>
          <EntityRef kind="asset" id={a.id} name={a.name} copyable={false} onClick={() => change('detail', a.id)} />
          {diagnosing && !assetId && can('assets:test') && <Button size="small" data-testid={'asset-diagnose-trigger-' + a.id}
            onClick={() => test(a)}>{t('console.assets.testConnection')}</Button>}
          {stackAddress && assetAddress(a)}
          {mobile && <StatusBadge domain="account" status={a.is_active} />}</> },
        { title: t('workspace.assets.address'), hidden: stackAddress, width: 122, render: (_, a) => assetAddress(a) },
        { title: t('workspace.assets.platform'), hidden: mobile, width: 90,
          render: (_, a) => <EntityRef kind="platform" id={a.platform_id} name={a.platform?.name} copyable={false} /> },
        { priority: 'optional', title: t('console.assets.folder'), hidden: mobile, width: 74, ellipsis: true,
          render: (_, a) => nodes.find(n => n.id === a.node_id)?.name ?? t('workspace.assets.ungrouped') },
        { priority: 'secondary', title: t('console.assets.zone'), hidden: mobile, width: 72, render: (_, a) => a.zone_id ? zones.data?.items.find(z => z.id === a.zone_id)?.name ??
          t('console.assets.zoneId', { id: a.zone_id }) : t('console.assets.directConnection') },
        { priority: 'secondary', title: t('workspace.assets.labels'), hidden: mobile, width: 68, render: (_, a) => <Labels items={a.labels} /> },
        { priority: 'essential', title: t('common.table.status'), hidden: mobile, width: 96, render: (_, a) => <StatusBadge domain="account" status={a.is_active} /> },
        { priority: 'essential', title: t('common.table.action'), width: compact ? 86 : 156, render: (_, a) => <RowActions visible={compact ? 1 : 2} actions={[
          ...(!compact ? [{ label: t('console.assets.detail'), onClick: () => change('detail', a.id) }] : []),
          { label: t('common.actions.edit'), onClick: () => change('edit', a.id) },
          ...(onWhoCanConnect ? [{ label: t('console.assets.access'), onClick: () => onWhoCanConnect(a.id) }] : []),
          ...(onUngroup ? [{ label: t('common.actions.remove'), onClick: () => onUngroup(a.id) }] : []),
          ...(can('assets:test') ? [{ label: t('console.assets.testConnection'), onClick: () => test(a) }] : []),
          ...(a.node_id || nodes.some(n => !n.is_root) ? [{ label: t('console.assets.move'), onClick: () => setMoving(a) }] : []),
          { label: t('console.assets.deleteTitle'), danger: true, onClick: () => void confirmAudited({ severity: 'critical',
            title: t('console.assets.deleteTitle'), description: a.name, requireMatchText: a.name,
            impacts: [t('console.assets.deleteImpact'), t('console.assets.grantImpact')], onConfirm: async ({ reason }) => {
              await api.delete('/api/v1/assets/' + a.id, reason);
              if (page > 1 && query.data?.items.length === 1) update({ page: page - 1 });
              reload();
            } }) }
        ]} /> }
      ]} />
    <Overlay value={action === 'create' ? null : action === 'edit' ? item ?? undefined : undefined}>
      {asset => <AssetEditor asset={asset ?? undefined} close={close} node={node} reload={reload} />}
    </Overlay>
    <Overlay value={moving}>
      {asset => <MoveAssetModal key={asset.id} asset={asset} nodes={nodes} onClose={() => setMoving(undefined)} onMoved={reload} />}
    </Overlay>
    <DetailDrawer title={t('console.diagnostics.title') + ' · ' + (query.data?.items.find(a => a.id === Number(assetId))?.name ?? assetId ?? '')}
      open={diagnosing && !!assetId} width={560} onClose={close}>
      {diagnosing && assetId && <ConnectionDiagnosticsPanel key={assetId} assetId={Number(assetId)} />}
    </DetailDrawer>
    <DetailDrawer title={t('console.assets.detail')} open={!!assetId && !diagnosing && action !== 'edit' && action !== 'create'} width={mobile ? '100%' : 560} onClose={close}>
        <QueryBlock query={detail}>{item && <Details nodes={nodes} zones={zones.data?.items ?? []}
          item={item} edit={() => change('edit', item.id)} />}</QueryBlock>
      </DetailDrawer>
  </>;
}
