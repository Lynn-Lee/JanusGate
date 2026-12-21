/** @deprecated Use ui/DataState directly. */
import { DataState, type DataStateProps } from '../ui/DataState';

export function LoadingState({ title }: { title?: string }) {
  return <DataState variant="loading" srLabel={title} />;
}

export function ErrorState(props: Omit<Extract<DataStateProps, { variant: 'error' }>, 'variant'>) {
  return <DataState variant="error" {...props} />;
}

export function EmptyState(props: Omit<Extract<DataStateProps, { variant: 'empty' }>, 'variant'>) {
  return <DataState variant="empty" {...props} />;
}
