import { useState } from 'react';
import { useAuth, type UserMe } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { useApiMessage } from '../pageUtils';
import type { Asset, JitGrant, Platform } from '../types';
import { connectProtocolsForAsset } from './connectProtocols';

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
  const [selection, setSelection] = useState<{ asset: Asset; grant?: JitGrant }>();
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
  const open = (asset: Asset, platform?: Platform, grant?: JitGrant) => {
    setSelection({ asset: { ...asset, connect_protocols: connectProtocolsForAsset(asset, platform) }, grant });
    if (user) {
      const visits = recentAssets(user).filter(v => v.assetId !== asset.id);
      visits.unshift({ assetId: asset.id, touchedAt: new Date().toISOString() });
      localStorage.setItem(historyKey(user), JSON.stringify(visits.slice(0, 8)));
    }
  };
  return { favorite, toggle, busy, open, close: () => setSelection(undefined), selection };
}

export type AssetActions = ReturnType<typeof useAssetActions>;
