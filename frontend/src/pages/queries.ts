import { useAuth } from '../auth/AuthContext';
import { tokenPermissions } from './settings/permissions';
import { useApiData } from './pageUtils';

export function useAccess() {
  const { user, token } = useAuth();
  const permissions = user?.permissions ?? tokenPermissions(token);
  return {
    can: (key: string) => !!user?.is_superuser || permissions.includes('admin') || permissions.includes(key),
    menu: (key: string) => !!user?.menu_permissions?.includes(key)
  };
}

export function useResource<T>(path: string | false, revision = 0) {
  const { api } = useAuth();
  return useApiData(() => path ? api.get<T>(path) : Promise.resolve(null), [path, revision]);
}

export type QueryState = {
  data: unknown;
  error: string;
  requestId?: string;
  loading: boolean;
  reload: () => void;
};

export function tableState(query: QueryState) {
  return { loading: query.loading, error: query.error, errorRequestId: query.requestId, onRefresh: query.reload };
}
