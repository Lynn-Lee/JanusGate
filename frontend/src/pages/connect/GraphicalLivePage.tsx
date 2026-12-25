import { useEffect, useRef, useState } from 'react';
import { GrantCountdownPill, Renewal, useRemaining } from './GrantCountdownPill';
import { IdleTimeoutAlert } from './IdleTimeoutAlert';
import { Link, useNavigate } from 'react-router-dom';
import Guacamole from 'guacamole-common-js';
import { Button, Drawer, Dropdown, Input, Tooltip } from 'antd';
import {
  CopyOutlined,
  KeyOutlined,
  PushpinOutlined,
  ExpandAltOutlined,
  PoweroffOutlined,
  ReloadOutlined
} from '@ant-design/icons';
import { useI18n } from '../../i18n';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useMedia } from '../../theme/Preferences';
import { RequestId } from '../../ui';
import type { ApiError } from '../../api/client';
import { gatewayTunnel, fitDisplay } from './guacd';
import { WatermarkOverlay } from './WatermarkOverlay';
import { CloseFallbackPanel, useCloseTab } from './CloseFallbackPanel';
import { FullscreenButton } from './FullscreenButton';
import { socketUrl, type WsTicket, type ConnectionProps } from './transport';

const combos: Record<string, number[]> = {
  'Ctrl+Alt+Del': [0xffe3, 0xffe9, 0xffff],
  Super: [0xffeb],
  'Alt+Tab': [0xffe9, 0xff09],
  'Ctrl+Shift+Esc': [0xffe3, 0xffe1, 0xff1b],
  PrintScreen: [0xff61]
};
export default function GraphicalLivePage({ session: s, observe }: ConnectionProps) {
  const { api } = useAuth(),
    { t } = useI18n(),
    { confirm } = useConfirm();
  const { blocked, closeTab } = useCloseTab();
  const clipboard = s.clipboard_policy ?? 'bidirectional';
  const noCopy = clipboard === 'paste_only', noPaste = clipboard === 'copy_only';
  const [native, setNative] = useState(false),
    [clip, setClip] = useState(false),
    [text, setText] = useState('');
  const [pinned, setPinned] = useState(false),
    [hidden, setHidden] = useState(false);
  const [error, setError] = useState<Partial<ApiError> | null>(null),
    [ready, setReady] = useState(false);
  const navigate = useNavigate();
  const [attempt, setAttempt] = useState(0);
  const [reason, setReason] = useState('');
  const [deadline, setDeadline] = useState<number>();
  const keepalive = useRef(() => {});
  const remaining = useRemaining(s.grant_expires_at);
  const expired = reason === 'GRANT_EXPIRED' || remaining === 0;
  const terminated = expired || !!reason || error?.status === 4410;
  const reconnect = () => {
    setClip(false);
    setText('');
    setAttempt((n) => n + 1);
  };
  const stage = useRef<HTMLDivElement>(null);
  const client = useRef<Guacamole.Client | null>(null),
    nativeMode = useRef(false);
  const mobile = useMedia('(max-width: 767px)');
  useEffect(() => {
    if (pinned || hidden) return;
    let timer: number;
    const wake = () => {
      clearTimeout(timer);
      timer = window.setTimeout(() => setHidden(true), 3000);
    };
    wake();
    window.addEventListener('pointermove', wake);
    return () => {
      clearTimeout(timer);
      window.removeEventListener('pointermove', wake);
    };
  }, [pinned, hidden]);
  useEffect(() => {
    const show = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.altKey && e.shiftKey) setHidden(false);
    };
    window.addEventListener('keydown', show);
    return () => window.removeEventListener('keydown', show);
  }, []);
  useEffect(() => {
    nativeMode.current = native;
    if (client.current && stage.current) fitDisplay(client.current.getDisplay(), stage.current, native);
  }, [native]);
  useEffect(() => {
    const host = stage.current!;
    setReady(false);
    setError(null);
    let disposed = false,
      timer: number,
      observer: ResizeObserver | undefined,
      keyboard: Guacamole.Keyboard | undefined;
    const fail = (status?: number) => {
      if (!disposed) {
        setReady(false);
        setError({ status });
        client.current?.disconnect();
      }
    };
    async function load() {
      // 图形会话没有实时扇出，旁观直接展示降级说明。
      if (observe) return;
      let ticket: WsTicket;
      try {
        ticket = await api.post<WsTicket>('/api/v1/sessions/' + encodeURIComponent(s.id) + '/ws-ticket');
      } catch (e) {
        if (disposed || !attempt || (e as ApiError).status !== 409) throw e;
        // A consumed graphical lease cannot be reissued. Reauthorize a new session on manual retry.
        const { asset_id, account_id, protocol, jit_grant_id } = s;
        const next = await api.post<{ session_id: string }>('/api/v1/sessions/graphical-token', {
          asset_id, account_id, protocol, ...(jit_grant_id ? { jit_grant_id } : {})
        });
        if (!disposed) navigate('/connect/' + encodeURIComponent(next.session_id), { replace: true });
        return;
      }
      if (disposed) return;
      const url = socketUrl('/api/v1/sessions/graphical/' + encodeURIComponent(ticket.lease_id!) + '/ws');
      const tunnel = gatewayTunnel(url, ticket.ws_ticket, s.protocol, host, () => {
        if (!disposed) setReady(true);
      }, fail, frame => {
        if (frame.type === 'terminated') setReason(frame.reason);
        if (frame.type === 'idle_warning') setDeadline(Date.now() + 1000 * frame.remaining_seconds);
      });
      keepalive.current = () => { tunnel.keepalive(); setDeadline(undefined); };
      const remote = new Guacamole.Client(tunnel);
      client.current = remote;
      remote.onerror = tunnel.onerror = () => fail();
      const display = remote.getDisplay();
      const el = display.getElement();
      host.replaceChildren(el);
      display.onresize = () => {
        if (!disposed) fitDisplay(display, host, nativeMode.current);
      };
      observer = new ResizeObserver(() => {
        if (disposed) return;
        fitDisplay(display, host, nativeMode.current);
        clearTimeout(timer);
        timer = window.setTimeout(() => {
          if (!nativeMode.current && !observe) remote.sendSize(host.clientWidth, host.clientHeight);
        }, 250);
      });
      observer.observe(host);
      if (!observe) {
        el.tabIndex = 0;
        keyboard = new Guacamole.Keyboard(el);
        keyboard.onkeydown = (key) => {
          setDeadline(undefined);
          remote.sendKeyEvent(1, key);
          return false;
        };
        keyboard.onkeyup = (key) => remote.sendKeyEvent(0, key);
        const mouse = new Guacamole.Mouse(el);
        mouse.onEach(['mousedown', 'mousemove', 'mouseup'], (e) => {
          setDeadline(undefined);
          el.focus();
          remote.sendMouseState((e as Guacamole.Mouse.Event).state, true);
        });
        remote.onclipboard = (stream, type) => {
          if (noCopy || clipboard === 'disabled' || !type.startsWith('text/plain')) return;
          const reader = new Guacamole.StringReader(stream);
          let value = '';
          reader.ontext = (chunk) => {
            value = (value + chunk).slice(0, 65536);
          };
          reader.onend = () => {
            if (!disposed) setText(value);
          };
        };
      }
      remote.connect();
      el.focus();
    }
    void load().catch((e) => {
      if (!disposed) setError(e);
    });
    return () => {
      disposed = true;
      clearTimeout(timer);
      observer?.disconnect();
      if (keyboard) {
        keyboard.reset();
        keyboard.onkeydown = keyboard.onkeyup = null;
      }
      client.current?.disconnect();
      client.current = null;
      host.replaceChildren();
    };
  }, [s, api, observe, attempt, navigate, clipboard, noCopy]);
  const sendClipboard = () => {
    if (!client.current || observe || noPaste || clipboard === 'disabled') return;
    const writer = new Guacamole.StringWriter(client.current.createClipboardStream('text/plain'));
    writer.sendText(text);
    writer.sendEnd();
    setClip(false);
  };
  const keys = (key: string) => {
    if (!observe) {
      combos[key].forEach((k) => client.current?.sendKeyEvent(1, k));
      [...combos[key]].reverse().forEach((k) => client.current?.sendKeyEvent(0, k));
    }
  };
  const tip = (label: string) => label + ' · ' + t('connect.graphical.toolbarShortcut');
  const disconnect = () =>
    confirm({
      title: t('connect.chrome.disconnect'),
      description: t('workspace.sessions.closeImpact'),
      severity: 'danger',
      reasonMode: observe ? 'none' : 'optional',
      onConfirm: async ({ reason }) => {
        if (!observe) await api.post('/api/v1/sessions/' + s.id + '/close', reason ? { reason } : {});
        client.current?.disconnect();
        closeTab();
      }
    });
  return (
    <main data-theme="dark" className="jg-stage">
      {observe && <div className="jg-observe">{t('connect.graphical.readonlyBanner')}</div>}
      {ready && !terminated && <div className="jg-graph-alert">
        <Renewal session={s} remaining={remaining} />
        <IdleTimeoutAlert deadline={deadline} keepAlive={() => keepalive.current()} />
      </div>}
      <div className="jg-graphical" data-native={native} ref={stage} />
      <div
        className="jg-pill jg-term-tools"
        data-hidden={hidden}
        onPointerEnter={() => setHidden(false)}
        onFocus={() => setHidden(false)}
      >
        <strong className="jg-term-name">
          {s.asset_name || s.asset_id} · {s.protocol.toUpperCase()}
        </strong>
        {ready && <GrantCountdownPill compact expiry={s.grant_expires_at} remaining={remaining} />}
        {ready && <span className="jg-rec" title={t('connect.chrome.recordingTip')}>{t('connect.chrome.recording')}</span>}
        {!observe && (
          <>
            <Tooltip title={clipboard === 'disabled' ? t('connect.fallback.clipboardDisabled') : tip(t('connect.graphical.clipboard'))}>
              <button data-testid="graphical-clipboard-btn" disabled={clipboard === 'disabled'}
                aria-label={t('connect.graphical.clipboard')} aria-pressed={clip} onClick={() => setClip(true)}>
                <CopyOutlined />
              </button>
            </Tooltip>
            <Dropdown
              trigger={['click']}
              menu={{ items: Object.keys(combos).map((key) => ({ key, label: key })), onClick: ({ key }) => keys(key) }}
            >
              <Tooltip title={tip(t('connect.graphical.keys'))}>
                <button aria-label={t('connect.graphical.keys')}>
                  <KeyOutlined />
                </button>
              </Tooltip>
            </Dropdown>
          </>
        )}
        <Tooltip title={tip(t(native ? 'connect.graphical.fitWindow' : 'connect.graphical.nativeScale'))}>
          <button
            aria-label={t(native ? 'connect.graphical.fitWindow' : 'connect.graphical.nativeScale')}
            aria-pressed={native}
            onClick={() => setNative(!native)}
          >
            <ExpandAltOutlined />
          </button>
        </Tooltip>
        <FullscreenButton hint={tip} />
        <Tooltip title={tip(t('connect.graphical.pin'))}>
          <button aria-label={t('connect.graphical.pin')} aria-pressed={pinned} onClick={() => setPinned(!pinned)}>
            <PushpinOutlined />
          </button>
        </Tooltip>
        {!observe && !error && (
          <Tooltip title={tip(t('connect.chrome.reconnect'))}>
            <button className="jg-key-action" aria-label={t('connect.chrome.reconnect')} disabled={!ready} onClick={reconnect}>
              <ReloadOutlined />
            </button>
          </Tooltip>
        )}
        <Tooltip title={tip(t('connect.chrome.disconnect'))}>
          <button className="jg-key-action" aria-label={t('connect.chrome.disconnect')} onClick={() => void disconnect()}>
            <PoweroffOutlined className="jg-term-danger" />
          </button>
        </Tooltip>
      </div>
      <WatermarkOverlay sessionId={s.id} />
      {!blocked && observe && (
        <div className="jg-shade jg-center">
          <section className="jg-center-panel jg-stack-md" role="status" data-testid="graphical-observe-fallback">
            {t('connect.fallback.rdpObserveFallback')}
            <Link to={'/sessions/' + encodeURIComponent(s.id)}>{t('sessions.detail.title')}</Link>
            <Link to="/workspace/assets">{t('nav.menu.assets')}</Link>
          </section>
        </div>
      )}
      {!blocked && (error || terminated) && (
        <div className="jg-shade jg-center">
          <section className="jg-center-panel jg-stack-md" role="alert">
            {terminated && <div data-testid="terminal-terminated-banner">
              {expired ? t('connect.countdown.grantExpired') : reason === 'IDLE_TIMEOUT' ? t('connect.idle.idleDisconnected') : t('connect.state.terminatedByAdmin')}
              {expired && <Renewal session={s} expired />}
              <Link to={'/sessions/' + s.id}>{t('sessions.detail.title')}</Link>
            </div>}
            {!terminated && t('connect.chrome.unavailable')}
            {error?.requestId && <RequestId value={error.requestId} />}
            {!observe && !terminated && <Button onClick={reconnect}>{t('connect.chrome.reconnect')}</Button>}
            <Link to="/workspace/assets">{t('nav.menu.assets')}</Link>
          </section>
        </div>
      )}
      {blocked && <CloseFallbackPanel sessionId={s.id} />}
      <Drawer
        title={t('connect.graphical.clipboard')}
        width={mobile ? '100%' : 360}
        open={clip}
        onClose={() => setClip(false)}
        footer={
          <Button type="primary" disabled={noPaste} onClick={sendClipboard}>
            {t('connect.graphical.sendClipboard')}
          </Button>
        }
      >
        {(noCopy || noPaste) && <p role="note">{t(noPaste ? 'connect.fallback.clipboardCopyOnly' : 'connect.fallback.clipboardPasteOnly')}</p>}
        <Input.TextArea rows={12} maxLength={65536} value={text} onChange={(e) => setText(e.target.value)} />
      </Drawer>
    </main>
  );
}
