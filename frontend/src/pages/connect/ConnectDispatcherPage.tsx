import { lazy } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { cinemaTheme } from '../../theme/antdTheme';
import { ConfigProvider, Spin } from 'antd';
import { useResource } from '../queries';
import { useI18n } from '../../i18n';
import { BrandLogo, DataState, TimeText, StatusBadge } from '../../ui';
import type { SessionRecord } from '../types';
import { active, webProtocols } from './transport';
import '../../theme/terminal.css';
import { takeShareToken } from './invitation';
const TerminalWorkspace = lazy(() => import('./TerminalWorkspace'));
const GraphicalLivePage = lazy(() => import('./GraphicalLivePage'));

const SharedTerminalPage = lazy(() => import('./SharedTerminalPage'));

export default function ConnectDispatcherPage() {
  return <ConfigProvider theme={cinemaTheme}><Route /></ConfigProvider>;
}

// 受邀者无权读取会话记录，分享链接不走会话查询。
function Route() {
  const { sessionId } = useParams();
  const [params] = useSearchParams();
  const shareId = params.get('mode') === 'share' ? params.get('shareId') : null;
  if (!shareId) return <Connection />;
  takeShareToken(shareId);
  return <SharedTerminalPage key={shareId} sessionId={sessionId!} shareId={shareId} />;
}

function Connection() {
  const { sessionId } = useParams();
  const [params] = useSearchParams();
  const { t } = useI18n();
  const {
    data: s,
    loading,
    error,
    failure,
    requestId,
    reload
  } = useResource<SessionRecord>('/api/v1/sessions/' + encodeURIComponent(sessionId!));
  const observe = params.get('mode') === 'observe';
  if (s && s.id === sessionId && !error && active(s) && webProtocols.includes(s.protocol)) {
    return ['rdp', 'vnc'].includes(s.protocol) ? (
      <GraphicalLivePage key={s.id} session={s} observe={observe} />
    ) : (
      <TerminalWorkspace key={s.id + ':' + observe} session={s} observe={observe} />
    );
  }
  return (
    <main data-theme="dark" className="jg-stage jg-center">
      <section className="jg-center-panel jg-stack-md">
        <BrandLogo variant="mark" size={32} />
        {loading ? (
          <div role="status" aria-label={t('connect.state.loadingSession')}>
            <Spin aria-label={t('connect.state.loadingSession')} />
          </div>
        ) : error ? (
          <DataState
            variant="error"
            message={
              failure?.status === 403
                ? t('connect.state.forbidden')
                : failure?.status === 404
                  ? t('connect.state.missing')
                  : error
            }
            requestId={requestId}
            onRetry={reload}
          />
        ) : (
          s && (
            <>
              <StatusBadge domain="session" status={s.status} />
              {(s.close_reason === 'GRANT_EXPIRED' || s.close_reason === 'IDLE_TIMEOUT') &&
                <div data-testid="terminal-terminated-banner" className="jg-terminated">
                  {t(s.close_reason === 'GRANT_EXPIRED' ? 'connect.countdown.grantExpired' : 'connect.idle.idleDisconnected')}
                </div>}
              <TimeText value={s.closed_at} />
              {active(s) && t('connect.state.cli')}
              {s.recording_ids?.length ? (
                <Link to={'/replay/' + s.recording_ids[0]}>
                  {t('workspace.sessions.replay')}
                </Link>
              ) : null}
            </>
          )
        )}
        <Link to="/workspace/assets">{t('nav.menu.assets')}</Link>
        <Link to="/workspace/sessions">{t('nav.menu.sessions')}</Link>
      </section>
    </main>
  );
}
