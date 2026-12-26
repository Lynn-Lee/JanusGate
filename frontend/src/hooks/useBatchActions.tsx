import { App, Tooltip } from 'antd';
import type { TableProps } from 'antd';
import { useState, type Key, type ReactNode } from 'react';
import { useAuth } from '../auth/AuthContext';
import { useI18n } from '../i18n';
import { useApiMessage } from '../pages/pageUtils';
import { BatchActionBar } from '../ui/BatchActionBar';
import { RequestId } from '../ui';
import { runBatch, type BatchResult } from './runBatch';
import { useConfirm } from './useConfirm';

type Operation<T> = {
  key: 'move' | 'test' | 'delete' | 'terminate' | 'approve' | 'reject';
  endpoint?: string; danger?: boolean; disabled?: boolean; description: string;
  single: (row: T, reason: string) => Promise<unknown>;
};

export function useBatchActions<T extends { id: string | number }>(options: {
  rows: T[]; eligible: (row: T) => boolean; name: (row: T) => string;
  actions: Operation<T>[]; reload: () => void; controls?: (busy: boolean) => ReactNode;
}) {
  const { t } = useI18n();
  const { api } = useAuth();
  const { modal } = App.useApp();
  const message = useApiMessage();
  const { confirmAudited } = useConfirm();
  const [keys, select] = useState<Key[]>([]);
  const [busy, setBusy] = useState<string>();
  if (!options.actions.length) return {};
  const rows = options.rows.filter(row => keys.includes(row.id) && options.eligible(row));
  const rowSelection: TableProps<T>['rowSelection'] = {
    selectedRowKeys: keys, onChange: next => select(next),
    getCheckboxProps: row => ({ disabled: !!busy || !options.eligible(row) }),
    renderCell: (_, row, __, node) => options.eligible(row) ? node :
      <Tooltip title={t('common.batch.unavailable')}><span>{node}</span></Tooltip>
  };
  const actions = options.actions.map(action => {
    const { key, endpoint, danger } = action;
    const label = t(`common.batch.${key}`);
    const impacts = rows.slice(0, 5).map(options.name);
    if (rows.length > 5) impacts.push(t('common.batch.more', { count: rows.length }));
    const onClick = () => confirmAudited({
      title: label, description: action.description, severity: danger ? 'danger' : 'standard', impacts,
      requireMatchText: key === 'delete' && rows.length >= 10 ? 'DELETE' : undefined,
      onConfirm: async ({ reason }) => {
        setBusy(key);
        try {
          const decision = key === 'approve' || key === 'reject' ? key : undefined;
          const result = await runBatch(rows, row => action.single(row, reason), endpoint ?
            () => api.post<BatchResult>(endpoint, { ids: rows.map(row => row.id), decision, reason }, reason) : undefined);
          const failed = new Set(result.failed.map(f => String(f.id)));
          select(rows.filter(row => failed.has(String(row.id))).map(row => row.id));
          const summary = t('common.batch.succeededCount', { count: result.succeeded.length });
          if (failed.size) {
            modal.info({ title: t('common.batch.partialFailed'), content: <div className="jg-batch-results">
              <strong>{summary} · {t('common.batch.failedCount', { count: failed.size })}</strong>
              {result.failed.map(f => <div key={f.id}>{f.id} · {f.message || f.code || t('common.batch.unknown')}
                {f.request_id && <RequestId value={f.request_id} />}</div>)}
            </div> });
          } else message.success(summary);
          options.reload();
        } finally {
          setBusy(undefined);
        }
      }
    });
    return { key, label, danger, disabled: action.disabled, onClick };
  });
  return { rowSelection, batchBar: <BatchActionBar count={keys.length} eligible={rows.length} clear={() => select([])}
    busy={busy} actions={actions}>{options.controls?.(!!busy)}</BatchActionBar> };
}
