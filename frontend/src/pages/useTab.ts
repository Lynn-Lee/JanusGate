import { useSearchParams } from 'react-router-dom';

export function useTab<const T extends string>(keys: readonly T[]) {
  const [params, update] = useSearchParams();
  const active = keys.find(key => key === params.get('tab')) ?? keys[0];
  const change = (tab: string) => update(previous => {
    const next = new URLSearchParams(previous);
    next.set('tab', tab);
    return next;
  });
  return [active, change] as const;
}
