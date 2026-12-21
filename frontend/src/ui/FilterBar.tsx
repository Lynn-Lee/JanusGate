import type { ReactNode } from 'react';

export function FilterBar({ children, label }: { children: ReactNode; label: string }) {
  return <div role="group" aria-label={label} className="jg-row">{children}</div>;
}
