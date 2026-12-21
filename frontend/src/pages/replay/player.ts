import { Terminal } from '@xterm/xterm';
import { FitAddon } from '@xterm/addon-fit';
import '@xterm/xterm/css/xterm.css';
import Guacamole from 'guacamole-common-js';
import type { ApiClient, ApiError } from '../../api/client';
import { fitDisplay } from '../connect/guacd';
import { JANUS_TERMINAL_THEME } from '../connect/terminalTheme';
import type { GraphicalPlaybackSession, ListResponse, SessionCommandEvent } from '../types';

type Recording = Pick<GraphicalPlaybackSession, 'protocol' | 'session_id' | 'asset_id' | 'account_id' | 'started_at'>;
export type Marker = { ms: number; label: string; kind: 'command' | 'alert' | 'mark'; code?: number | null };
type Frame = { ms: number; text: string };
export type Playback = {
  record: Recording;
  blob?: Blob;
  graphics: boolean;
  commandOnly: boolean;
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
      markers: meta.audit_marks.map((m) => ({ ms: m.offset_ms, label: '', kind: 'mark' }))
    };
  }
  const { items } = await api.get<ListResponse<SessionCommandEvent>>(base + '/commands');
  const markers: Marker[] = items.map((e) => ({
    ms: offset(e.occurred_at, record.started_at),
    label: e.command,
    kind: e.command === '[denied]' || e.exit_code ? 'alert' : 'command',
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
  const frames = lines.flatMap((line) => {
    const [seconds, type, text] = JSON.parse(line);
    return type === 'o' && typeof text === 'string' && Number.isFinite(seconds) ? [{ ms: seconds * 1000, text }] : [];
  });
  return { record, blob, graphics: false, commandOnly: header.mode === 'commands', frames, markers };
}

export function mountPlayer(host: HTMLElement, media: Playback, loaded: (duration: number) => void, fail: () => void) {
  if (media.graphics && media.blob) {
    const player = new Guacamole.SessionRecording(media.blob);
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
  const term = new Terminal({
    disableStdin: true,
    theme: JANUS_TERMINAL_THEME,
    minimumContrastRatio: 4.5,
    convertEol: true
  });
  const fit = new FitAddon();
  term.loadAddon(fit);
  term.open(host);
  fit.fit();
  const observer = new ResizeObserver(() => fit.fit());
  observer.observe(host);
  let cursor = 0;
  loaded(Math.max(1000, media.frames.at(-1)?.ms || 0, media.markers.at(-1)?.ms || 0));
  return {
    seek(ms: number) {
      if (cursor && media.frames[cursor - 1].ms > ms) {
        term.reset();
        cursor = 0;
      }
      while (cursor < media.frames.length && media.frames[cursor].ms <= ms) term.write(media.frames[cursor++].text);
    },
    dispose() {
      observer.disconnect();
      term.dispose();
    }
  };
}
