import type { SessionRecord } from '../types';
export type ConnectionProps = { session: SessionRecord; observe: boolean };
export type WsTicket = { terminal_mode?: SessionRecord['terminal_mode']; ws_ticket: string; lease_id?: string; simulation?: boolean };
export function socketUrl(path: string, ticket: string, key = 'ticket') {
  const url = new URL((import.meta.env.VITE_API_BASE_URL || '') + path, location.origin);
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:';
  url.searchParams.set(key, ticket);
  return url.href;
}
export const webProtocols = ['ssh', 'k8s', 'kubernetes', 'rdp', 'vnc'];
export const active = (s: SessionRecord) => ['active', 'issued', 'connecting', 'authorized'].includes(s.status);
export function launch(s: SessionRecord, observe = false) {
  window.open(
    '/connect/' +
      encodeURIComponent(s.id) +
      '?protocol=' +
      encodeURIComponent(s.protocol) +
      (observe ? '&mode=observe' : ''),
    '_blank',
    'noopener'
  );
}
export function clock(ms: number, hours = false) {
  const total = Math.max(0, Math.floor(ms / 1000)) || 0;
  const parts = [hours ? Math.floor(total / 60) % 60 : Math.floor(total / 60), total % 60];
  if (hours) parts.unshift(Math.floor(total / 3600));
  return parts.map((x) => String(x).padStart(2, '0')).join(':');
}
export function fullscreen() {
  if (document.fullscreenElement) void document.exitFullscreen();
  else void document.documentElement.requestFullscreen?.().catch(() => undefined);
}
