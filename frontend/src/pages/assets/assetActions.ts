import type { ApiClient, ApiError } from '../../api/client';
import { createSessionWithConnectionToken, type SessionCreateExtras } from '../../api/sessionTokens';
import { webProtocols } from '../connect/transport';
import { useState } from 'react';
import { useAuth, type UserMe } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useApiMessage } from '../pageUtils';
import type { Asset, JitGrant, Platform } from '../types';
import { connectProtocolsForAsset, isK8sProtocol } from './connectProtocols';

export type Ready = { sessionId?: string; id: string; expires?: string; url?: string };
type Target = { protocol: string; account_id: string; asset_id: string };
type Selection = { asset: Asset; grant?: JitGrant; initialError?: ApiError; initialReady?: Ready };
export const autoOpenKey = 'jg.connect.autoOpen';
export const connectUri = (id: string, protocol: string) => '/connect/' + encodeURIComponent(id) + '?protocol=' + encodeURIComponent(protocol);

export async function startConnection(api: ApiClient, target: Target, grant?: JitGrant, extras: SessionCreateExtras = {}): Promise<Ready> {
  if (['rdp', 'vnc'].includes(target.protocol)) {
    const lease = await api.post<{ session_id: string; lease_id: string; expires_at: string }>('/api/v1/sessions/graphical-token',
      { ...target, ...(grant ? { jit_grant_id: grant.id } : {}) });
    return { sessionId: lease.session_id, id: lease.lease_id, expires: lease.expires_at };
  }
  const session = await createSessionWithConnectionToken(api, grant ?? { ...target, action: 'session.connect' }, extras);
  return { sessionId: session.id, id: session.id, url: session.connection_url, expires: grant?.expires_at };
}

type Visit = { assetId: number; touchedAt: string };
const historyKey = (user: UserMe) => 'jg.workspace.recentAssets.' + (user.tenant_id ?? 'default') + '.' + user.id;

export function recentAssets(user: UserMe): Visit[] {
  try {
    const saved: Visit[] = JSON.parse(localStorage.getItem(historyKey(user)) ?? '[]');
    return saved.filter(v => Number.isSafeInteger(v?.assetId) && typeof v.touchedAt === 'string')
      .slice(0, 8).map(({ assetId, touchedAt }) => ({ assetId, touchedAt }));
  } catch { return []; }
}

export function useAssetActions(reload: () => void) {
  const { api, user } = useAuth();
  const { t } = useI18n();
  const message = useApiMessage();
  const [selection, setSelection] = useState<Selection>();
  const [connecting, setConnecting] = useState<Record<number, boolean>>({});
  const [changes, setChanges] = useState<Record<number, boolean>>({});
  const [busy, setBusy] = useState<Record<number, boolean>>({});
  const favorite = (asset: Asset) => changes[asset.id] ?? !!asset.is_favorite;
  const toggle = async (asset: Asset) => {
    const previous = favorite(asset);
    const path = '/api/v1/assets/' + asset.id + '/favorite';
    setBusy(old => ({ ...old, [asset.id]: true }));
    setChanges(old => ({ ...old, [asset.id]: !previous }));
    try {
      if (previous) await api.delete(path);
      else await api.put(path);
      reload();
    } catch {
      setChanges(old => ({ ...old, [asset.id]: previous }));
      message.error(t('workspace.assets.failed'));
    } finally { setBusy(old => ({ ...old, [asset.id]: false })); }
  };
  const remember = (asset: Asset) => {
    if (user) {
      const visits = recentAssets(user).filter(v => v.assetId !== asset.id);
      visits.unshift({ assetId: asset.id, touchedAt: new Date().toISOString() });
      localStorage.setItem(historyKey(user), JSON.stringify(visits.slice(0, 8)));
    }
  };
  const open = (asset: Asset, platform?: Platform, grant?: JitGrant) => {
    remember(asset);
    setSelection({ asset: { ...asset, connect_protocols: connectProtocolsForAsset(asset, platform) }, grant });
  };
  function directTarget(asset: Asset, grants: JitGrant[], platform?: Platform) {
    const protocols = connectProtocolsForAsset(asset, platform);
    const protocol = protocols[0], account = asset.default_account_id;
    if (!user?.menu_permissions?.includes('sessions') || !asset.is_active || !account || protocols.length !== 1 ||
        !webProtocols.includes(protocol) || isK8sProtocol(protocol)) return;
    const grant = grants.find(g => g.subject_id === String(user.id) && g.asset_id === String(asset.id) &&
      g.protocol === protocol && g.account_id === account && g.status === 'active' && g.action === 'session.connect' &&
      g.remaining_uses !== 0 && Date.parse(g.expires_at) > Date.now());
    if (asset.access_mode === 'permanent' || grant)
      return { protocol, account_id: account, asset_id: String(asset.id), grant: asset.access_mode === 'permanent' ? undefined : grant };
  }
  async function directConnect(asset: Asset, { grant, ...target }: NonNullable<ReturnType<typeof directTarget>>) {
    if (connecting[asset.id]) return;
    setConnecting(old => ({ ...old, [asset.id]: true }));
    const tab = localStorage.getItem(autoOpenKey) !== 'false' ? window.open('about:blank', '_blank') : null;
    if (tab) tab.opener = null;
    try {
      remember(asset);
      const result = await startConnection(api, target, grant);
      if (tab && !tab.closed && result.sessionId) tab.location.replace(connectUri(result.sessionId, target.protocol));
      else setSelection({ asset, grant, initialReady: result });
    } catch (e) {
      tab?.close();
      setSelection({ asset, grant, initialError: e as ApiError });
    } finally { setConnecting(old => ({ ...old, [asset.id]: false })); }
  }
  return { favorite, toggle, busy, open, connecting, directConnect, directTarget, close: () => setSelection(undefined), selection };
}

export type AssetActions = ReturnType<typeof useAssetActions>;
