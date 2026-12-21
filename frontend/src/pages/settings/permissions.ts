export function tokenPermissions(token: string | null): string[] {
  if (!token) {
    return [];
  }
  const payload = token.split('.')[1];
  if (!payload) {
    return [];
  }
  try {
    const normalized = payload.replace(/-/g, '+').replace(/_/g, '/');
    const json = JSON.parse(atob(normalized)) as { permissions?: unknown };
    return Array.isArray(json.permissions) ? json.permissions.map(String) : [];
  } catch {
    return [];
  }
}

export function effectivePermissions(userPermissions: string[] | undefined, token: string | null): string[] {
  if (userPermissions && userPermissions.length > 0) {
    return userPermissions;
  }
  return tokenPermissions(token);
}

export function canReadAccountTemplates(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('accounts:read') || permissions.includes('accounts:write');
}

export function canWriteAccountTemplates(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('accounts:write');
}

export function canReadAcls(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('acl:read');
}

export function canReadUserGroups(isSuperuser: boolean, permissions: string[]): boolean {
  return (
    isSuperuser
    || permissions.includes('admin')
    || permissions.includes('rbac:read')
    || permissions.includes('rbac:manage')
  );
}

export function canWriteUserGroups(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('rbac:manage');
}

export function canWriteAcls(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('acl:write');
}

export function canReadLabels(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('assets:read') || permissions.includes('assets:write');
}

export function canWriteLabels(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('assets:write');
}

export function canManageGovernance(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('governance:manage');
}

export function canReadReports(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('audit:read') || permissions.includes('audit:write');
}

export function canWriteReports(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('audit:write');
}

export function canReadTicketFlows(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('workflow:admin');
}

export function canWriteTicketFlows(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('workflow:admin');
}

export function canReadWebhooks(isSuperuser: boolean, permissions: string[]): boolean {
  return (
    isSuperuser ||
    permissions.includes('admin') ||
    permissions.includes('webhooks:read') ||
    permissions.includes('webhooks:write')
  );
}

export function canWriteWebhooks(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('webhooks:write');
}

export function canReadNotifications(isSuperuser: boolean, permissions: string[]): boolean {
  return (
    isSuperuser ||
    permissions.includes('admin') ||
    permissions.includes('notifications:read') ||
    permissions.includes('notifications:write')
  );
}

export function canWriteNotifications(isSuperuser: boolean, permissions: string[]): boolean {
  return isSuperuser || permissions.includes('admin') || permissions.includes('notifications:write');
}
