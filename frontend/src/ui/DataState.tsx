import { InboxOutlined } from '@ant-design/icons';
import { Alert, Button, Skeleton } from 'antd';
import { CopyId } from './CopyId';
import { useI18n } from '../i18n';
import type { ReactNode } from 'react';

export type DataStateProps =
  | {
      variant: 'loading';
      layout?: 'table' | 'card' | 'detail';
      rows?: number;
      srLabel?: string;
    }
  | {
      variant: 'empty';
      icon?: ReactNode;
      title: string;
      description?: string;
      action?: ReactNode;
      compact?: boolean;
    }
  | {
      variant: 'error';
      title?: string;
      message: ReactNode;
      requestId?: string;
      onRetry?: () => void;
    };

export function RequestId({ value }: { value: string }) {
  const { t } = useI18n();
  return (
    <div className="jg-request-id">
      <span className="jg-mono">{t('common.state.requestId')}: {value}</span><CopyId id={value} />
    </div>
  );
}

export function DataState(props: DataStateProps) {
  const { t } = useI18n();
  if (props.variant === 'error') {
    return <Alert type="error" showIcon message={props.title ?? t('common.state.error')}
      description={<>{props.message}{props.requestId && <RequestId value={props.requestId} />}</>}
      action={props.onRetry && <Button onClick={props.onRetry}>{t('common.actions.retry')}</Button>} />;
  }
  if (props.variant === 'empty') {
    return (
      <div role="status" className="jg-empty" data-compact={props.compact}>
        <span aria-hidden>{props.icon ?? <InboxOutlined />}</span>
        <strong>{props.title}</strong>
        {props.description && <div>{props.description}</div>}
        {props.action}
      </div>
    );
  }
  const { layout = 'detail', rows, srLabel } = props;
  return (
    <div role="status" aria-live="polite">
      <span className="jg-visually-hidden">{srLabel ?? t('common.state.loading')}</span>
      <div className={layout === 'detail' ? undefined : 'jg-skeleton-' + layout} aria-hidden>
        {layout === 'table' ? Array.from({ length: 1 + (rows ?? 5) }, (_, row) => (
          <div key={row}>{[0, 1, 2, 3].map(i => <Skeleton.Input active block size="small" key={i} />)}</div>
        )) : Array.from({ length: layout === 'card' ? 3 : 1 }, (_, i) => (
          <Skeleton key={i} active title={{ width: '36%' }} paragraph={{ rows: rows ?? (layout === 'detail' ? 6 : 3) }} />
        ))}
      </div>
    </div>
  );
}
