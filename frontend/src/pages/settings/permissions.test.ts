import { describe, expect, it } from 'vitest';
import {
  canManageGovernance,
  canReadAccountTemplates,
  canReadAcls,
  canReadLabels,
  canReadNotifications,
  canReadTicketFlows,
  canReadUserGroups,
  canReadWebhooks,
  canWriteAccountTemplates,
  canWriteAcls,
  canWriteLabels,
  canWriteNotifications,
  canWriteTicketFlows,
  canWriteUserGroups,
  canWriteWebhooks,
  effectivePermissions,
  tokenPermissions
} from './permissions';

function jwtWithPayload(payload: unknown): string {
  const encoded = btoa(JSON.stringify(payload)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `header.${encoded}.signature`;
}

describe('tokenPermissions', () => {
  it('returns [] for missing token or missing payload segment', () => {
    expect(tokenPermissions(null)).toEqual([]);
    expect(tokenPermissions('header-only')).toEqual([]);
  });

  it('parses base64url permissions payload', () => {
    expect(tokenPermissions(jwtWithPayload({ permissions: ['admin', 'acl:read'] }))).toEqual(['admin', 'acl:read']);
  });

  it('returns [] for malformed payload or non-array permissions', () => {
    expect(tokenPermissions('header.@@invalid@@.signature')).toEqual([]);
    expect(tokenPermissions(jwtWithPayload({ permissions: 'admin' }))).toEqual([]);
    expect(tokenPermissions(jwtWithPayload({}))).toEqual([]);
  });
});

describe('effectivePermissions', () => {
  it('prefers non-empty user permissions over token', () => {
    expect(effectivePermissions(['acl:read'], jwtWithPayload({ permissions: ['admin'] }))).toEqual(['acl:read']);
  });

  it('falls back to token when user permissions empty or undefined', () => {
    expect(effectivePermissions([], jwtWithPayload({ permissions: ['admin'] }))).toEqual(['admin']);
    expect(effectivePermissions(undefined, null)).toEqual([]);
  });
});

describe('settings permission helpers', () => {
  const cases: { name: string; fn: (su: boolean, perms: string[]) => boolean; grants: string[] }[] = [
    { name: 'canReadAccountTemplates', fn: canReadAccountTemplates, grants: ['accounts:read', 'accounts:write'] },
    { name: 'canWriteAccountTemplates', fn: canWriteAccountTemplates, grants: ['accounts:write'] },
    { name: 'canReadAcls', fn: canReadAcls, grants: ['acl:read'] },
    { name: 'canWriteAcls', fn: canWriteAcls, grants: ['acl:write'] },
    { name: 'canReadUserGroups', fn: canReadUserGroups, grants: ['rbac:read', 'rbac:manage'] },
    { name: 'canWriteUserGroups', fn: canWriteUserGroups, grants: ['rbac:manage'] },
    { name: 'canReadLabels', fn: canReadLabels, grants: ['assets:read', 'assets:write'] },
    { name: 'canWriteLabels', fn: canWriteLabels, grants: ['assets:write'] },
    { name: 'canManageGovernance', fn: canManageGovernance, grants: ['governance:manage'] },
    { name: 'canReadTicketFlows', fn: canReadTicketFlows, grants: ['workflow:admin'] },
    { name: 'canWriteTicketFlows', fn: canWriteTicketFlows, grants: ['workflow:admin'] },
    { name: 'canReadWebhooks', fn: canReadWebhooks, grants: ['webhooks:read', 'webhooks:write'] },
    { name: 'canWriteWebhooks', fn: canWriteWebhooks, grants: ['webhooks:write'] },
    { name: 'canReadNotifications', fn: canReadNotifications, grants: ['notifications:read', 'notifications:write'] },
    { name: 'canWriteNotifications', fn: canWriteNotifications, grants: ['notifications:write'] }
  ];

  for (const { name, fn, grants } of cases) {
    it(`${name} honors superuser/admin/grants and denies otherwise`, () => {
      expect(fn(true, [])).toBe(true);
      expect(fn(false, ['admin'])).toBe(true);
      for (const grant of grants) {
        expect(fn(false, [grant])).toBe(true);
      }
      expect(fn(false, [])).toBe(false);
      expect(fn(false, ['unrelated:read'])).toBe(false);
    });
  }
});
