import { Button, Input, Select } from 'antd';
import { useState } from 'react';
import type { ApiError } from '../../api/client';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { errorText } from '../../i18n/errors';
import { DataState } from '../../ui';
import { ShareModal } from '../../ui/Overlay';
import { useResource } from '../queries';
import type { AssetNode, ConnectImpact } from '../types';
import { impactCopy } from './treeUtils';

export type MovableAsset = { id: number; name: string; node_id: string | null };
const UNGROUPED = '';

export function MoveAssetModal({ asset, nodes, onClose, onMoved }: {
  asset: MovableAsset; nodes: AssetNode[]; onClose: () => void; onMoved: () => void
}) {
  const { t, locale } = useI18n();
  const { api } = useAuth();
  const [target, setTarget] = useState<string>();
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<Partial<ApiError>>();
  const base = '/api/v1/asset-nodes/';
  const impact = useResource<ConnectImpact>(target !== undefined &&
    base + (target ? target + '/hang' : 'ungroup') + '-impact?asset_id=' + asset.id);
  const ready = target !== undefined && !!impact.data && !impact.loading && !impact.error;
  const options = nodes.filter(n => !n.is_root && n.id !== asset.node_id).map(n => ({ label: n.name, value: n.id }));
  const submit = async () => {
    if (!ready || !reason.trim() || busy) return;
    setBusy(true);
    setFailure(undefined);
    try {
      await api.post(base + (target ? target + '/assets' : 'ungroup'), { asset_id: asset.id }, reason.trim());
      onMoved();
      onClose();
    } catch (error) {
      setFailure(error as ApiError);
      setBusy(false);
    }
  };
  return <ShareModal title={t('console.assets.move')} footer={null} onCancel={onClose}
    closable={!busy} keyboard={!busy} maskClosable={!busy}>
    <div className="jg-stack-md" data-testid="asset-move-modal">
      {failure && <DataState variant="error" message={errorText(failure, locale)} requestId={failure.requestId} />}
      <div>{asset.name}</div>
      <Select className="jg-w2-wide" aria-label={t('console.assets.moveTarget')} placeholder={t('console.assets.moveTarget')}
        value={target} disabled={busy} onChange={setTarget}
        options={asset.node_id ? [{ label: t('workspace.assets.ungrouped'), value: UNGROUPED }, ...options] : options} />
      {target !== undefined && <div data-testid="asset-move-impact" aria-live="polite">
        {impact.error ? <DataState variant="error" message={impact.error} requestId={impact.requestId} onRetry={impact.reload} />
          : !ready ? <DataState variant="loading" rows={2} />
          : <div className="jg-impact">
            <strong>{t('console.assets.moveLost', { count: impact.data!.lost.length })}</strong>
            <pre className="jg-impact-preview">{impactCopy(impact.data!, t)}</pre>
          </div>}
      </div>}
      <label>
        {t('common.confirm.reason')}
        <Input.TextArea rows={3} maxLength={200} showCount required disabled={busy} aria-label={t('common.confirm.reason')}
          placeholder={t('common.confirm.placeholder')} value={reason} onChange={event => setReason(event.target.value)} />
      </label>
      <div className="jg-row jg-confirm-buttons">
        <Button disabled={busy} onClick={onClose}>{t('common.actions.cancel')}</Button>
        <Button type="primary" danger loading={busy} disabled={!ready || !reason.trim()} onClick={() => void submit()}>
          {t('console.assets.confirmMove')}
        </Button>
      </div>
    </div>
  </ShareModal>;
}
