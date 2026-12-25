import { useState } from 'react';
import { Alert, Button, Input } from 'antd';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useI18n } from '../../i18n';
import { CopyId } from '../../ui/CopyId';
import { useApiMessage } from '../pageUtils';
import { useResource } from '../queries';

type HostKey = {
  status: 'pinned' | 'unpinned' | 'changed';
  fingerprint?: string | null;
  presented_fingerprint?: string | null;
};
const labels = {
  pinned: 'console.assets.fingerprintPinned',
  unpinned: 'console.assets.fingerprintUnpinned',
  changed: 'console.assets.fingerprintChanged'
} as const;

export function HostKeyPanel({ assetId }: { assetId: number }) {
  const { t } = useI18n(), { api } = useAuth(), { confirmAudited } = useConfirm(), message = useApiMessage();
  const path = '/api/v1/assets/' + assetId;
  const source = useResource<HostKey>(path + '/fingerprint');
  const [manual, setManual] = useState('');
  const [busy, setBusy] = useState(false);
  const state = source.data?.status ? source.data : undefined;
  const candidate = state?.presented_fingerprint || manual.trim();
  const probe = async () => {
    setBusy(true);
    try {
      await api.post(path + '/probe-fingerprint');
      source.reload();
    } catch (error) {
      message.error(error);
    } finally {
      setBusy(false);
    }
  };
  const pin = () => confirmAudited({
    title: t('console.assets.fingerprintTrust'),
    description: candidate,
    onConfirm: async ({ reason }) => {
      await api.put(path + '/fingerprint', { fingerprint: candidate }, reason);
      setManual('');
      source.reload();
    }
  });
  const reset = () => confirmAudited({
    title: t('console.assets.fingerprintReset'),
    description: state?.fingerprint ?? '',
    onConfirm: async ({ reason }) => {
      await api.delete(path + '/fingerprint', reason);
      source.reload();
    }
  });
  return (
    <section className="jg-stack-md" data-testid="asset-fingerprint-panel">
      <strong>{t('console.assets.fingerprintTitle')}</strong>
      {source.error && <Alert type="error" message={source.error} />}
      {state && <span data-testid="asset-fingerprint-status">{t(labels[state.status])}</span>}
      {state?.status === 'changed' && (
        <Alert type="error" showIcon data-testid="asset-fingerprint-alert" message={t('console.assets.fingerprintMismatch')}
          description={<div className="jg-stack-md">
            <span>{t('console.assets.fingerprintOld')} <code className="jg-mono">{state.fingerprint}</code></span>
            <span>{t('console.assets.fingerprintNew')} <code className="jg-mono">{state.presented_fingerprint}</code></span>
          </div>} />
      )}
      {state?.status !== 'changed' && state?.fingerprint && (
        <span className="jg-fingerprint"><code className="jg-mono">{state.fingerprint}</code> <CopyId id={state.fingerprint} /></span>
      )}
      {state?.presented_fingerprint && state.status === 'unpinned' && (
        <code className="jg-fingerprint jg-mono">{state.presented_fingerprint}</code>
      )}
      {state?.status === 'unpinned' && !state.presented_fingerprint && (
        <Input value={manual} onChange={(e) => setManual(e.target.value)} placeholder="SHA256:…"
          aria-label={t('console.assets.fingerprintManual')} />
      )}
      <div className="jg-row">
        <Button loading={busy} data-testid="asset-fingerprint-probe-btn" onClick={() => void probe()}>
          {t('console.assets.fingerprintProbe')}
        </Button>
        {state && state.status !== 'pinned' && candidate && (
          <Button type="primary" data-testid="asset-fingerprint-pin-btn" onClick={() => void pin()}>
            {t('console.assets.fingerprintTrust')}
          </Button>
        )}
        {state?.status === 'pinned' && state.presented_fingerprint && state.presented_fingerprint !== state.fingerprint && (
          <Button onClick={() => void pin()}>{t('console.assets.fingerprintTrust')}</Button>
        )}
        {state?.fingerprint && <Button danger onClick={() => void reset()}>{t('console.assets.fingerprintReset')}</Button>}
      </div>
    </section>
  );
}
