import { Terminal } from '@xterm/xterm';
import { openFittedTerminal } from '../connect/terminalFit';
import '@xterm/xterm/css/xterm.css';
import Guacamole from 'guacamole-common-js';
import type { ApiClient, ApiError } from '../../api/client';
import { fitDisplay } from '../connect/guacd';
import { terminalOptions } from '../connect/terminalOptions';
import type { CommandRisk, GraphicalPlaybackSession, ListResponse, SessionCommandEvent } from '../types';

type Recording = Pick<GraphicalPlaybackSession, 'protocol' | 'session_id' | 'asset_id' | 'account_id' | 'started_at'> & {
  asset_name?: string | null;
};
export type Marker = {
  ms: number; label: string; kind: string; code?: number | null;
  risk?: CommandRisk; blocked?: boolean; summary?: string;
};
type Size = { cols: number; rows: number };
export type RiskLevel = CommandRisk | 'critical' | 'normal';

/** 仅旧版录像缺失风险字段时按命令文本和退出码推断。 */
export function riskOf({ risk, label, code, kind }: Marker): RiskLevel {
  if (risk) return risk;
  if (/\[denied\]|\bblocked\b/i.test(label)) return 'critical';
  return code || kind === 'alert' ? 'high' : 'normal';
}

/** 解析 `?t=`（秒）为毫秒并钳到 [0, duration]；缺省返回 null。 */
export function linkedTime(value: string | null, duration: number) {
  if (value === null) return null;
  const ms = Number(value) * 1000;
  return Number.isNaN(ms) ? 0 : Math.min(duration, Math.max(0, ms));
}

export function nearestMarker(markers: Marker[], ms: number) {
  return markers.reduce((best, m, i) => (best < 0 || Math.abs(m.ms - ms) < Math.abs(markers[best].ms - ms) ? i : best), -1);
}
type Frame = { ms: number; text: string; size?: Size };

function dimensions(cols: number, rows: number): Size {
  if (!Number.isInteger(cols) || !Number.isInteger(rows) || cols < 1 || cols > 1000 || rows < 1 || rows > 500) {
    throw new Error('INVALID_CAST_SIZE');
  }
  return { cols, rows };
}
export type Playback = {
  record: Recording;
  blob?: Blob;
  graphics: boolean;
  commandOnly: boolean;
  size?: Size;
  frames: Frame[];
  markers: Marker[];
};
export const offset = (value: string | null, start: string) =>
  Math.max(0, Date.parse(value || start) - Date.parse(start)) || 0;

export async function loadPlayback(api: ApiClient, id: string): Promise<Playback> {
  const base = '/api/v1/session-recordings/' + encodeURIComponent(id);
  const record = await api.get<Recording>(base);
  if (['rdp', 'vnc'].includes(record.protocol)) {
    const meta = await api.get<GraphicalPlaybackSession>(base + '/graphical-playback');
    const blob = await api.getBlob(base + '/graphical-content');
    return {
      record,
      blob,
      graphics: true,
      commandOnly: false,
      frames: [],
      markers: (meta.audit_marks ?? []).map(m => ({
        ms: m.offset_ms, label: m.label ?? '', kind: m.kind || 'mark', risk: m.severity, summary: m.summary
      })).sort((a, b) => a.ms - b.ms)
    };
  }
  const { items } = await api.get<ListResponse<SessionCommandEvent>>(base + '/commands');
  const markers: Marker[] = items.map((e) => ({
    ms: offset(e.occurred_at, record.started_at),
    label: e.command,
    kind: 'command',
    risk: e.risk_level,
    blocked: e.blocked,
    code: e.exit_code
  }));
  let blob: Blob;
  try {
    blob = await api.getBlob(base + '/cast');
  } catch (error) {
    if (![404, 501].includes((error as ApiError).status)) throw error;
    return {
      record,
      graphics: false,
      commandOnly: true,
      markers,
      frames: items.map((e, i) => ({ ms: markers[i].ms, text: '$ ' + e.command + '\r\n' + e.output_excerpt + '\r\n' }))
    };
  }
  const [head, ...lines] = (await blob.text()).trim().split('\n');
  const header = JSON.parse(head);
  if (header.version !== 2) throw new Error('INVALID_CAST');
  const size = header.width === undefined && header.height === undefined
    ? undefined : dimensions(header.width, header.height);
  const frames: Frame[] = [];
  for (const line of lines) {
    const [seconds, type, text] = JSON.parse(line);
    const ms = seconds * 1000;
    if (!Number.isFinite(seconds) || seconds < 0 || ms < (frames.at(-1)?.ms ?? 0) || typeof text !== 'string') {
      throw new Error('INVALID_CAST_FRAME');
    }
    if (type === 'o') frames.push({ ms, text });
    if (type === 'r') {
      if (!/^\d+x\d+$/.test(text)) throw new Error('INVALID_CAST_SIZE');
      const [cols, rows] = text.split('x').map(Number);
      frames.push({ ms, text: '', size: dimensions(cols, rows) });
    }
  }
  return { record, blob, graphics: false, commandOnly: header.mode === 'commands', size, frames, markers };
}

// guacamole-common-js 1.5.0 passes an uninitialized recordingBlob to its Blob parser.
// Feed the authenticated download through its tunnel path without another HTTP request.
class RecordingTunnel extends Guacamole.Tunnel {
  private readonly controller = new AbortController();

  constructor(blob: Blob, fail: () => void) {
    super();
    const { signal } = this.controller;
    this.disconnect = () => this.controller.abort();
    this.connect = () => {
      const parser = new Guacamole.Parser();
      parser.oninstruction = this.oninstruction;
      void blob.stream().pipeThrough(new TextDecoderStream()).pipeTo(new WritableStream({
        write: chunk => parser.receive(chunk),
        close: () => this.onstatechange?.(Guacamole.Tunnel.State.CLOSED)
      }), { signal }).catch(() => { if (!signal.aborted) fail(); });
    };
  }
}

export function mountPlayer(host: HTMLElement, media: Playback, loaded: (duration: number) => void, fail: () => void) {
  if (media.graphics && media.blob) {
    const player = new Guacamole.SessionRecording(new RecordingTunnel(media.blob, fail));
    const display = player.getDisplay();
    const fit = () => fitDisplay(display, host);
    const observer = new ResizeObserver(fit);
    observer.observe(host);
    display.onresize = fit;
    player.onload = () => {
      host.replaceChildren(display.getElement());
      fit();
      loaded(player.getDuration());
    };
    player.onerror = fail;
    player.connect();
    let pending = false,
      latest = 0;
    const seek = (ms: number) => {
      latest = ms;
      if (pending) return;
      pending = true;
      player.seek(ms, () => {
        pending = false;
        if (ms !== latest) seek(latest);
      });
    };
    return {
      seek,
      dispose: () => {
        observer.disconnect();
        player.onload = null;
        player.pause();
        player.abort();
        host.replaceChildren();
      }
    };
  }
  const term = new Terminal({ ...terminalOptions(true), ...media.size });
  const fitted = media.size ? undefined : openFittedTerminal(term, host);
  if (!fitted) term.open(host);
  const scale = () => {
    const screen = term.element?.querySelector<HTMLElement>('.xterm-screen');
    if (!media.size || !screen?.offsetWidth || !screen.offsetHeight || !term.element) return;
    const ratio = Math.min(1, host.clientWidth / screen.offsetWidth, host.clientHeight / screen.offsetHeight);
    term.element.style.transformOrigin = 'top left';
    term.element.style.transform = 'scale(' + ratio + ')';
  };
  const observer = media.size ? new ResizeObserver(scale) : undefined;
  observer?.observe(host);
  if (media.size) term.onResize(scale);
  scale();
  const initial = { cols: term.cols, rows: term.rows };
  let cursor = 0, target = 0, pending = false, disposed = false;
  // xterm parses writes asynchronously. A resize or rewind must follow the
  // previous write callback, otherwise the previous frame wraps at the new size.
  const render = () => {
    if (disposed || pending) return;
    if (cursor && media.frames[cursor - 1].ms > target) {
      term.reset();
      if (media.size) term.resize(initial.cols, initial.rows);
      cursor = 0;
    }
    while (cursor < media.frames.length && media.frames[cursor].ms <= target) {
      const frame = media.frames[cursor++];
      if (frame.size) {
        term.resize(frame.size.cols, frame.size.rows);
      } else if (frame.text) {
        pending = true;
        term.write(frame.text, () => { pending = false; render(); });
        return;
      }
    }
  };
  loaded(Math.max(1000, media.frames.at(-1)?.ms || 0, media.markers.at(-1)?.ms || 0));
  return {
    seek(ms: number) {
      target = ms;
      render();
    },
    dispose() {
      disposed = true;
      observer?.disconnect();
      if (fitted) fitted.dispose();
      else term.dispose();
    }
  };
}
