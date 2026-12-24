import { App } from 'antd';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, expect, it, vi } from 'vitest';
import { I18nProvider } from '../../i18n';
import { AccountFormDrawer } from './AccountFormDrawer';
import type { Account } from '../types';

const { api, confirm, saved } = vi.hoisted(() => ({
  api: { get: vi.fn(), post: vi.fn(), patch: vi.fn() }, confirm: vi.fn(), saved: vi.fn()
}));
vi.mock('../../auth/AuthContext', () => ({ useAuth: () => ({ api }) }));
vi.mock('../../hooks/useConfirm', () => ({ useConfirm: () => ({ confirmAudited: confirm }) }));

beforeEach(() => {
  vi.resetAllMocks();
  localStorage.setItem('jg.locale', 'en-US');
  confirm.mockImplementation(({ onConfirm }) => onConfirm({ reason: 'change' }));
});

async function open(edit = false, external = false, secretId = 'secret-previous', overrides: Partial<Account> = {}) {
  api.get.mockImplementation(async (path: string) => path.includes('vault-capabilities')
    ? { vault_provider: external ? 'http' : 'local', supports_inline_secret: !external } : path.includes('/ungrouped-assets?') ? { items: [{ id: 1, name: 'Test host', address: 'test' }], total: 1 } : { items: [] });
  const account = { id: 7, username: 'ops', asset_id: 1, protocol: 'ssh', credential_type: 'password',
    secret_id: secretId, status: 'active', rotation_policy: 'manual', ...overrides } as Account;
  render(<App><I18nProvider><AccountFormDrawer saved={saved} close={vi.fn()} account={edit ? account : null} /></I18nProvider></App>);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled());
  if (!edit) {
    fireEvent.mouseDown(document.querySelector('#asset_id')!);
    await userEvent.click(await screen.findByText('Test host · test'));
    fireEvent.change(document.querySelector('#username')!, { target: { value: 'ops' } });
  }
}
const submit = () => userEvent.click(screen.getByRole('button', { name: 'Save' }));

it('sends inline password verbatim and clears secrets after saving', async () => {
  await open();
  const input = screen.getByPlaceholderText('Enter target account password');
  expect(input).toHaveAttribute('autocomplete', 'new-password');
  fireEvent.change(input, { target: { value: '  test-opaque  ' } });
  await submit();
  await waitFor(() => expect(saved).toHaveBeenCalled());
  const payload = api.post.mock.calls[0][1];
  expect(payload).toMatchObject({ credential_type: 'password', credential_source: 'inline', credential_secret: '  test-opaque  ' });
  expect(payload).not.toHaveProperty('secret_id');
  expect(screen.queryByDisplayValue('  test-opaque  ')).toBeNull();
});

it.each([['Z9x2', 'secret_••••'], ['secret-previous', 'secret_••••ious']])(
  'masks the stored reference %s on edit', async (id, masked) => {
    await open(true, false, id);
    expect(screen.getByText(masked)).toBeVisible();
    expect(document.body).not.toHaveTextContent(id);
  }
);

it('keeps credentials on edit and requires a replacement after a type change', async () => {
  await open(true);
  expect(screen.queryByDisplayValue('secret-previous')).toBeNull();
  expect(screen.queryByPlaceholderText('Enter target account password')).toBeNull();
  await submit();
  await waitFor(() => expect(api.patch).toHaveBeenCalled());
  expect(api.patch.mock.calls[0][1]).not.toHaveProperty('secret_id');
  expect(api.patch.mock.calls[0][1]).not.toHaveProperty('credential_type');
  expect(api.patch.mock.calls[0][1]).not.toHaveProperty('status');
  expect(confirm).not.toHaveBeenCalled();
  fireEvent.mouseDown(document.querySelector('#credential_type')!);
  await userEvent.click(await screen.findByText('Private key'));
  const input = await screen.findByPlaceholderText(/Paste private key/);
  fireEvent.change(input, { target: { value: 'incomplete' } });
  await submit();
  expect(await screen.findByText(/Invalid key format/)).toBeVisible();
  const pem = '-----BEGIN ENCRYPTED PRIVATE KEY-----\r\nYWJj\r\n-----END ENCRYPTED PRIVATE KEY-----';
  const picker = document.querySelector<HTMLInputElement>('input[type=file]')!;
  expect(picker).toHaveClass('jg-file-input');
  expect(picker).not.toHaveAttribute('aria-label');
  await userEvent.upload(picker, new File(['z'.repeat(65537)], 'large.pem'));
  expect(await screen.findByText('Private key file must not exceed 64 KB')).toBeVisible();
  await userEvent.upload(picker, new File([pem], 'id_ed25519'));
  await waitFor(() => expect(input).toHaveValue(pem.replaceAll('\r', '')));
  expect(await screen.findByText(/Encrypted key detected/)).toBeVisible();
  fireEvent.change(document.querySelector('#passphrase')!, { target: { value: ' phrase ' } });
  await submit();
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[1][2]).toBe('change');
  expect(api.patch.mock.calls[1][1]).toMatchObject({
    credential_type: 'private_key', credential_secret: pem.replaceAll('\r', ''), passphrase: ' phrase '
  });
});

it('requires a reason to disable an account without replacing credentials', async () => {
  await open(true);
  fireEvent.mouseDown(document.querySelector('#status')!);
  await userEvent.click(await screen.findByText('Disabled'));
  await submit();
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  expect(api.patch).toHaveBeenCalledWith('/api/v1/accounts/7', expect.objectContaining({ status: 'inactive' }), 'change');
});

it.each([true, false])('audits switching short-lived tokens from %s but omits unchanged flags', async enabled => {
  await open(true, false, 'secret-previous', { protocol: 'k8s', use_token_request: enabled, token_ttl_seconds: 900 });
  await submit();
  await waitFor(() => expect(api.patch).toHaveBeenCalledTimes(1));
  expect(api.patch.mock.calls[0][1]).not.toHaveProperty('use_token_request');
  expect(confirm).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole('switch'));
  await submit();
  await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1));
  expect(api.patch).toHaveBeenLastCalledWith('/api/v1/accounts/7', expect.objectContaining({ use_token_request: !enabled }), 'change');
});

it('defaults external Vault to references and masks server errors', async () => {
  await open(false, true);
  const ref = document.querySelector('#secret_id')!;
  fireEvent.change(ref, { target: { value: 'wrong id' } });
  await submit();
  expect(api.post).not.toHaveBeenCalled();
  fireEvent.change(ref, { target: { value: 'vault:prod/ops' } });
  api.post.mockRejectedValueOnce(Object.assign(new Error('never-render-this'), { requestId: 'req-42' }));
  await submit();
  expect(await screen.findByText(/req-42/)).toBeVisible();
  expect(document.body).not.toHaveTextContent('never-render-this');
  expect(api.post.mock.calls[0][1]).toMatchObject({ credential_source: 'vault_ref', secret_id: 'vault:prod/ops' });
  expect(api.post.mock.calls[0][1]).not.toHaveProperty('credential_secret');
});
