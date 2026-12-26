import { useEffect, useState } from 'react';
import { Button } from 'antd';
import { useI18n } from '../../i18n';

export function IdleTimeoutAlert({ deadline, keepAlive }: { deadline?: number; keepAlive: () => void }) {
  const { t } = useI18n();
  const [, tick] = useState(0);
  useEffect(() => {
    if (!deadline) return;
    const timer = setInterval(() => tick(n => n + 1), 1000);
    return () => clearInterval(timer);
  }, [deadline]);
  if (!deadline) return null;
  const sec = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
  if (sec > 120) return null;
  return <div className="jg-idle" data-testid="idle-timeout-banner" role="status">
    <span title={t('connect.idle.idleBanner', { sec })}>{t('connect.idle.short', { sec })}</span>
    <Button type="primary" size="small" data-testid="idle-keepalive-btn" onClick={keepAlive}>{t('connect.idle.keepAlive')}</Button>
  </div>;
}
