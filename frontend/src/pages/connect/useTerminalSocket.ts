import { useEffect, useRef, useState } from 'react';
import type { Terminal } from '@xterm/xterm';
import type { ApiError } from '../../api/client';
import type { TerminalMode } from '../types';
import { useAuth } from '../../auth/AuthContext';
import { socketUrl, type WsTicket } from './transport';
import type { Participant } from './share';

type SocketState = 'connecting' | 'connected' | 'retry' | 'offline' | 'terminated' | 'missing' | 'unauthorized';

export function useTerminalSocket(id: string, observe: boolean, term: React.RefObject<Terminal | null>, idleSeconds?: number | null) {
  const { api } = useAuth();
  const [state, setState] = useState<SocketState>('connecting');
  const [rtt, setRtt] = useState<number>();
  const [mode, setMode] = useState<TerminalMode>();
  const [sim, setSim] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [seconds, setSeconds] = useState(0);
  const [requestId, setRequestId] = useState<string>();
  const [forced, setForced] = useState(false);
  const [revision, setRevision] = useState(0);
  const [expiry, setExpiry] = useState<string | null>();
  const [deadline, setDeadline] = useState<number>();
  const [reason, setReason] = useState<string>();
  const [people, setPeople] = useState<Participant[]>([]);
  const [hostKeyMismatch, setHostKeyMismatch] = useState(false);
  const keepalive = useRef(() => {});
  const stop = useRef(() => {});
  useEffect(() => {
    let socket: WebSocket | undefined,
      attempts = 0,
      disposed = false;
    let retryTimer: number, pingTimer: number;
    const send = (data: object) => {
      if (socket?.readyState === WebSocket.OPEN) socket.send(JSON.stringify(data));
    };
    let timeout = idleSeconds, warning = false;
    const activity = () => {
      warning = false;
      setDeadline(timeout && timeout > 120 ? Date.now() + timeout * 1000 : undefined);
    };
    keepalive.current = () => {
      if (observe) return;
      send({ type: 'keepalive' });
      activity();
    };
    const resize = () => send({ type: 'resize', cols: term.current?.cols, rows: term.current?.rows });
    let raw = false;
    const input = term.current?.onData((data) => {
      if (observe) return;
      if (warning) keepalive.current();
      else activity();
      if (!raw) return send({ type: 'input', data });
      const bytes = new TextEncoder().encode(data);
      for (let i = 0; i < bytes.length && socket?.readyState === WebSocket.OPEN; i += 32768) {
        socket.send(bytes.subarray(i, i + 32768));
      }
    });
    const binary = term.current?.onBinary?.((data) => {
      if (!observe && raw && socket?.readyState === WebSocket.OPEN) {
        activity();
        socket.send(Uint8Array.from(data, c => c.charCodeAt(0)));
      }
    });
    const subscription = term.current?.onResize(resize);
    const lost = (code: number, why?: string) => {
      window.clearInterval(pingTimer);
      setRtt(undefined);
      if (disposed) return;
      setPeople([]);
      setHostKeyMismatch(why === 'SSH_HOST_KEY_MISMATCH');
      if ([4401, 4403, 401, 403].includes(code)) {
        setState('unauthorized');
        return;
      }
      if ([4409, 4410, 409].includes(code)) {
        if (code === 4410) setForced(true);
        setState('terminated');
        return;
      }
      if ([404, 501, 4501].includes(code)) {
        setState('missing');
        return;
      }
      if (attempts >= 5 || code === 1000) {
        setState('offline');
        return;
      }
      let left = 2 ** attempts++;
      setAttempt(attempts);
      setSeconds(left);
      setState('retry');
      retryTimer = window.setInterval(() => {
        setSeconds(--left);
        if (!left) {
          window.clearInterval(retryTimer);
          void connect();
        }
      }, 1000);
    };
    async function connect() {
      setState('connecting');
      try {
        const ticket = await api.post<WsTicket>(
          observe ? '/api/v1/session-sharing/sessions/' + id + '/admin-observe' : '/api/v1/sessions/' + id + '/ws-ticket'
        );
        if (disposed) return;
        setSim(!!ticket.simulation);
        setMode(ticket.terminal_mode);
        raw = ticket.terminal_mode === 'raw_pty' && !ticket.simulation;
        const ws = new WebSocket(socketUrl('/api/v1/sessions/' + id + '/terminal/ws'));
        socket = ws;
        ws.binaryType = 'arraybuffer';
        ws.onopen = () => {
          if (disposed) return;
          ws.send(JSON.stringify({ type: 'auth', ticket: ticket.ws_ticket }));
          setState('connected');
          if (!observe) activity();
          resize();
          if (!term.current?.element?.closest('[data-active="false"]')) term.current?.focus();
          let pending = false;
          const ping = () => {
            if (pending) setRtt(Infinity);
            pending = true;
            send({ type: 'ping', ts: Date.now() });
          };
          ping();
          pingTimer = window.setInterval(ping, 10000);
          ws.onmessage = (e) => {
            if (disposed) return;
            if (e.data instanceof ArrayBuffer) {
              term.current?.write(new Uint8Array(e.data));
              return;
            }
            try {
              const frame = JSON.parse(e.data);
              if (['ready', 'grant_extended'].includes(frame.type) && 'grant_expires_at' in frame) setExpiry(frame.grant_expires_at);
              if (frame.type === 'ready' && !observe) {
                if ('idle_timeout_seconds' in frame) timeout = frame.idle_timeout_seconds;
                activity();
              }
              if (frame.type === 'idle_warning' && !observe) {
                warning = true;
                setDeadline(Date.now() + 1000 * frame.remaining_seconds);
              }
              if (frame.type === 'ready' && ['raw_pty', 'line_buffered'].includes(frame.terminal_mode)) {
                raw = frame.terminal_mode === 'raw_pty';
                setMode(frame.terminal_mode);
                if (frame.request_id) setRequestId(frame.request_id);
              }
              if (frame.type === 'output') term.current?.write(frame.data);
              if (frame.type === 'participants') setPeople(frame.items);
              if (frame.type === 'pong') {
                setRtt(Math.max(0, Date.now() - frame.ts));
                pending = false;
                attempts = 0;
              }
              if (frame.type === 'terminated') {
                ws.onclose = null;
                window.clearInterval(pingTimer);
                setRequestId(frame.request_id);
                setReason(frame.reason);
                setForced(frame.reason === 'ADMIN_TERMINATED');
                setState('terminated');
              }
            } catch {
              ws.close(4400);
            }
          };
        };
        ws.onclose = (e) => lost(e.code, e.reason);
      } catch (e) {
        if (!disposed) {
          setRequestId((e as ApiError).requestId);
          lost((e as ApiError).status || 0);
        }
      }
    }
    void connect();
    const dispose = () => {
      disposed = true;
      window.clearInterval(retryTimer);
      window.clearInterval(pingTimer);
      input?.dispose();
      binary?.dispose();
      subscription?.dispose();
      socket?.close();
    };
    stop.current = () => {
      dispose();
      setState('offline');
    };
    return dispose;
  }, [id, api, observe, revision, term, idleSeconds]);
  return {
    state,
    mode,
    rtt,
    people,
    hostKeyMismatch,
    sim,
    forced, reason, deadline, expiry, sendKeepalive: () => keepalive.current(),
    attempt,
    seconds,
    requestId,
    stop: () => stop.current(),
    retry: () => setRevision((x) => x + 1)
  };
}
