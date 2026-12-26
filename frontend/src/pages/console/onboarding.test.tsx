import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, expect, it, vi } from 'vitest';
import type { ApiClient } from '../../api/client';
import { onboardingStatus } from '../../test/onboarding';
import { OnboardingChecklistCard } from './OnboardingChecklistCard';
import { guideKeys, loadOnboarding, saveDismissed } from './useOnboardingStatus';

const auth = vi.hoisted(() => ({
  api: { get: vi.fn(), patch: vi.fn() },
  user: { id: 7, tenant_id: 'acme', username: 'ops', email: '', display_name: '', is_superuser: false,
    totp_enabled: false, permissions: ['assets:read', 'assets:write'], menu_permissions: ['assets', 'accounts'] }
}));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => auth }));
const api = auth.api as unknown as ApiClient;
const keys = guideKeys(auth.user);
const mount = () => render(<MemoryRouter><OnboardingChecklistCard /></MemoryRouter>);
const missing = { status: 404 };
beforeEach(() => {
  localStorage.clear();
  vi.resetAllMocks();
  auth.user.permissions = ['assets:read', 'assets:write'];
});

it('does not probe for ordinary members or locally dismissed users', async () => {
  auth.user.permissions = [];
  mount().unmount();
  auth.user.permissions = ['assets:read', 'assets:write'];
  localStorage.setItem(keys.dismissed, 'true');
  await act(async () => { mount(); });
  expect(auth.api.get).not.toHaveBeenCalled();
  expect(screen.queryByTestId('onboarding-checklist-card')).toBeNull();
});

it.each(['accounts:write', 'assets:write', 'assets:read'])('does not query onboarding with just %s', async permission => {
  auth.user.permissions = [permission];
  await act(async () => { mount(); });
  expect(auth.api.get).not.toHaveBeenCalled();
  expect(screen.queryByTestId('onboarding-checklist-card')).toBeNull();
});

it('honors a false permission flag over local manual completion', async () => {
  auth.user.permissions = ['assets:read', 'accounts:write'];
  localStorage.setItem(keys.grant, 'true');
  auth.api.get.mockResolvedValue(onboardingStatus(false));
  mount();
  expect(await screen.findByTestId('onboarding-step-grant')).toHaveAttribute('data-done', 'false');
  expect(screen.queryByRole('checkbox')).toBeNull();
});

it('uses summary progress and collapses all four without extra requests', async () => {
  auth.api.get.mockResolvedValue(onboardingStatus(false, true));
  mount();
  expect(screen.queryByText(/0 \/ 4/)).toBeNull();
  expect(await screen.findByTestId('onboarding-checklist-card')).toHaveAttribute('data-complete', 'true');
  expect(screen.queryByTestId('onboarding-step-asset')).toBeNull();
  expect(auth.api.get).toHaveBeenCalledExactlyOnceWith('/api/v1/console/onboarding/status');
});

it('independent probes keep errors unknown and manual grant completion isolated', async () => {
  auth.api.get.mockRejectedValueOnce(missing).mockResolvedValueOnce({ total: 1 })
    .mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce([]);
  mount();
  expect(await screen.findByText('状态未知')).toBeInTheDocument();
  expect(screen.getByTestId('onboarding-step-asset')).toHaveAttribute('data-done', 'true');
  expect(screen.getByTestId('onboarding-step-account')).toBeDisabled();
  fireEvent.click(screen.getByRole('checkbox'));
  expect(screen.getByTestId('onboarding-checklist-card')).toHaveTextContent('2 / 4');
  expect(localStorage.getItem('jg.onboarding.grant.acme.7')).toBe('true');
  auth.api.get.mockResolvedValueOnce({ total: 1 });
  fireEvent.click(screen.getByText('状态未知'));
  await waitFor(() => expect(screen.getByTestId('onboarding-step-account')).toHaveAttribute('data-done', 'true'));
  fireEvent.click(screen.getByTestId('onboarding-toggle-collapse'));
  expect(localStorage.getItem('jg.onboarding.collapsed.acme.7')).toBe('true');
  expect(auth.api.get.mock.calls.slice(1).map(([path]) => path)).toEqual([
    '/api/v1/admin/assets/?limit=1', '/api/v1/accounts/?limit=1', '/api/v1/sessions/?limit=1', '/api/v1/accounts/?limit=1'
  ]);
});

it('patches dismissal and reset on the status resource', async () => {
  auth.api.patch.mockResolvedValueOnce(onboardingStatus(true)).mockResolvedValueOnce(onboardingStatus(false));
  await saveDismissed(api, auth.user, true);
  await saveDismissed(api, auth.user, false);
  expect(auth.api.patch.mock.calls).toEqual([true, false].map(dismissed =>
    ['/api/v1/console/onboarding/status', { dismissed }]));
  expect(localStorage.getItem(keys.dismissed)).toBeNull();
});

it('does not persist a forbidden dismissal locally', async () => {
  auth.api.patch.mockRejectedValue({ status: 403 });
  await expect(saveDismissed(api, auth.user, true)).rejects.toMatchObject({ status: 403 });
  expect(localStorage.getItem(keys.dismissed)).toBeNull();
});

it.each([404, 501])('honors server dismissal and handles unavailable PATCH (%s) on reset', async status => {
  auth.api.get.mockResolvedValue(onboardingStatus(true));
  auth.api.patch.mockRejectedValue({ status });
  const view = mount();
  await waitFor(() => expect(view.container).toBeEmptyDOMElement());
  view.unmount();
  await saveDismissed(api, auth.user, true);
  expect(localStorage.getItem(keys.dismissed)).toBe('true');
  localStorage.setItem(keys.grant, 'true');
  await saveDismissed(api, auth.user, false);
  mount();
  expect(await screen.findByTestId('onboarding-step-grant')).toHaveAttribute('data-done', 'false');
});

it('does not probe through forbidden responses', async () => {
  auth.api.get.mockRejectedValue({ status: 403 });
  await expect(loadOnboarding(api)).rejects.toMatchObject({ status: 403 });
  expect(auth.api.get).toHaveBeenCalledTimes(1);
});
