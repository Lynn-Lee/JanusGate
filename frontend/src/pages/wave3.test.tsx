import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import App from '../App';
import { fullPageAsyncTimeout } from '../test/warmPages';

fullPageAsyncTimeout();

const job = { id: 1, name: 'nightly', kind: 'adhoc', target_asset_ids: [1], adhoc_args: 'uptime', enabled: true,
  check_mode: true, interval_seconds: 300, extra_var_names: [], runas_account_id: null };
const execution = { id: 3, job_id: 1, message_id: 'run-3', status: 'completed', requested_by: '1', queued_at: null };
const list = (...items: unknown[]) => ({ items, total: items.length });
const user = { id: 1, username: 'admin', display_name: 'Admin', is_superuser: true, auth_type: 'local',
  menu_permissions: ['settings', 'tenancy', 'workflows', 'assets', 'sessions'] };

function mount(path: string, overrides: Record<string, unknown> = {}) {
  const fixtures: Record<string, unknown> = {
    '/auth/token/refresh': { access_token: 'test', refresh_token: 'test' },
    '/auth/me': user, '/auth/password/policy': { min_length: 10 },
    '/auth/apikeys': [{ id: 1, name: 'script', key_id: 'abcdefghijk', is_active: true }],
    'POST /auth/apikeys': { key_id: 'test-id', secret: 'once-only' },
    'POST /auth/2fa/setup': { secret: 'test-setup', provisioning_uri: 'otpauth://fixture' },
    '/auth/sessions': list({ sid: 'here', current: true, ip: '127.0.0.1' }, { sid: 'elsewhere', current: false, ip: '192.0.2.1' }),
    '/auth/passkeys/': list({ id: 4, name: 'Laptop' }),
    '/governance/preferences': { items: [{ key: 'theme', value: 'dark' }, { key: 'timezone', value: 'UTC' }] },
    '/assets/': [{ id: 1, name: 'web', is_active: true }],
    '/accounts/': list({ id: 5, username: 'ops', protocol: 'ssh', asset_id: 1 }),
    '/users/': list(user), '/job-center/jobs/': list(job), '/job-center/executions/': list(execution),
    '/job-center/executions/3': { ...execution, stdout: 'fixture output', stderr: 'message', exit_code: 0 },
    '/job-center/playbooks/': list({ id: 1, name: 'Deploy', filename: 'deploy.yml', content: '---\n- hosts: all' }),
    '/job-center/variables/': list({ id: 2, name: 'region', extra_vars: { region: 'east' } }),
    '/tenancy/organizations': list({ id: 'west', tenant_id: 'default', name: 'West', status: 'active', domain: null, quotas: null }),
    '/tenancy/teams': list({ id: 'ops', tenant_id: 'default', name: 'Operations', organization_id: 'west', status: 'active', quotas: null }),
    '/ssh-certificate-authorities/': list({ id: 5, name: 'Root CA', status: 'active', validity_seconds: 3600, public_key: 'pub' }),
    '/ssh-certificate-authorities/trust-bundle': list({ ca_id: 5, trusted_asset_ids: [1], public_key: 'pub' }),
    ...overrides
  };
  const calls: { url: string; body: unknown }[] = [];
  vi.stubGlobal('fetch', vi.fn(async (input: string, init?: RequestInit) => {
    const url = input.replace('/api/v1', '').split('?')[0];
    const name = (init?.method ?? 'GET') + ' ' + url;
    calls.push({ url: name, body: init?.body ? JSON.parse(String(init.body)) : null });
    const fixture = fixtures[name] ?? fixtures[url] ?? list();
    return fixture instanceof Response ? fixture.clone() : Response.json(fixture);
  }));
  history.pushState(null, '', path);
  render(<App />);
  return calls;
}

beforeEach(() => {
  localStorage.clear();
  localStorage.setItem('jg.locale', 'en-US');
});

const click = async (name: string) => userEvent.click((await screen.findAllByRole('button', { name }))[0]);
const dialog = async () => within(await screen.findByRole('dialog'));
const field = async (name: string, value: string) =>
  fireEvent.change(await screen.findByLabelText(name), { target: { value } });
async function option(name: string, value: string) {
  fireEvent.mouseDown(await screen.findByRole('combobox', { name }));
  fireEvent.click(await screen.findByText(value, { selector: '.ant-select-item-option-content' }));
}

it('loads roaming preferences and writes only the changed key', async () => {
  const calls = mount('/workspace/profile');
  await waitFor(() => expect(document.documentElement.dataset.theme).toBe('dark'));
  await option('Display Timezone', 'Asia/Shanghai');
  await waitFor(() => expect(calls).toContainEqual({ url: 'PUT /governance/preferences',
    body: { items: [{ key: 'timezone', value: 'Asia/Shanghai' }] } }));
  expect(localStorage.getItem('jg.timezone')).toBe('Asia/Shanghai');
});

it('uses tenant password length and sends only the required fields', async () => {
  const calls = mount('/workspace/profile?tab=password');
  await field('Current Password', 'old');
  await field('New Password', 'short');
  await field('Confirm New Password', 'different');
  await click('Save');
  expect(await screen.findByText('Passwords do not match')).toBeVisible();
  expect(screen.getByText('At least 10 characters')).toBeVisible();
  await field('New Password', 'test-password');
  await field('Confirm New Password', 'test-password');
  await click('Save');
  await waitFor(() => expect(calls).toContainEqual({ url: 'POST /auth/password/change',
    body: { old_password: 'old', new_password: 'test-password' } }));
});

it('does not offer local password changes to directory users', async () => {
  const calls = mount('/workspace/profile?tab=password', { '/auth/me': { ...user, auth_type: 'ldap' } });
  expect(await screen.findByText(/managed by ldap/)).toBeVisible();
  expect(calls.some(call => call.url.includes('/password'))).toBe(false);
});

it.each([['2fa', 0], ['sms-mfa', 1], ['email-mfa', 2]] as const)('verifies %s before updating status', async (path, index) => {
  const calls = mount('/workspace/profile?tab=mfa');
  await userEvent.click((await screen.findAllByRole('button', { name: 'Set Up' }))[index]);
  if (!index) expect(await screen.findByText('test-setup')).toBeVisible();
  await field('Six-digit code', '123456');
  await click('OK');
  await waitFor(() => expect(calls).toContainEqual({ url: 'POST /auth/' + path + (index ? '/enable' : '/verify'),
    body: index ? { code: '123456' } : { totp_code: '123456' } }));
  await click('Disable');
  expect(await screen.findByText(/Disabling MFA/)).toBeVisible();
  expect(calls.some(call => call.url.endsWith('/disable'))).toBe(false);
});

it('reveals an API key exactly once and masks the list', async () => {
  const calls = mount('/workspace/profile?tab=apikeys');
  expect(await screen.findByText('abcdefgh…')).toBeVisible();
  await click('Create API Key');
  await field('Name', 'fixture');
  await click('OK');
  expect(await screen.findByText('test-id:once-only')).toBeVisible();
  expect(JSON.stringify(localStorage)).not.toContain('once-only');
  await userEvent.click((await dialog()).getAllByRole('button', { name: 'Close' }).at(-1)!);
  await waitFor(() => expect(screen.queryByText('test-id:once-only')).toBeNull());
  await click('Revoke');
  await field('Reason', 'retired');
  await click('Confirm');
  await waitFor(() => expect(calls.some(call => call.url === 'DELETE /auth/apikeys/abcdefghijk')).toBe(true));
});

it('keeps deletion available without a WebAuthn authenticator', async () => {
  vi.stubGlobal('PublicKeyCredential', undefined);
  const calls = mount('/workspace/profile?tab=keys');
  expect(await screen.findByText('Laptop')).toBeVisible();
  expect(screen.getByRole('button', { name: 'Register Passkey' })).toBeDisabled();
  await click('Delete');
  await field('Reason', 'removed');
  await click('Confirm');
  await waitFor(() => expect(calls.some(call => call.url === 'DELETE /auth/passkeys/4')).toBe(true));
});

it('revokes a different device while keeping this session', async () => {
  const calls = mount('/workspace/profile?tab=sessions');
  expect(await screen.findByText('Current session')).toBeVisible();
  expect(screen.getAllByRole('button', { name: 'Revoke' })).toHaveLength(1);
  await click('Revoke');
  await field('Reason', 'lost device');
  await click('Confirm');
  await waitFor(() => expect(calls.some(call => call.url === 'POST /auth/sessions/elsewhere/revoke')).toBe(true));
});

it('opens job details and reads the selected output stream', async () => {
  mount('/console/jobs');
  await click('nightly');
  expect(await screen.findByText('run-3')).toBeVisible();
  await userEvent.click((await dialog()).getByRole('button', { name: 'View Details' }));
  expect(await screen.findByText(/fixture output/)).toBeVisible();
  expect(screen.getByText('message')).toBeVisible();
});

it('validates JSON objects in the variable editor', async () => {
  const calls = mount('/console/jobs?tab=variables');
  await click('Edit');
  await field('JSON', '[1]');
  await click('Save');
  expect(await screen.findByText('Enter a valid JSON object')).toBeVisible();
  await field('JSON', '{"stage":"dev"}');
  await click('Save');
  await waitFor(() => expect(calls).toContainEqual({ url: 'PATCH /job-center/variables/2',
    body: { name: 'region', extra_vars: { stage: 'dev' } } }));
});

it('previews YAML and edits a playbook', async () => {
  const calls = mount('/console/jobs?tab=playbooks');
  await click('Preview');
  expect(await screen.findByText(/hosts: all/)).toBeVisible();
  await userEvent.click((await dialog()).getByRole('button', { name: 'Close' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  await click('Edit');
  await field('Filename', 'next.yml');
  await click('Save');
  await waitFor(() => expect(calls.some(call => call.url === 'PATCH /job-center/playbooks/1')).toBe(true));
});

it('submits the original organization ID when slug checking is unavailable', async () => {
  const calls = mount('/console/tenancy', { '/tenancy/check-slug': new Response(null, { status: 404 }) });
  await click('New Organization');
  await field('ID', 'East');
  await field('Name', 'East office');
  await click('Save');
  await waitFor(() => expect(calls).toContainEqual({ url: 'POST /tenancy/organizations',
    body: { id: 'East', name: 'East office' } }));
  expect(calls.some(call => call.url === 'GET /tenancy/check-slug')).toBe(true);
});

it('selects an organization and team before creating a project', async () => {
  const calls = mount('/console/tenancy?tab=projects', {
    '/tenancy/check-slug': { scope: 'project', slug: 'App!', normalized_slug: 'app', available: true, reason: null }
  });
  await click('New Project');
  await field('ID', 'App!');
  await field('Name', 'App');
  await option('Organizations', 'West');
  await option('Teams', 'Operations');
  await click('Save');
  await waitFor(() => expect(fetch).toHaveBeenCalledWith(
    '/api/v1/tenancy/check-slug?scope=project&slug=App%21&organization_id=west&team_id=ops', expect.anything()));
  await waitFor(() => expect(calls).toContainEqual({ url: 'POST /tenancy/projects',
    body: { id: 'app', name: 'App', organization_id: 'west', team_id: 'ops' } }));
});

it('rejects empty edits and clears the domain without rewriting reordered quotas', async () => {
  const org = { id: 'west', tenant_id: 'default', name: 'West', status: 'active', domain: 'west.test', quotas: { users: 1, assets: 2 } };
  const calls = mount('/console/tenancy', { '/tenancy/organizations': list(org),
    'PATCH /tenancy/organizations/west': { ...org, domain: null } });
  await click('Edit');
  await field('Quotas (JSON)', '{"assets":2,"users":1}');
  await click('Save');
  expect(await screen.findByText('No changes to save')).toBeVisible();
  expect(calls.some(call => call.url.startsWith('PATCH /tenancy'))).toBe(false);
  await field('Domain', '');
  await click('Save');
  await waitFor(() => expect(calls).toContainEqual({ url: 'PATCH /tenancy/organizations/west', body: { domain: null } }));
});

it('audits suspended projects without sending parent IDs or an organization domain', async () => {
  const project = { id: 'app', tenant_id: 'default', organization_id: 'west', team_id: null, name: 'Portal', status: 'active', quotas: null };
  const calls = mount('/console/tenancy?tab=projects', { '/tenancy/projects': list(project),
    'PATCH /tenancy/projects/app': { ...project, status: 'suspended' } });
  await click('Edit');
  await option('Status', 'Suspended');
  await click('Save');
  expect(await screen.findByRole('button', { name: 'Confirm' })).toBeDisabled();
  await field('Reason', ' policy change ');
  await click('Confirm');
  await waitFor(() => expect(calls).toContainEqual({ url: 'PATCH /tenancy/projects/app',
    body: { status: 'suspended', audit_reason: 'policy change' } }));
});

it('requires the exact authority name to disable a CA', async () => {
  const calls = mount('/console/ssh-ca');
  await click('Disable CA');
  const modal = await dialog();
  expect(modal.getByRole('button', { name: 'Confirm' })).toBeDisabled();
  for (const input of modal.getAllByRole('textbox')) fireEvent.change(input, { target: { value: 'Root CA' } });
  await click('Confirm');
  await waitFor(() => expect(calls.some(call => call.url === 'POST /ssh-certificate-authorities/5/disable')).toBe(true));
});

it('selects only trusted assets and matching accounts for issuance', async () => {
  const calls = mount('/console/ssh-ca?tab=certificates');
  await click('Issue Certificate');
  await option('CA', 'Root CA');
  await option('Asset', 'web');
  await option('Account', 'ops');
  await field('Principal', 'ops');
  await field('Public Key', 'fixture');
  await click('Save');
  await waitFor(() => expect(calls.some(call => call.url === 'POST /ssh-certificates/')).toBe(true));
});

it('creates a command job with asset selections, then edits it', async () => {
  const calls = mount('/console/jobs');
  await click('New Job');
  await field('Job name', 'uptime');
  await option('Type', 'Ad-hoc Command');
  await field('Command', 'uptime');
  await option('Target assets', 'web');
  await click('Save');
  await waitFor(() => expect(calls.find(call => call.url === 'POST /job-center/jobs/')?.body)
    .toMatchObject({ name: 'uptime', kind: 'adhoc', target_asset_ids: [1], playbook_id: null, enabled: true }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  const row = await screen.findByRole('row', { name: /nightly/ });
  await userEvent.click(within(row).getByRole('button', { name: 'More actions' }));
  await userEvent.click(await screen.findByRole('menuitem', { name: 'Edit' }));
  await field('Job name', 'edited');
  await click('Save');
  await waitFor(() => expect(calls.find(call => call.url === 'PATCH /job-center/jobs/1')?.body)
    .toMatchObject({ name: 'edited', interval_seconds: 300, check_mode: true }));
}, 12000);

it.each([['Disable', 'PATCH'], ['Delete', 'DELETE']])('confirms job %s first', async (name, method) => {
  const calls = mount('/console/jobs');
  const row = await screen.findByRole('row', { name: /nightly/ });
  await userEvent.click(within(row).getByRole('button', { name: 'More actions' }));
  await userEvent.click(await screen.findByRole('menuitem', { name }));
  const url = method + ' /job-center/jobs/1';
  expect(calls.some(call => call.url === url)).toBe(false);
  if (method === 'DELETE') await field('Reason', 'approved');
  else expect(screen.queryByLabelText('Reason')).toBeNull();
  await click('Confirm');
  await waitFor(() => expect(calls.some(call => call.url === url)).toBe(true));
});

it('filters the execution list and shows the audit link when no output is available', async () => {
  mount('/console/jobs?tab=executions', { '/job-center/executions/3': { ...execution, stdout: null, stderr: null } });
  await option('Job name', 'nightly');
  await option('Status', 'Succeeded');
  await click('View Details');
  expect(await screen.findByRole('link', { name: 'View Job Audit Logs' })).toHaveAttribute('href', '/console/audits?tab=job');
});

it.each([['saml', 'SSO URL', 'sso_url'], ['cas', 'Server URL', 'server_url']])('updates %s settings without copying read-only fields', async (provider, label, key) => {
  const uri = '/auth/' + provider + '/settings';
  const calls = mount('/console/settings?section=sso', { [uri]: { enabled: false, display_name: 'Login', callback_url: 'callback' } });
  await userEvent.click(await screen.findByRole('tab', { name: provider === 'saml' ? 'SAML 2.0' : 'CAS' }));
  await field(label, 'https://id.example.com/login');
  if (provider === 'saml') await field('IdP Entity ID', 'urn:test:idp');
  await click('Save');
  await waitFor(() => expect(calls.find(call => call.url === 'PUT ' + uri)?.body)
    .toEqual({ enabled: false, display_name: 'Login', [key]: 'https://id.example.com/login',
      ...(provider === 'saml' ? { idp_entity_id: 'urn:test:idp' } : {}) }));
});

it('registers a discoverable passkey via the browser ceremony', async () => {
  const mock = vi.fn().mockResolvedValue({ type: 'public-key', rawId: new ArrayBuffer(12), response: {
    clientDataJSON: new ArrayBuffer(4), getPublicKey: () => new ArrayBuffer(4), getAuthenticatorData: () => new ArrayBuffer(4)
  } });
  vi.stubGlobal('PublicKeyCredential', class {});
  Object.defineProperty(navigator, 'credentials', { configurable: true, value: { create: mock } });
  try {
    const calls = mount('/workspace/profile?tab=keys', {
      'POST /auth/passkeys/register/options': { challenge_id: 'web-test', challenge: 'YWJj', rp_id: 'localhost' }
    });
    await click('Register Passkey');
    await field('Name', 'New key');
    await click('OK');
    await waitFor(() => expect(calls.find(call => call.url === 'POST /auth/passkeys/register')?.body)
      .toMatchObject({ name: 'New key', challenge_id: 'web-test' }));
    expect(mock.mock.calls[0][0].publicKey.authenticatorSelection).toEqual({ residentKey: 'required', userVerification: 'required' });
  } finally {
    Reflect.deleteProperty(navigator, 'credentials');
    vi.unstubAllGlobals();
  }
});
