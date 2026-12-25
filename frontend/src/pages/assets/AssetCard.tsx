import { SettingOutlined, StarFilled, StarOutlined } from '@ant-design/icons';
import { Button, Tag, Tooltip } from 'antd';
import { useI18n } from '../../i18n';
import { EntityRef, StatusBadge } from '../../ui';
import { useAccess } from '../queries';
import type { Asset, JitGrant, Platform } from '../types';
import type { AssetActions } from './assetActions';
import { connectProtocolsForAsset } from './connectProtocols';

export type Label = { id: number; name: string; color: string; asset_ids: number[] };
type Props = { asset: Asset; platform?: Platform; actions: AssetActions };

export function Star({ asset, actions }: Props) {
  const { t } = useI18n();
  const active = actions.favorite(asset);
  const label = t(active ? 'workspace.assets.unfavorite' : 'workspace.assets.favorite');
  return <Tooltip title={label}><Button type="text" aria-label={label} data-asset-favorite="true"
    disabled={actions.busy[asset.id]} onClick={() => void actions.toggle(asset)}
    icon={active ? <StarFilled className="asset-favorite-star--filled" /> : <StarOutlined className="asset-favorite-star--empty" />} /></Tooltip>;
}

export function Labels({ items }: { items: Pick<Label, 'id' | 'name'>[] }) {
  return <>{items.slice(0, 2).map(l => <Tag key={l.id}>{l.name}</Tag>)}
    {items.length > 2 && <Tooltip title={items.slice(2).map(l => l.name).join(', ')}>+{items.length - 2}</Tooltip>}</>;
}

export function AssetCard({ asset, platform, actions, labels, compact, activeGrants = [] }: Props & { activeGrants?: JitGrant[]; labels?: Label[]; compact?: boolean }) {
  const { t } = useI18n();
  const { menu, can } = useAccess();
  const target = can('sessions:connect') && actions.directTarget(asset, activeGrants, platform);
  const disabled = !asset.is_active || !connectProtocolsForAsset(asset, platform).length;
  return <article className="jg-asset-card">
    <div className="jg-w2-between"><EntityRef kind="asset" name={asset.name} id={asset.id} copyable={false} />
      <Star asset={asset} actions={actions} /></div>
    <div className="jg-row"><span className="jg-mono">{asset.address}:{asset.port}</span><Tag>{platform?.name ?? asset.asset_type}</Tag></div>
    {labels && <div><Labels items={labels} /> <StatusBadge domain="account" status={asset.is_active} /></div>}
    <footer className="jg-w2-between"><div>{connectProtocolsForAsset(asset, platform).slice(0, compact ? 2 : undefined)
      .map(p => <Tag key={p}>{p.toUpperCase()}</Tag>)}</div>
      {(menu('workflows') || can('sessions:connect')) && (target ? <div className="jg-row">
        <Button type="primary" size="small" data-testid={'asset-card-direct-connect-' + asset.id} loading={actions.connecting[asset.id]}
          onClick={() => void actions.directConnect(asset, target)}>{t('workspace.connect.directConnect')}</Button>
        <Button className="jg-direct-settings" icon={<SettingOutlined />} aria-label={t('workspace.connect.directSettings')}
          onClick={() => actions.open(asset, platform)} />
      </div> : <Tooltip title={disabled && t(asset.is_active ? 'workspace.assets.blocked' : 'workspace.assets.inactive')}>
        <Button size="small" type="primary" disabled={disabled} onClick={() => actions.open(asset, platform)}>
          {t('workspace.assets.connect')}</Button></Tooltip>)}
    </footer>
  </article>;
}
