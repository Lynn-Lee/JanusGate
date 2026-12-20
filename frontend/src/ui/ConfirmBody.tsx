import { Button, Input } from 'antd';
import { useState } from 'react';
import type { ApiError } from '../api/client';
import type { ConfirmOptions } from '../hooks/useConfirm';
import { useI18n } from '../i18n';
import { errorText } from '../i18n/errors';
import { DataState } from './DataState';

export function ConfirmBody({ options, danger, finish, setBusy }: {
  options: ConfirmOptions;
  danger: boolean;
  finish: (confirmed: boolean) => void;
  setBusy: (busy: boolean) => void;
}) {
  const { t, locale } = useI18n();
  const [reason, setReason] = useState('');
  const [match, setMatch] = useState('');
  const [error, setError] = useState<Partial<ApiError>>();
  const [loading, setLoading] = useState(false);
  const { requireMatchText, reasonMode = 'none' } = options;
  const disabled = (reasonMode === 'required' && !reason.trim()) ||
    (requireMatchText !== undefined && match !== requireMatchText);

  const submit = async () => {
    if (disabled || loading) return;
    setLoading(true);
    setBusy(true);
    setError(undefined);
    try {
      await options.onConfirm({ reason: reason.trim() });
      finish(true);
    } catch (err) {
      setError(err instanceof Error ? err : { message: t('common.state.error') });
      setLoading(false);
      setBusy(false);
    }
  };

  return (
    <div className="jg-stack-md">
      {error && <DataState variant="error" message={errorText(error, locale)} requestId={error.requestId} />}
      <div className={danger ? 'jg-impact' : undefined}>
        {options.description}
        {options.impacts?.map((item, i) => <div key={i}>{item}</div>)}
      </div>
      {reasonMode !== 'none' && <label>
        {options.reasonLabel ?? t('common.confirm.reason')}
        <Input.TextArea rows={3} maxLength={200} showCount required={reasonMode === 'required'}
          aria-label={options.reasonLabel ?? t('common.confirm.reason')} disabled={loading}
          placeholder={options.reasonPlaceholder ?? t('common.confirm.placeholder')}
          value={reason} onChange={event => setReason(event.target.value)} />
      </label>}
      {requireMatchText && <label>
        {t('common.confirm.match', { name: requireMatchText })}
        <Input autoComplete="off" value={match} disabled={loading} onChange={event => setMatch(event.target.value)} />
      </label>}
      <div className="jg-row jg-confirm-buttons">
        <Button disabled={loading} onClick={() => finish(false)}>{options.cancelText ?? t('common.actions.cancel')}</Button>
        <Button type="primary" danger={danger} loading={loading} disabled={disabled} onClick={submit}>
          {options.okText ?? t('common.actions.confirm')}
        </Button>
      </div>
    </div>
  );
}
