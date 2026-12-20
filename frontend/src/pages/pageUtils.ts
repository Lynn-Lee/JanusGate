import { useEffect, useRef, useState } from 'react';
import { App } from 'antd';
import type { ApiError } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import { announceStatus } from '../components/LiveRegion';
import { translator, useI18n, type Locale } from '../i18n';
import { errorText } from '../i18n/errors';

export function getErrorMessage(error: unknown, locale: Locale): string {
  const apiError: Partial<ApiError> = error instanceof Error ? error : { message: typeof error === 'string' ? error : undefined };
  const message = errorText(apiError, locale);
  return apiError.requestId ? translator(locale)('errors.api.request', { message, id: apiError.requestId }) : message;
}

export function useApiError() {
  const { locale } = useI18n();
  const [failure, setFailure] = useState<unknown>();
  return [failure ? getErrorMessage(failure, locale) : '', setFailure] as const;
}

export function useApiData<T>(loader: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const { locale } = useI18n();
  const [failure, setFailure] = useState<Partial<ApiError>>();
  const sequence = useRef(0);

  const reload = () => {
    const version = ++sequence.current;
    setLoading(true);
    setFailure(undefined);
    loader()
      .then(value => {
        if (version === sequence.current) setData(value);
      })
      .catch((err: unknown) => {
        if (version !== sequence.current) return;
        setFailure(err instanceof Error ? err : {});
      })
      .finally(() => {
        if (version === sequence.current) setLoading(false);
      });
  };

  useEffect(() => {
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return { data, loading, failure, error: failure ? errorText(failure, locale) : '', requestId: failure?.requestId, reload };
}

export function useApiMessage() {
  const { message } = App.useApp();
  const { locale } = useI18n();
  // E-3b：视觉 toast 之外同步播报到全局 aria-live 区，读屏可感知操作反馈。
  return {
    success: (text: string) => {
      announceStatus(text);
      void message.success(text);
    },
    error: (error: unknown) => {
      const text = getErrorMessage(error, locale);
      announceStatus(text);
      void message.error(text);
    }
  };
}

export function useSessionCache() {
  const { user } = useAuth();
  const key = `janusgate-console-sessions:${user?.id ?? 'anonymous'}`;

  const read = () => {
    try {
      return JSON.parse(localStorage.getItem(key) || '[]') as import('./types').SessionRecord[];
    } catch {
      return [];
    }
  };
  const write = (items: import('./types').SessionRecord[]) => localStorage.setItem(key, JSON.stringify(items));
  return { read, write };
}
