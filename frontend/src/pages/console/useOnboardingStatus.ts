import { useState } from 'react';
import type { ApiClient, ApiError } from '../../api/client';
import { useAuth, type UserMe } from '../../auth/AuthContext';
import { useApiData, useApiMessage } from '../pageUtils';
import type { OnboardingStatus } from '../types';

const base = '/api/v1/console/onboarding/';
const unavailable = (error: unknown) => [404, 501].includes((error as ApiError)?.status);

export function guideKeys(user: UserMe) {
  const suffix = '.' + (user.tenant_id ?? 'default') + '.' + user.id;
  return {
    dismissed: 'jg.onboarding.dismissed' + suffix,
    collapsed: 'jg.onboarding.collapsed' + suffix,
    grant: 'jg.onboarding.grant' + suffix
  };
}

export async function saveDismissed(api: ApiClient, user: UserMe, dismissed: boolean) {
  const keys = guideKeys(user);
  localStorage.setItem(keys.dismissed, String(dismissed));
  if (!dismissed) {
    localStorage.removeItem(keys.collapsed);
    localStorage.removeItem(keys.grant);
  }
  try {
    await api.post(base + 'dismiss', { dismissed });
    if (!dismissed) localStorage.removeItem(keys.dismissed);
  } catch (error) {
    if (!unavailable(error)) throw error;
  }
}

const probes = { asset: 'admin/assets', account: 'accounts', connect: 'sessions' };
type Probe = keyof typeof probes;

async function probe(api: ApiClient, step: Probe) {
  const page = await api.get<{ total?: number; items: unknown[] } | unknown[]>('/api/v1/' + probes[step] + '/?limit=1');
  return (Array.isArray(page) ? page.length : page.total ?? page.items.length) > 0;
}

export async function loadOnboarding(api: ApiClient): Promise<OnboardingStatus> {
  try {
    const status = await api.get<OnboardingStatus>(base + 'status');
    if (typeof status?.has_asset === 'boolean') return status;
  } catch (error) {
    if (!unavailable(error)) throw error;
  }
  const results = await Promise.allSettled([probe(api, 'asset'), probe(api, 'account'), probe(api, 'connect')]);
  const [has_asset, has_account, has_session] = results.map(r => r.status === 'fulfilled' ? r.value : undefined);
  return { has_asset, has_account, has_session };
}

export function useOnboardingStatus(user: UserMe, revision = 0) {
  const { api } = useAuth();
  const message = useApiMessage();
  const keys = guideKeys(user);
  const [hidden, hide] = useState(() => localStorage.getItem(keys.dismissed));
  const [collapsed, collapse] = useState(() => localStorage.getItem(keys.collapsed) === 'true');
  const [grant, check] = useState(() => localStorage.getItem(keys.grant) === 'true');
  const query = useApiData(() => hidden === 'true' ? Promise.resolve(null) : loadOnboarding(api),
    [user.tenant_id, user.id, user.active_organization_id, revision, hidden]);
  const [retries, setRetries] = useState<Partial<Record<Probe, { source: typeof query.data; value?: boolean }>>>({});
  const retry = async (step: Probe) => {
    const source = query.data;
    setRetries(prev => ({ ...prev, [step]: { source } }));
    try {
      const value = await probe(api, step);
      setRetries(prev => ({ ...prev, [step]: { source, value } }));
    } catch (error) {
      setRetries(prev => ({ ...prev, [step]: undefined }));
      message.error(error);
    }
  };
  const result = (step: Probe) => retries[step]?.source === query.data ? retries[step] : undefined;
  return {
    ...query, collapsed, grant, retry, result,
    dismissed: hidden === 'true' || (hidden === null && query.data?.dismissed),
    toggle() {
      localStorage.setItem(keys.collapsed, String(!collapsed));
      collapse(!collapsed);
    },
    manual(value: boolean) {
      localStorage.setItem(keys.grant, String(value));
      check(value);
    },
    dismiss() {
      hide('true');
      void saveDismissed(api, user, true).catch(message.error);
    }
  };
}
