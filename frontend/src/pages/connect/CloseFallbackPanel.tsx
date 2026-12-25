import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useI18n } from '../../i18n';

/** 浏览器只允许脚本关闭自己打开的标签页；未能关闭时显示站内出口。 */
export function useCloseTab() {
  const [blocked, setBlocked] = useState(false);
  const timer = useRef<number>(0);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return {
    blocked,
    closeTab: () => {
      window.close();
      timer.current = window.setTimeout(() => {
        if (!window.closed) setBlocked(true);
      }, 150);
    }
  };
}

export function CloseFallbackPanel({ sessionId }: { sessionId: string }) {
  const { t } = useI18n();
  return (
    <div className="jg-shade jg-center">
      <section className="jg-center-panel jg-stack-md" role="status" data-testid="session-close-fallback">
        {t('connect.fallback.closedSafely')}
        <Link to={'/sessions/' + encodeURIComponent(sessionId)}>{t('sessions.detail.title')}</Link>
        <Link to="/workspace/assets">{t('nav.menu.assets')}</Link>
        <Link to="/workspace/sessions">{t('nav.menu.sessions')}</Link>
        <Link to="/workspace/home">{t('connect.fallback.backToWorkspace')}</Link>
      </section>
    </div>
  );
}
