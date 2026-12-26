import { Alert, Button, Spin } from 'antd';
import { useEffect, useRef, useState } from 'react';
import type { ApiError } from '../../api/client';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { TimeText } from '../../ui';
import { getErrorMessage } from '../pageUtils';
import { useAccess } from '../queries';
import type { AssetDiagnosticReport } from '../types';
import './diagnostics.css';

const tone = { ok: 'success', warn: 'warning', fail: 'error', skipped: 'info' } as const;
type Result = { report: AssetDiagnosticReport } | { reachable: boolean; error: string } | { failure: unknown } | 'cancelled';

export function ConnectionDiagnosticsPanel({ assetId }: { assetId: number }) {
  const { api } = useAuth();
  const allowed = useAccess().can('assets:test');
  const { t, locale } = useI18n();
  const [attempt, retry] = useState(0);
  const [result, setResult] = useState<Result>();
  const [fallback, setFallback] = useState(false);
  const controller = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!allowed) return;
    const request = new AbortController();
    controller.current = request;
    const init = { method: 'POST', signal: request.signal };
    setResult(undefined);
    setFallback(false);
    async function run() {
      try {
        const report = await api.request<AssetDiagnosticReport>('/api/v1/assets/' + assetId + '/diagnose', init);
        if (!request.signal.aborted) setResult({ report });
      } catch (error) {
        if (request.signal.aborted) return;
        if (![404, 501].includes((error as ApiError).status)) throw error;
        setFallback(true);
        const legacy = await api.request<{ reachable: boolean; error: string }>(
          '/api/v1/assets/test-connection?asset_id=' + assetId, init);
        if (!request.signal.aborted) setResult(legacy);
      }
    }
    void run().catch(failure => {
      if (!request.signal.aborted) setResult({ failure });
    });
    return () => request.abort();
  }, [allowed, api, assetId, attempt]);

  if (!allowed) return <Alert type="info" showIcon message={t('console.onboarding.denied')} />;
  const report = result && result !== 'cancelled' && 'report' in result ? result.report : null;
  return <div className="jg-diagnostics" aria-live="polite">
    {fallback && <Alert type="info" showIcon message={t('console.diagnostics.fallback')} />}
    {!result ? <div className="jg-row">
      <Spin size="small" />{t('console.diagnostics.running')}
      <Button onClick={() => { controller.current?.abort(); setResult('cancelled'); }}>{t('common.actions.cancel')}</Button>
    </div> : result === 'cancelled' ? t('console.diagnostics.cancelled') :
      'failure' in result ? <Alert type="error" showIcon message={getErrorMessage(result.failure, locale)} /> :
      'reachable' in result && <Alert type={result.reachable ? 'success' : 'warning'} showIcon
        message={t(result.reachable ? 'console.assets.reachable' : 'console.assets.unreachable')} description={result.error} />}
    {report && <>
      <Alert showIcon type={tone[report.status]} message={<strong>{t(`console.diagnostics.${report.status}`)} · {report.total_duration_ms} ms</strong>}
        description={<TimeText value={report.checked_at} />} />
      {report.steps.map(step => <Alert key={step.step} type={tone[step.status]} showIcon
        message={<div className="jg-row"><strong>{t(`console.diagnostics.${step.step}`)}</strong>
          {t(`console.diagnostics.${step.status}`)} <small>{step.duration_ms} ms</small></div>}
        description={<>{step.detail}{step.fix_hint && <div className="jg-diagnostic-hint">
          <strong>{t('console.diagnostics.fix')}</strong> {step.fix_hint}</div>}</>} />)}
    </>}
    {result && <div><Button type="primary" onClick={() => retry(n => n + 1)}>{t('console.diagnostics.retry')}</Button></div>}
  </div>;
}
