import { useEffect } from 'react';
import { useSearchParams } from 'react-router-dom';

type Values = Record<string, string | number | null | undefined>;

export function useUrlFilters(allowed: Record<string, string[]> = {}) {
  const [params, replace] = useSearchParams();
  const clean = new URLSearchParams(params);
  for (const [key, choices] of Object.entries(allowed)) {
    if (clean.has(key) && !choices.includes(clean.get(key)!)) clean.delete(key);
  }
  for (const key of ['page', 'size']) {
    const n = Number(clean.get(key));
    if (clean.has(key) && (!Number.isSafeInteger(n) || n < 1 || n > (key === 'size' ? 100 : 1000000))) clean.delete(key);
  }
  const canonical = clean.toString();
  useEffect(() => {
    if (canonical !== params.toString()) replace(canonical, { replace: true });
  }, [params, canonical, replace]);

  function update(values: Values) {
    const next = new URLSearchParams(clean);
    for (const [key, value] of Object.entries(values)) {
      if (!value || (key === 'page' && value === 1)) next.delete(key);
      else next.set(key, String(value));
    }
    replace(next, { replace: true });
  }
  const filter = (key: string) => (value?: string | number) => update({ [key]: value, page: 1 });
  return {
    params: clean, update, filter, q: clean.get('q') ?? '', page: Number(clean.get('page')) || 1,
    pagination: {
      current: Number(clean.get('page')) || 1, pageSize: Number(clean.get('size')) || 20,
      onChange: (page: number, size: number) => update({ page, size })
    }
  };
}
