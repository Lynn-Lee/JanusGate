import { beforeEach, expect, it } from 'vitest';
import { grantLevel } from './connect/GrantCountdownPill';
import { messageRoute } from '../components/shell/useNotifications';
import { rememberRoute, switchRoute } from '../components/shell/spaceMemory';
import { navigation } from '../components/shell/navConfig';
import type { UserMe } from '../auth/AuthContext';

beforeEach(() => sessionStorage.clear());

it.each([[301, 'normal'], [300, 'warning'], [61, 'warning'], [60, 'critical'], [0, 'critical']] as const)(
  'classifies %i remaining seconds', (seconds, level) => expect(grantLevel(seconds)).toBe(level)
);

it('retains a query within its space and drops stale permission paths', () => {
  const user = { menu_permissions: ['workflows'] } as UserMe;
  const nav = navigation(user, ['workflow:approve']);
  rememberRoute('console', '/console/approvals?tab=second&q=prod');
  expect(switchRoute(nav, 'console', '/workspace/home')).toBe('/console/approvals?tab=second&q=prod');
  rememberRoute('console', '/console/settings?section=auth');
  expect(switchRoute(nav, 'console', '/workspace/requests')).toBe('/console/overview');
  rememberRoute('console', '//external.invalid');
  expect(switchRoute(nav, 'console', '/workspace/home')).toBe('/console/overview');
});

it('limits notification navigation to local routes and encodes the resource id', () => {
  const message = { id: 1, title: '', created_at: null, event_type: 'workflow.request.submitted', resource_id: 'a&b' };
  expect(messageRoute({ ...message, deep_link: 'https://external.invalid' })).toBe('/console/approvals?requestId=a%26b');
  expect(messageRoute({ ...message, deep_link: '/workspace/requests?requestId=1' })).toBe('/workspace/requests?requestId=1');
});
