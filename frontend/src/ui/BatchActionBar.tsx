import { Button, Divider, Tag, Tooltip } from 'antd';
import type { ReactNode } from 'react';
import { useI18n } from '../i18n';

const maxBatchSize = 100;

export type BatchAction = {
  key: string; label: string; danger?: boolean; disabled?: boolean; onClick: () => void;
};

export function BatchActionBar({ count, eligible = count, busy, clear, actions, children }: {
  count: number; eligible?: number; busy?: string; clear: () => void; actions: BatchAction[]; children?: ReactNode
}) {
  const { t } = useI18n();
  if (!count || !actions.length) return null;
  const overLimit = eligible > maxBatchSize;
  return <div className="jg-batch-bar" data-testid="batch-action-bar" aria-busy={!!busy}>
    <strong className="jg-tabular">{t('common.batch.selectedCount', { count })}</strong>
    <Button type="link" disabled={!!busy} onClick={clear}>{t('common.batch.clear')}</Button>
    <Divider type="vertical" />
    {eligible < count && <Tag>{t('common.batch.eligibleHint', { eligible, skipped: count - eligible })}</Tag>}
    {overLimit && <span role="alert">{t('common.batch.overLimit', { limit: maxBatchSize })}</span>}
    {children}
    {actions.map(action => <Tooltip key={action.key} title={!eligible && t('common.batch.unavailable')}>
      <Button data-testid={'batch-action-' + action.key} danger={action.danger}
        disabled={!eligible || overLimit || !!busy || action.disabled} loading={busy === action.key} onClick={action.onClick}>
        {action.label}
      </Button>
    </Tooltip>)}
  </div>;
}
