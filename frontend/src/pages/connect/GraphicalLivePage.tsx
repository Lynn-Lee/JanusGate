import { useEffect, useRef, useState } from 'react';
import Guacamole from 'guacamole-common-js';
import { Button, Drawer, Dropdown, Input } from 'antd';
import {
  CopyOutlined,
  KeyOutlined,
  PushpinOutlined,
  ExpandAltOutlined,
  PoweroffOutlined,
  FullscreenOutlined,
  ReloadOutlined
} from '@ant-design/icons';
import { useI18n } from '../../i18n';
import { useAuth } from '../../auth/AuthContext';
import { useConfirm } from '../../hooks/useConfirm';
import { useMedia } from '../../theme/Preferences';
import { RequestId } from '../../ui';
import type { ApiError } from '../../api/client';
import { gatewayTunnel, fitDisplay } from './guacd';
import { socketUrl, fullscreen, type WsTicket, type ConnectionProps } from './transport';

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
  const [native, setNative] = useState(false),
    [clip, setClip] = useState(false),
    [text, setText] = useState('');
  const [pinned, setPinned] = useState(false),
    [hidden, setHidden] = useState(false);
  const [error, setError] = useState<Partial<ApiError> | null>(null),
    [ready, setReady] = useState(false);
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
    let disposed = false,
      timer: number,
      observer: ResizeObserver | undefined,
      keyboard: Guacamole.Keyboard | undefined;
    const fail = () => {
      if (!disposed) {
        setReady(false);
        setError(new Error());
        client.current?.disconnect();
      }
    };
    async function load() {
      if (observe) throw new Error('GRAPHICAL_OBSERVATION_UNAVAILABLE');
      const ticket = await api.post<WsTicket>('/api/v1/sessions/' + encodeURIComponent(s.id) + '/ws-ticket');
      if (disposed) return;
      const url = socketUrl('/api/v1/sessions/graphical/' + encodeURIComponent(ticket.lease_id!) + '/ws', ticket.ws_ticket);
      const tunnel = gatewayTunnel(url, s.protocol, host, () => setReady(true), fail);
      const remote = new Guacamole.Client(tunnel);
      client.current = remote;
      remote.onerror = tunnel.onerror = fail;
      const display = remote.getDisplay();
      const el = display.getElement();
      host.replaceChildren(el);
      display.onresize = () => fitDisplay(display, host, nativeMode.current);
      observer = new ResizeObserver(() => {
        fitDisplay(display, host, nativeMode.current);
        clearTimeout(timer);
        timer = window.setTimeout(() => {
          if (!nativeMode.current && !observe) remote.sendSize(host.clientWidth, host.clientHeight);
        }, 250);
      });
      observer.observe(host);
      if (!observe) {
        keyboard = new Guacamole.Keyboard(host);
        keyboard.onkeydown = (key) => {
          remote.sendKeyEvent(1, key);
          return false;
        };
        keyboard.onkeyup = (key) => remote.sendKeyEvent(0, key);
        const mouse = new Guacamole.Mouse(el);
        mouse.onEach(['mousedown', 'mousemove', 'mouseup'], (e) => {
          host.focus();
          remote.sendMouseState((e as Guacamole.Mouse.Event).state, true);
        });
        remote.onclipboard = (stream, type) => {
          if (!type.startsWith('text/plain')) return;
          const reader = new Guacamole.StringReader(stream);
          let value = '';
          reader.ontext = (chunk) => {
            value = (value + chunk).slice(0, 65536);
          };
          reader.onend = () => setText(value);
        };
      }
      remote.connect();
      host.focus();
    }
    void load().catch((e) => {
      if (!disposed) setError(e);
    });
    return () => {
      disposed = true;
      clearTimeout(timer);
      observer?.disconnect();
      keyboard?.reset();
      client.current?.disconnect();
      host.replaceChildren();
    };
  }, [s.id, s.protocol, api, observe]);
  const sendClipboard = () => {
    if (!client.current || observe) return;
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
  const disconnect = () =>
    confirm({
      title: t('connect.chrome.disconnect'),
      description: t('workspace.sessions.closeImpact'),
      severity: 'danger',
      reasonMode: 'optional',
      onConfirm: async ({ reason }) => {
        if (!observe) await api.post('/api/v1/sessions/' + s.id + '/close', reason ? { reason } : {});
        client.current?.disconnect();
        window.close();
      }
    });
  return (
    <main className="jg-stage">
      {observe && <div className="jg-observe">{t('connect.graphical.readonlyBanner')}</div>}
      <div className="jg-graphical" data-native={native} ref={stage} tabIndex={0} />
      <div
        className="jg-pill jg-term-tools"
        data-hidden={hidden}
        onPointerEnter={() => setHidden(false)}
        onFocus={() => setHidden(false)}
      >
        <strong className="jg-term-name">
          {s.asset_name || s.asset_id} · {s.protocol.toUpperCase()}
        </strong>
        {ready && <span className="jg-rec">REC</span>}
        {!observe && (
          <>
            <button aria-label={t('connect.graphical.clipboard')} onClick={() => setClip(true)}>
              <CopyOutlined />
            </button>
            <Dropdown
              trigger={['click']}
              menu={{ items: Object.keys(combos).map((key) => ({ key, label: key })), onClick: ({ key }) => keys(key) }}
            >
              <button aria-label={t('connect.graphical.keys')}>
                <KeyOutlined />
              </button>
            </Dropdown>
          </>
        )}
        <button
          aria-label={t(native ? 'connect.graphical.fitWindow' : 'connect.graphical.nativeScale')}
          onClick={() => setNative(!native)}
        >
          <ExpandAltOutlined />
        </button>
        <button aria-label={t('connect.chrome.fullscreen')} onClick={fullscreen}>
          <FullscreenOutlined />
        </button>
        <button aria-label={t('connect.graphical.pin')} aria-pressed={pinned} onClick={() => setPinned(!pinned)}>
          <PushpinOutlined />
        </button>
        <a href="/workspace/assets" aria-label={t('connect.chrome.reconnect')}>
          <ReloadOutlined />
        </a>
        <button aria-label={t('connect.chrome.disconnect')} onClick={() => void disconnect()}>
          <PoweroffOutlined className="jg-term-danger" />
        </button>
      </div>
      {error && (
        <div className="jg-shade jg-center">
          <section className="jg-center-panel jg-stack-md" role="alert">
            {t(observe ? 'connect.graphical.unavailable' : 'connect.chrome.unavailable')}
            {error.requestId && <RequestId value={error.requestId} />}
            <Button href="/workspace/assets">{t('nav.menu.assets')}</Button>
          </section>
        </div>
      )}
      <Drawer
        title={t('connect.graphical.clipboard')}
        width={mobile ? '100%' : 360}
        open={clip}
        onClose={() => setClip(false)}
        footer={
          <Button type="primary" onClick={sendClipboard}>
            {t('connect.graphical.sendClipboard')}
          </Button>
        }
      >
        <Input.TextArea rows={12} maxLength={65536} value={text} onChange={(e) => setText(e.target.value)} />
      </Drawer>
    </main>
  );
}
