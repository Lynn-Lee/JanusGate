import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { AuthProvider } from '../auth/AuthContext';
import { UserSelect } from './UserSelect';

const directory = {
  items: [
    { id: 2, username: 'alice', display_name: '爱丽丝' },
    { id: 3, username: 'bob', display_name: '' },
    { id: 4, username: 'cara', display_name: '卡拉' }
  ],
  total: 3
};

function installFetch() {
  const calls: string[] = [];
  const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
    const url = String(input);
    calls.push(url);
    if (url.endsWith('/api/v1/auth/token/refresh')) {
      return Response.json({ access_token: 'token-1', refresh_token: 'refresh-1' });
    }
    if (url.endsWith('/api/v1/auth/me')) {
      return Response.json({ id: 1, username: 'admin', is_superuser: true, permissions: ['admin'] });
    }
    if (url.includes('/api/v1/users/')) return Response.json(directory);
    return Response.json({ items: [], total: 0 });
  });
  return { fetchMock, calls };
}

beforeEach(() => {
  localStorage.clear();
  vi.restoreAllMocks();
});

describe('UserSelect', () => {
  it('loads the full directory and labels users with display names', async () => {
    const { fetchMock, calls } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    const onChange = vi.fn();
    render(
      <AuthProvider>
        <UserSelect onChange={onChange} placeholder="挑选用户" />
      </AuthProvider>
    );

    await waitFor(() => expect(calls.some((url) => url.includes('/api/v1/users/?limit=200&offset=0'))).toBe(true));
    await userEvent.click(screen.getByRole('combobox'));
    expect(await screen.findByTitle('alice（爱丽丝）')).toBeInTheDocument();
    expect(screen.getByTitle('bob')).toBeInTheDocument();

    await userEvent.click(screen.getByTitle('alice（爱丽丝）'));
    await waitFor(() => expect(onChange).toHaveBeenCalledWith('2', expect.anything()));
  });

  it('filters options by username as the user types', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    render(
      <AuthProvider>
        <UserSelect />
      </AuthProvider>
    );

    const combobox = await screen.findByRole('combobox');
    await userEvent.click(combobox);
    await screen.findByTitle('alice（爱丽丝）');
    await userEvent.type(combobox, 'car');
    await waitFor(() => expect(screen.queryByTitle('alice（爱丽丝）')).not.toBeInTheDocument());
    expect(screen.getByTitle('cara（卡拉）')).toBeInTheDocument();
  });

  it('supports multiple selection', async () => {
    const { fetchMock } = installFetch();
    vi.stubGlobal('fetch', fetchMock);
    const onChange = vi.fn();
    render(
      <AuthProvider>
        <UserSelect mode="multiple" onChange={onChange} />
      </AuthProvider>
    );

    await userEvent.click(await screen.findByRole('combobox'));
    await userEvent.click(await screen.findByTitle('alice（爱丽丝）'));
    await userEvent.click(screen.getByTitle('bob'));
    await waitFor(() => expect(onChange).toHaveBeenLastCalledWith(['2', '3'], expect.anything()));
  });
});