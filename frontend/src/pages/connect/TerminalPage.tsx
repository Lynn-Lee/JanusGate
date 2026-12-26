import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import { GrantCountdownPill, Renewal, useRemaining } from './GrantCountdownPill';
import { IdleTimeoutAlert } from './IdleTimeoutAlert';
import { SftpDrawer } from './SftpDrawer';
import { useEffect, useRef, useState } from 'react';
import { Alert, Button, Modal, Popover, Tooltip } from 'antd';
import {
  FolderOpenOutlined,
  SearchOutlined,
  ClearOutlined,
  ReloadOutlined,
  PoweroffOutlined,
  FontSizeOutlined,
  ShareAltOutlined,
  ArrowUpOutlined,
  ArrowDownOutlined,
  CloseOutlined
} from '@ant-design/icons';
import { Terminal } from '@xterm/xterm';
import { openFittedTerminal } from './terminalFit';
import { WebLinksAddon } from '@xterm/addon-web-links';
import { SearchAddon } from '@xterm/addon-search';
import '@xterm/xterm/css/xterm.css';
import { BrandLogo, RequestId } from '../../ui';
import { CopyId } from '../../ui/CopyId';
import { useConfirm } from '../../hooks/useConfirm';
import { useAuth } from '../../auth/AuthContext';
import { useI18n } from '../../i18n';
import { JANUS_TERMINAL_THEME as theme } from './terminalTheme';
import { clock, type ConnectionProps } from './transport';
import { terminalOptions } from './terminalOptions';
import { useTerminalSocket } from './useTerminalSocket';
import { WatermarkOverlay } from './WatermarkOverlay';
import { CloseFallbackPanel, useCloseTab } from './CloseFallbackPanel';
import { FullscreenButton } from './FullscreenButton';
import { SharePopoverModal } from './SharePopoverModal';
import { CollaboratorsBadge } from './CollaboratorsBadge';

const risky = /\brm\s+-\w*[rf]\w*\s|\b(mkfs|shutdown|reboot)\b|dd\s+if=|:\(\)\s*\{|curl.*\|\s*(?:ba)?sh/i;
const sizeKey = 'jg.terminal.fontSize';

type PanelProps = ConnectionProps & {
  focused?: boolean; header?: HTMLElement | null; controls?: React.ReactNode;
  onStatus?: (id: string, status: string, label: string) => void;
  onClose?: () => void;
};

export default function TerminalPage({ session: s, observe, focused = true, header, controls, onStatus, onClose }: PanelProps) {
  const { t } = useI18n();
  const { api, user } = useAuth();
  const { confirm } = useConfirm();
  const { blocked, closeTab } = useCloseTab();
  const close = onClose ?? closeTab;
  const [sharing, setSharing] = useState(false);
  const clipboard = s.clipboard_policy ?? 'bidirectional';
  const canPaste = clipboard === 'bidirectional' || clipboard === 'paste_only';
  const canCopy = clipboard === 'bidirectional' || clipboard === 'copy_only';
  const host = useRef<HTMLDivElement>(null);
  const bar = useRef<HTMLElement>(null);
  const term = useRef<Terminal | null>(null);
  const fit = useRef<ReturnType<typeof openFittedTerminal> | null>(null);
  const search = useRef<SearchAddon | null>(null);
  const [font, setFont] = useState(() => Math.max(12, Math.min(20, Number(localStorage.getItem(sizeKey)) || 14)));
  const [show, setShow] = useState(false);
  const [query, setQuery] = useState('');
  const [regex, setRegex] = useState(false);
  const [match, setMatch] = useState(false);
  const [count, setCount] = useState('');
  const [paste, setPaste] = useState('');
  const [time, setTime] = useState(Date.now);
  const focus = () => requestAnimationFrame(() => term.current?.focus());
  useEffect(() => {
    const el = host.current!;
    const x = new Terminal({
      ...terminalOptions(observe),
      cursorBlink: !matchMedia('(prefers-reduced-motion: reduce)').matches,
      screenReaderMode: true
    });
    term.current = x;
    const finder = new SearchAddon();
    search.current = finder;
    x.loadAddon(finder);
    x.loadAddon(new WebLinksAddon());
    const fitted = openFittedTerminal(x, el);
    fit.current = fitted;
    finder.onDidChangeResults((e) => setCount(e.resultIndex + 1 + ' / ' + e.resultCount));
    const guard = (event: ClipboardEvent) => {
      const text = event.clipboardData?.getData('text/plain') ?? '';
      if (observe || !canPaste || /[\r\n]/.test(text) || risky.test(text)) {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!observe && canPaste) setPaste(text);
      }
    };
    const copyGuard = (event: ClipboardEvent) => {
      if (canCopy) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    };
    el.addEventListener('paste', guard, true);
    el.addEventListener('copy', copyGuard, true);
    x.attachCustomKeyEventHandler((e) => {
      if (e.type !== 'keydown' || !e.shiftKey) return true;
      if ((e.ctrlKey || e.metaKey) && e.code === 'KeyF') {
        e.preventDefault();
        setShow(true);
        return false;
      }
      if (e.altKey && e.code === 'KeyT') {
        e.preventDefault();
        bar.current?.querySelector('button')?.focus();
        return false;
      }
      return true;
    });
    const tick = setInterval(() => setTime(Date.now()), 1000);
    return () => {
      clearInterval(tick);
      el.removeEventListener('paste', guard, true);
      el.removeEventListener('copy', copyGuard, true);
      fit.current = null;
      search.current = null;
      term.current = null;
      fitted.dispose();
    };
  }, [observe, canPaste, canCopy]);
  const { people, hostKeyMismatch, state, mode, sim, forced, reason, expiry, deadline, sendKeepalive, rtt, attempt, seconds, retry, stop, requestId } = useTerminalSocket(
    encodeURIComponent(s.id),
    observe,
    term, s.idle_timeout_seconds
  );
  useEffect(() => {
    if (focused) {
      fit.current?.resize();
      term.current?.focus();
    }
  }, [focused]);
  const [files, setFiles] = useState(false);
  const until = expiry === undefined ? s.grant_expires_at : expiry;
  const remaining = useRemaining(until);
  const expired = reason === 'GRANT_EXPIRED' || (remaining === 0 && !reason && !forced);
  const ended = expired || state === 'terminated';
  const terminalMode = sim || observe ? undefined : mode ?? s.terminal_mode;
  const controlled = terminalMode === 'line_buffered';
  const [dismissed, setDismissed] = useState(false);
  useEffect(() => {
    if (term.current) {
      term.current.options.fontSize = font;
      fit.current?.resize();
      localStorage.setItem(sizeKey, String(font));
    }
  }, [font, observe]);
  useEffect(() => {
    if (term.current) term.current.options.disableStdin = observe || state !== 'connected';
  }, [observe, state]);
  const find = (prev = false) => {
    const finder = search.current;
    if (!finder || !query) return;
    try {
      const opts = {
        regex,
        caseSensitive: match,
        decorations: {
          matchBackground: theme.black!,
          activeMatchBackground: theme.blue!,
          matchOverviewRuler: theme.yellow!,
          activeMatchColorOverviewRuler: theme.green!
        }
      };
      if (prev) finder.findPrevious(query, opts);
      else finder.findNext(query, opts);
    } catch {
      setCount('—');
    }
  };
  const hide = () => {
    setShow(false);
    search.current?.clearDecorations();
    focus();
  };
  const commit = (text: string) => {
    if (text) term.current?.paste(text);
    setPaste('');
    focus();
  };
  const disconnect = () =>
    confirm({
      title: t('connect.chrome.disconnect'),
      description: t('workspace.sessions.closeImpact'),
      severity: 'danger',
      reasonMode: observe ? 'none' : 'optional',
      onConfirm: async ({ reason }) => {
        if (!observe) await api.post('/api/v1/sessions/' + encodeURIComponent(s.id) + '/close', reason ? { reason } : {});
        stop();
        close();
      }
    });
  const tools = (label: string, icon: React.ReactNode, onClick: () => void, disabled = false, className?: string) => (
    <Tooltip title={label}>
      <button className={className} aria-label={label} onClick={onClick} disabled={disabled}>
        {icon}
      </button>
    </Tooltip>
  );
  const danger = risky.test(paste);
  const status =
    state === 'connected'
      ? t('workspace.sessions.connected')
      : state === 'connecting'
        ? t('nav.shell.loading')
        : state === 'retry'
          ? t('connect.state.reconnecting', { sec: seconds, attempt, max: 5 })
          : state === 'terminated'
            ? t(forced ? 'connect.state.terminatedByAdmin' : 'connect.state.terminated')
            : state === 'missing'
              ? t('connect.state.channelMissing')
              : state === 'unauthorized'
                ? t(hostKeyMismatch ? 'connect.fallback.hostKeyMismatch' : 'connect.state.unauthorized')
                : t('workspace.sessions.disconnected');
  useEffect(() => {
    onStatus?.(s.id, ended ? 'terminated' : state, expired ? t('connect.countdown.grantExpired') : status);
  }, [onStatus, s.id, ended, state, expired, status, t]);
  const toolbar = (
      <header ref={bar} className="jg-term-bar">
        <a href="/workspace/home" target="_blank" rel="noopener">
          <BrandLogo size={20} variant="mark" />
        </a>
        <strong
          className="jg-term-name"
          title={[s.asset_address, s.account_id, s.pod, s.container].filter(Boolean).join(' · ')}
        >
          {s.asset_name || s.asset_id}
        </strong>
        <span className="jg-term-protocol">
          {s.protocol.toUpperCase()} {s.protocol !== 'ssh' && s.k8s_stream_mode?.toUpperCase()}
        </span>
        {terminalMode && (
          <Tooltip title={t(controlled ? 'connect.mode.lineBufferedTip' : 'connect.mode.rawPtyTip')}>
            <span className="jg-term-mode" data-mode={terminalMode} tabIndex={0}>
              <span>{t(controlled ? 'connect.mode.lineBuffered' : 'connect.mode.rawPtyShort')}</span>
              <span>{t(controlled ? 'connect.mode.lineBufferedShort' : 'connect.mode.rawPtyShort')}</span>
            </span>
          </Tooltip>
        )}
        <span className="jg-term-info" title={s.account_id}>
          {[s.account_id, s.pod, s.container].filter(Boolean).join(' · ')}
        </span>
        {state === 'connected' && !observe && (
          <span className="jg-rec" title={t('connect.chrome.recordingTip')}>
            {t('connect.chrome.recording')}
          </span>
        )}
        <span
          className="jg-mono"
          title={Number.isFinite(rtt) ? t('connect.chrome.latency', { ms: rtt! }) : t('connect.chrome.rttTimeout')}
          data-rtt={rtt === undefined ? '' : rtt < 80 ? 'ok' : rtt <= 200 ? 'slow' : 'high'}
        >
          {rtt === undefined ? '—' : Number.isFinite(rtt) ? rtt + 'ms' : '×'}
        </span>
        {!ended && <GrantCountdownPill remaining={remaining} expiry={until} />}
        <span className="jg-term-duration jg-mono">{clock(time - Date.parse(s.created_at), true)}</span>
        <div className="jg-term-tools">
          {controls}
          {s.protocol === 'ssh' && <Tooltip title={t(observe ? 'connect.sftp.readonlyDisabled' : 'connect.sftp.title')}>
            <button data-testid="terminal-sftp-btn" aria-label={t('connect.sftp.title')} disabled={observe || ended || state !== 'connected'}
              onClick={() => setFiles(true)}><FolderOpenOutlined /></button>
          </Tooltip>}
          {!observe && s.subject_id === String(user?.id) && (
            <button data-testid="terminal-share-btn" aria-label={t('connect.share.createTitle')}
              title={t('connect.share.createTitle')} disabled={ended || state !== 'connected'} onClick={() => setSharing(true)}>
              <ShareAltOutlined />
            </button>
          )}
          <CollaboratorsBadge people={people} />
          <FullscreenButton />
          {tools(t('connect.chrome.search'), <SearchOutlined />, () => setShow(true))}
          {tools(t('connect.chrome.clear'), <ClearOutlined />, () => term.current?.clear())}
          <Popover
            trigger="click"
            content={
              <div className="jg-row">
                <Button aria-label={t('connect.chrome.zoomOut')} disabled={font <= 12} onClick={() => setFont(font - 1)}>
                  A−
                </Button>
                {font}px
                <Button aria-label={t('connect.chrome.zoomIn')} disabled={font >= 20} onClick={() => setFont(font + 1)}>
                  A+
                </Button>
                <Button onClick={() => setFont(14)}>{t('common.actions.reset')}</Button>
              </div>
            }
          >
            <button aria-label={t('connect.chrome.fontSize')} title={t('connect.chrome.fontSize')}>
              <FontSizeOutlined />
            </button>
          </Popover>
          {tools(
            t('connect.chrome.reconnect'),
            <ReloadOutlined />,
            retry,
            ['connecting', 'connected', 'terminated'].includes(state),
            'jg-key-action'
          )}
          {tools(t('connect.chrome.disconnect'), <PoweroffOutlined className="jg-term-danger" />, () => void disconnect(), false, 'jg-key-action')}
        </div>
      </header>
  );
  return (
    <main className="jg-terminal-body">
      {focused && (header ? createPortal(toolbar, header) : toolbar)}
      {state === 'connecting' && <div className="jg-shade jg-center" role="status">{status}</div>}
      <span role="status" aria-live="polite" className="jg-visually-hidden">
        {status} · {font}px
      </span>
      {controlled && state === 'connected' && !dismissed && (
        <div className="jg-observe jg-controlled-notice">
          <span title={t('connect.mode.lineBufferedBanner')}>{t('connect.mode.lineBufferedBanner')}</span>
          <button aria-label={t('common.actions.dismiss')} onClick={() => setDismissed(true)}><CloseOutlined /></button>
        </div>
      )}
      {(observe || sim) && (
        <div className="jg-observe">{t(observe ? 'connect.graphical.readonlyBanner' : 'connect.state.simulation')}</div>
      )}
      <SftpDrawer key={s.id} sessionId={s.id} open={files} onClose={() => setFiles(false)}
        connected={!observe && !ended && state === 'connected'} />
      {focused && !ended && state === 'connected' && <>
        <Renewal key={until} session={s} remaining={remaining} />
        <IdleTimeoutAlert deadline={deadline} keepAlive={sendKeepalive} />
      </>}
      {ended && (
        <div className="jg-terminated" data-testid="terminal-terminated-banner">
          {expired ? t('connect.countdown.grantExpired') : reason === 'IDLE_TIMEOUT' ? t('connect.idle.idleDisconnected') : status}
          {expired && <Renewal session={s} expired />} {requestId && <RequestId value={requestId} />}{' '}
          <Link to={'/sessions/' + encodeURIComponent(s.id)}>{t('sessions.detail.title')}</Link>{' '}
          <button onClick={close}>{t('connect.chrome.closeTab')}</button>
        </div>
      )}
      <div className="jg-terminal" ref={host} onClick={() => term.current?.focus()} />
      <WatermarkOverlay sessionId={s.id} />
      <SharePopoverModal sessionId={s.id} open={sharing} onClose={() => { setSharing(false); focus(); }}
        interactive={terminalMode === 'raw_pty'} />
      {focused && show && (
        <section
          className="jg-term-search"
          onKeyDown={(e) => {
            if (e.key === 'Escape') hide();
          }}
        >
          <input
            autoFocus
            aria-label={t('connect.chrome.search')}
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') find(e.shiftKey);
            }}
          />
          <button aria-pressed={match} aria-label={t('connect.chrome.case')} onClick={() => setMatch(!match)}>
            Aa
          </button>
          <button aria-pressed={regex} aria-label={t('connect.chrome.regex')} onClick={() => setRegex(!regex)}>
            .*
          </button>
          {count}
          {tools(t('connect.chrome.previous'), <ArrowUpOutlined />, () => find(true))}
          {tools(t('connect.chrome.next'), <ArrowDownOutlined />, () => find())}
          {tools(t('common.actions.dismiss'), <CloseOutlined />, hide)}
        </section>
      )}
      {!blocked && ['offline', 'retry', 'missing', 'unauthorized'].includes(state) && (
        <div className="jg-shade jg-center">
          <div className="jg-center-panel jg-stack-md">
            {status}
            {requestId && <RequestId value={requestId} />}
            {state === 'missing' && (
              <>
                {t('connect.state.cli')}
                <code>
                  {s.id} {s.connection_url && <CopyId id={s.connection_url} />}
                </code>
              </>
            )}
            <Button onClick={retry}>{t('connect.chrome.reconnect')}</Button>
            {state === 'retry' && <Button onClick={stop}>{t('connect.state.stop')}</Button>}
          </div>
        </div>
      )}
      {blocked && <CloseFallbackPanel sessionId={s.id} />}
      <Modal
        open={!!paste}
        width={520}
        title={t('connect.paste.title')}
        onCancel={() => commit('')}
        footer={
          <div className="jg-row">
            <Button autoFocus onClick={() => commit('')}>
              {t('common.actions.cancel')}
            </Button>
            <Button onClick={() => commit(paste.replace(/[\r\n]+/g, ' '))}>{t('connect.paste.singleLine')}</Button>
            <Button type="primary" danger={danger} onClick={() => commit(paste)}>
              {t('connect.paste.asIs')}
            </Button>
          </div>
        }
      >
        {danger && <Alert type="error" message={t('connect.paste.dangerTitle')} />}
        {t('connect.paste.summary', { lines: paste.split(/\r\n|\r|\n/).length, chars: paste.length })}
        <pre className="jg-preview">{paste}</pre>
      </Modal>
    </main>
  );
}
