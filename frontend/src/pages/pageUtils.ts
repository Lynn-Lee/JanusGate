import { useEffect, useRef, useState } from 'react';
import { App } from 'antd';
import type { ApiError } from '../api/client';
import { useAuth } from '../auth/AuthContext';
import { announceStatus } from '../components/LiveRegion';

export function getErrorMessage(error: unknown): string {
  if (error instanceof Error) {
    const apiError = error as Partial<ApiError>;
    return apiError.requestId ? `${error.message}（请求 ${apiError.requestId}）` : error.message;
  }
  return '请求失败';
}

export function useApiData<T>(loader: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [requestId, setRequestId] = useState<string>();
  const sequence = useRef(0);

  const reload = () => {
    const version = ++sequence.current;
    setRequestId(undefined);
    setLoading(true);
    setError('');
    loader()
      .then(value => {
        if (version === sequence.current) setData(value);
      })
      .catch((err: unknown) => {
        if (version !== sequence.current) return;
        setError(err instanceof Error ? err.message : getErrorMessage(err));
        setRequestId((err as ApiError)?.requestId);
      })
      .finally(() => {
        if (version === sequence.current) setLoading(false);
      });
  };

  useEffect(() => {
    reload();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  return { data, loading, error, requestId, reload };
}

export function useApiMessage() {
  const { message } = App.useApp();
  // E-3b：视觉 toast 之外同步播报到全局 aria-live 区，读屏可感知操作反馈。
  return {
    success: (text: string) => {
      announceStatus(text);
      void message.success(text);
    },
    error: (text: string) => {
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
