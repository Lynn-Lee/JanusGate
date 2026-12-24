import { useAuth } from '../../auth/AuthContext';
import { useApiData } from '../pageUtils';
import type { Asset, ListResponse, TreeAsset } from '../types';

export const assetPath = (directory: boolean) => directory ? '/api/v1/asset-nodes/ungrouped-assets?' : '/api/v1/assets/?';

export function assetPage(data: ListResponse<Asset> | Asset[]) {
  return Array.isArray(data) ? { items: data, total: data.length } : data;
}

export function useAssetsById<T extends Asset | TreeAsset = Asset>(ids: (number | string)[], directory = false) {
  const { api } = useAuth();
  const key = [...new Set(ids.map(Number).filter(id => Number.isSafeInteger(id) && id > 0))].join(',');
  return useApiData(async () => {
    const pending = key ? key.split(',') : [];
    const items: T[] = [];
    while (pending.length) {
      const params = new URLSearchParams({ offset: '0', limit: '100' });
      pending.splice(0, 100).forEach(id => params.append('ids', id));
      const page = await api.get<ListResponse<T> | T[]>(assetPath(directory) + params);
      items.push(...(Array.isArray(page) ? page : page.items));
    }
    return items;
  }, [key, directory]);
}
