import { useEffect, useState } from 'react';
import { WarningOutlined } from '@ant-design/icons';
import { Tooltip } from 'antd';
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';
import type { SessionRecord } from '../types';
import { clock } from './transport';

export function grantLevel(seconds: number) {
  return seconds <= 60 ? 'critical' : seconds <= 300 ? 'warning' : 'normal';
}

export function useRemaining(expiry?: string | null) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (!expiry) return;
    const timer = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [expiry]);
  return expiry && Number.isFinite(Date.parse(expiry)) ? Math.max(0, Math.ceil((Date.parse(expiry) - now) / 1000)) : undefined;
}

export function GrantCountdownPill({ remaining, expiry, compact }: { remaining?: number; expiry?: string | null; compact?: boolean }) {
  const { t, locale } = useI18n();
  if (remaining === undefined || !expiry) return null;
  const level = grantLevel(remaining);
  const time = clock(remaining * 1000, remaining >= 3600);
  return <Tooltip title={new Date(expiry).toLocaleString(locale)}>
    <span className="jg-grant-clock" data-testid="grant-countdown-pill" data-level={level}>
      {level !== 'normal' && <WarningOutlined />} {compact ? time : t('connect.countdown.remaining', { time })}
    </span>
  </Tooltip>;
}

export function Renewal({ session, remaining, expired }: { session: SessionRecord; remaining?: number; expired?: boolean }) {
  const { t } = useI18n();
  const [dismissed, dismiss] = useState(false);
  const query = new URLSearchParams({ create: '1', assetId: session.asset_id, accountId: session.account_id, protocol: session.protocol });
  const link = <Link to={'/workspace/requests?' + query} target="_blank" rel="noopener">
    {t(expired ? 'connect.countdown.requestAgain' : 'connect.countdown.requestRenewal')}</Link>;
  if (expired) return link;
  if (remaining === undefined || remaining > 300 || (remaining > 60 && dismissed)) return null;
  return <div className="jg-renew" aria-live="polite">
    {t(remaining <= 60 ? 'connect.countdown.criticalSoon' : 'connect.countdown.warningSoon')} {link}
    {remaining > 60 && <button type="button" className="jg-renew-dismiss" onClick={() => dismiss(true)}>{t('common.actions.dismiss')}</button>}
  </div>;
}
