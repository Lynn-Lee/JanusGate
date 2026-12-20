import type { ReactNode } from 'react';
import { DataState } from '../ui';
import type { QueryState } from './queries';

export function QueryBlock({ query, children, layout = 'detail', rows = 4 }: {
  query: QueryState; children: ReactNode; layout?: 'detail' | 'card' | 'table'; rows?: number
}) {
  if (query.error) return <DataState variant="error" message={query.error} requestId={query.requestId} onRetry={query.reload} />;
  if (query.loading && query.data === null) return <DataState variant="loading" layout={layout} rows={rows} />;
  return <>{children}</>;
}
