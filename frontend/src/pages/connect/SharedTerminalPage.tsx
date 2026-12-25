import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Button } from 'antd';
import { Terminal } from '@xterm/xterm';
import '@xterm/xterm/css/xterm.css';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { BrandLogo } from '../../ui';
import { useApiMessage } from '../pageUtils';
import { openFittedTerminal } from './terminalFit';
import { terminalOptions } from './terminalOptions';
import { socketUrl } from './transport';
import { sharingBase } from './share';
import { joins, takeShareToken, type Join } from './invitation';
import { WatermarkOverlay } from './WatermarkOverlay';
import { CloseFallbackPanel, useCloseTab } from './CloseFallbackPanel';
import { FullscreenButton } from './FullscreenButton';

type State = 'connecting' | 'active' | 'ended' | 'failed';

export default function SharedTerminalPage({ sessionId, shareId }: { sessionId: string; shareId: string }) {
  const { api } = useAuth(), { t } = useI18n(), message = useApiMessage();
  const host = useRef<HTMLDivElement>(null);
  const [join, setJoin] = useState<Join>();
  const [state, setState] = useState<State>('connecting');
  const [count, setCount] = useState(0);
  const [rejected, setRejected] = useState(false);
  const { blocked, closeTab } = useCloseTab();
  useEffect(() => {
    let disposed = false;
    let pending = joins.get(shareId);
    if (!pending) {
      const token = takeShareToken(shareId);
      if (!token) {
        setState('failed');
        return;
      }
      pending = api.post<Join>(sharingBase + 'shares/' + encodeURIComponent(shareId) + '/join', { share_token: token });
      joins.set(shareId, pending);
    }
    void pending.then(
      (value) => { if (!disposed) setJoin(value); },
      () => { if (!disposed) setState('failed'); }
    );
    return () => { disposed = true; };
  }, [api, shareId]);
  useEffect(() => {
    if (!join || join.session_id !== sessionId) return;
    const interactive = join.permission === 'interactive';
    const terminal = new Terminal({ ...terminalOptions(!interactive), screenReaderMode: true });
    const fitted = openFittedTerminal(terminal, host.current!);
    const socket = new WebSocket(socketUrl(sharingBase + 'joins/' + encodeURIComponent(join.join_id) + '/ws'));
    socket.binaryType = 'arraybuffer';
    const input = interactive ? terminal.onData((data) => {
      if (socket.readyState === WebSocket.OPEN) socket.send(new TextEncoder().encode(data));
    }) : undefined;
    socket.onopen = () => socket.send(JSON.stringify({ type: 'auth', ticket: join.ws_ticket }));
    socket.onclose = (event) => setState([4409, 4410].includes(event.code) ? 'ended' : 'failed');
    socket.onmessage = (event) => {
      if (event.data instanceof ArrayBuffer) {
        terminal.write(new Uint8Array(event.data));
        return;
      }
      try {
        const frame = JSON.parse(event.data);
        if (frame.type === 'session.observation.ready') setState('active');
        if (frame.type === 'participants') setCount(frame.items.length);
        if (frame.type === 'resize') terminal.resize(frame.cols, frame.rows);
        if (frame.type === 'input_rejected') setRejected(true);
      } catch {
        socket.close(4400);
      }
    };
    return () => {
      socket.onopen = socket.onmessage = socket.onclose = null;
      socket.close();
      input?.dispose();
      fitted.dispose();
    };
  }, [join, sessionId]);
  const leave = async () => {
    try {
      if (join) await api.post(sharingBase + 'joins/' + encodeURIComponent(join.join_id) + '/leave');
      closeTab();
    } catch (error) {
      message.error(error);
    }
  };
  const done = state === 'ended' || state === 'failed';
  return (
    <main data-theme="dark" className="jg-stage" data-testid="share-terminal">
      <header className="jg-term-bar">
        <BrandLogo size={20} variant="mark" />
        <strong className="jg-term-name">{t('connect.share.viewTitle')}</strong>
        {count > 0 && <span className="jg-term-info">{t('connect.share.collaborators', { count })}</span>}
        <div className="jg-term-tools">
          <FullscreenButton />
          <Button onClick={() => void leave()}>{t('workspace.sessions.leave')}</Button>
        </div>
      </header>
      {join && !done && (
        <div className="jg-observe" data-testid="share-observe-banner">
          {t(join.permission === 'interactive' ? 'connect.share.bannerInteractive' : 'connect.share.bannerReadonly',
            { owner: join.owner_username })}
        </div>
      )}
      <span role="status" className="jg-visually-hidden">{rejected ? t('connect.share.inputRejected') : ''}</span>
      <div className="jg-terminal" ref={host} />
      <WatermarkOverlay sessionId={sessionId} />
      {!blocked && done && (
        <div className="jg-shade jg-center">
          <section className="jg-center-panel jg-stack-md" role="alert">
            {t(state === 'ended' ? 'connect.share.ended' : 'connect.share.failed')}
            <Link to="/workspace/home">{t('connect.fallback.backToWorkspace')}</Link>
          </section>
        </div>
      )}
      {blocked && <CloseFallbackPanel sessionId={sessionId} />}
    </main>
  );
}
