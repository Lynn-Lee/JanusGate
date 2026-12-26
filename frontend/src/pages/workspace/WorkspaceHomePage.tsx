import { guideKeys } from '../console/useOnboardingStatus';
import { assetPage, useAssetsById } from '../assets/assetQueries';
import { Overlay } from '../../ui/Overlay';
import { CloudServerOutlined, FileProtectOutlined } from '@ant-design/icons';
import { Alert, Button, Card, Segmented, Tabs } from 'antd';
import { useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { DataState, EntityRef, PageHeader, StatusBadge, TimeText } from '../../ui';
import { AssetCard } from '../assets/AssetCard';
import { recentAssets, useAssetActions } from '../assets/assetActions';
import { ConnectDrawer } from '../assets/ConnectDrawer';
import { useApiMessage } from '../pageUtils';
import { QueryBlock } from '../QueryBlock';
import { useAccess, useResource } from '../queries';
import type { Asset, JitGrant, ListResponse, Platform, SessionRecord, WorkflowRequest } from '../types';

export default function WorkspaceHomePage() {
  const { user, api } = useAuth();
  const { menu, can } = useAccess();
  const admin = !!user && (can('assets:write') || can('accounts:write')) &&
    localStorage.getItem(guideKeys(user).dismissed) !== 'true';
  const available = useResource<ListResponse<Asset> | Asset[]>(admin && menu('assets') && '/api/v1/assets/?active=true&limit=1');
  const { t } = useI18n();
  const notify = useApiMessage();
  const navigate = useNavigate();
  const [recent, setRecent] = useState(false);
  const [active, setActive] = useState(false);
  const stars = useResource<ListResponse<Asset> | Asset[]>(menu('assets') && '/api/v1/assets/?favorite=true&offset=0&limit=8');
  const platforms = useResource<Platform[]>(menu('assets') && '/api/v1/assets/platforms');
  const sessions = useResource<ListResponse<SessionRecord>>(menu('sessions') && '/api/v1/sessions/');
  const requests = useResource<ListResponse<WorkflowRequest>>(menu('workflows') && '/api/v1/workflows/requests');
  const grants = useResource<ListResponse<JitGrant>>(menu('workflows') && '/api/v1/workflows/grants/active');
  const latest = [...sessions.data?.items ?? []].sort((a, b) => Date.parse(b.updated_at) - Date.parse(a.updated_at));
  const ids = latest.length ? latest.map(s => Number(s.asset_id)) : user ? recentAssets(user).map(v => v.assetId) : [];
  const inventory = useAssetsById(menu('assets') ? [...new Set(ids)].slice(0, 8).concat(
    [...requests.data?.items ?? [], ...grants.data?.items ?? []].map(item => Number(item.asset_id))) : []);
  const actions = useAssetActions(() => { stars.reload(); inventory.reload(); });
  if (!user) return null;
  const hour = new Date().getHours();
  const org = user.organizations?.find(o => o.id === user.active_organization_id)?.name ?? t('nav.org.none');
  const page = assetPage(stars.data ?? []);
  const byId = new Map([...inventory.data ?? [], ...page.items].map(a => [a.id, a]));
  const visited = [...new Set(ids)].flatMap(id => byId.get(id) ?? []).slice(0, 8);
  const favorites = (page.items).filter(actions.favorite);
  const pending = (requests.data?.items ?? []).filter(r => r.status === 'pending' && r.requester_id === String(user.id));
  const current = (grants.data?.items ?? []).filter(g => g.subject_id === String(user.id) && g.status === 'active'
    && g.action === 'session.connect' && Date.parse(g.expires_at) > Date.now());
  const openGrant = async (g: JitGrant) => {
    try {
      const asset = byId.get(Number(g.asset_id)) ?? await api.get<Asset>('/api/v1/assets/' + encodeURIComponent(g.asset_id));
      const target = actions.directTarget(asset, [g]);
      if (target) await actions.directConnect(asset, target);
      else actions.open(asset, undefined, g);
    } catch (e) { notify.error(e); }
  };
  const myAssets = '/workspace/assets';
  const myRequests = '/workspace/requests';
  const more = (to: string) => <Link to={to}>{t('workspace.home.viewAll')}</Link>;
  const browse = menu('assets') && <Link to={myAssets}>{t('workspace.home.browse')}</Link>;
  const metrics = [
    { label: t('workspace.home.tabFavorites'), count: page.total, path: myAssets + '?favorite=1', query: stars, show: menu('assets') },
    { label: t('workspace.home.activeGrants'), count: current.length, path: myRequests + '?tab=second', query: grants, show: menu('workflows') },
    { label: t('workspace.home.pendingRequests'), count: pending.length, path: myRequests + '?status=pending', query: requests, show: menu('workflows') }
  ];
  const shown = recent ? visited : favorites;
  const queue = active ? current : pending;
  return <section className="jg-page">
    <PageHeader title={t(hour < 12 ? 'workspace.home.greetingMorning' : hour < 18 ? 'workspace.home.greetingAfternoon' :
      'workspace.home.greetingEvening', { name: user.display_name || user.username })}
      subtitle={t('workspace.home.subtitle', { org })} actions={<>
        {menu('assets') && <Button type="primary" icon={<CloudServerOutlined />} onClick={() => navigate(myAssets)}>{t('workspace.home.browse')}</Button>}
        {menu('workflows') && <Button icon={<FileProtectOutlined />} onClick={() => navigate(myRequests)}>{t('workspace.assets.request')}</Button>}
      </>} />
    {admin && available.data && !available.error && assetPage(available.data).total === 0 &&
      <Alert type="info" showIcon message={t('console.onboarding.empty')}
        action={<Link to="/console/overview#onboarding">{t('console.onboarding.title')}</Link>} />}
    <div className="jg-home-stats">{metrics.filter(m => m.show).map(m => <QueryBlock key={m.label} query={m.query} rows={1}>
      <Link className="jg-stat" to={m.path}><span>{m.label}</span><strong className="jg-tabular">{m.count}</strong></Link>
    </QueryBlock>)}</div>
    <div className="jg-home-columns">
      {menu('assets') ? <section className="jg-w2-panel jg-stack-md">
        <div className="jg-w2-between"><Segmented name="home-assets" className="jg-tabular" value={Number(recent)} onChange={v => setRecent(!!v)}
          options={[{ value: 0, label: t('workspace.home.tabFavorites') + ' (' + page.total + ')' },
            { value: 1, label: t('workspace.home.tabRecent') + ' (' + visited.length + ')' }]} />{more(myAssets)}</div>
        <QueryBlock query={recent ? inventory : stars} layout="card">
          {shown.length ? <div className="jg-asset-grid jg-mini">{shown.map(asset =>
            <AssetCard activeGrants={current} key={asset.id} compact asset={asset} platform={platforms.data?.find(p => p.id === asset.platform_id)} actions={actions} />)}
          </div> : <DataState variant="empty" compact title={t(recent ? 'workspace.sessions.empty' : 'workspace.assets.noFavorites')}
            description={!recent ? t('workspace.assets.star') : undefined} action={browse} />}
        </QueryBlock>
      </section> : <DataState variant="empty" title={t('workspace.assets.none')} description={t('workspace.assets.contact')} />}
      <div className="jg-stack-md">
        {menu('workflows') && <section className="jg-w2-panel">
          <Tabs className="jg-tabular" activeKey={active ? 'active' : 'pending'} onChange={key => setActive(key === 'active')}
            items={[{ key: 'pending', label: t('workspace.home.pendingRequests') + ' (' + pending.length + ')' },
              { key: 'active', label: t('workspace.home.activeGrants') + ' (' + current.length + ')' }]} />
          <QueryBlock query={active ? grants : requests}>
            {queue.length ? queue.slice(0, 5).map(row => <div className="jg-brief" key={row.id}>
              <EntityRef kind="asset" id={row.asset_id} name={byId.get(Number(row.asset_id))?.name} meta={row.protocol + ' · ' + row.account_id} />
              <StatusBadge status={row.status} domain={active ? 'grant' : 'workflow'} />
              <TimeText mode="relative" value={'issued_at' in row ? row.expires_at : row.created_at} />
              {'issued_at' in row && menu('assets') ? <Button type="link" size="small" onClick={() => void openGrant(row)}>
                {t('workspace.assets.connect')}</Button> : <Link data-testid={'home-pending-request-' + row.id} to={myRequests + '?requestId=' + encodeURIComponent(row.id)}>{t('workspace.home.view')}</Link>}
            </div>) : <DataState variant="empty" compact title={t(active ? 'common.state.empty' : 'workspace.home.empty')}
              description={t('workspace.home.hint')} action={<Link to={myRequests}>{t('workspace.assets.request')}</Link>} />}
          </QueryBlock>
        </section>}
        {menu('sessions') && <Card title={t('workspace.home.recentSessions')} extra={more('/workspace/sessions')}>
          <QueryBlock query={sessions}>{latest.length ? latest.slice(0, 5).map(s => <Link key={s.id} className="jg-brief" data-testid={'home-recent-session-' + s.id}
            to={'/sessions/' + encodeURIComponent(s.id) + '?space=workspace'}>
            <EntityRef kind="asset" id={s.asset_id} copyable={false} name={byId.get(Number(s.asset_id))?.name} meta={s.protocol} />
            <StatusBadge domain="session" status={s.status} /><TimeText mode="relative" value={s.updated_at} />
          </Link>) : <DataState variant="empty" compact title={t('workspace.sessions.empty')} action={browse} />}</QueryBlock>
        </Card>}
      </div>
    </div>
    <Overlay value={actions.selection}>{selection => <ConnectDrawer key={selection.asset.id + ':' + (selection.initialReady?.id || selection.initialError?.code || 'manual')} {...selection} onClose={actions.close} onRequested={requests.reload} />}</Overlay>
  </section>;
}
