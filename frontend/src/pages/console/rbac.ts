import { useAccess, useResource } from '../queries';
import type { ListResponse, UserGroup } from '../types';

export type Role = {
  id: string; name: string; display_name: string; description: string; is_builtin: boolean;
  scope_type: 'system' | 'organization'; organization_id?: string | null;
  permissions: string[]; menu_permissions: string[];
};
export type Binding = Pick<Role, 'scope_type' | 'organization_id'> & {
  id: string; role_id: string; subject_type: 'user' | 'user_group'; subject_id: string
};
export function useRbac() {
  const { can } = useAccess();
  const read = can('rbac:read');
  const roles = useResource<ListResponse<Role>>(read && '/api/v1/roles/');
  const bindings = useResource<ListResponse<Binding>>(read && '/api/v1/role-bindings/');
  const groups = useResource<ListResponse<UserGroup>>(read && '/api/v1/user-groups/');
  const organizations = useResource<ListResponse<{ id: string; name: string }>>(read && can('tenancy:read') && '/api/v1/tenancy/organizations');
  return {
    roles, bindings, groups, organizations, read, write: read && can('rbac:manage'),
    reload: () => { bindings.reload(); roles.reload(); groups.reload(); }
  };
}

export type Rbac = ReturnType<typeof useRbac>;
