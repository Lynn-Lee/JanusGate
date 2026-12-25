import type { SessionShare } from '../types';

export const sharingBase = '/api/v1/session-sharing/';
export const durations = [300, 900, 1800, 3600];

/** 令牌只放在 fragment 里，不会进入服务端访问日志。 */
export function shareLink(share: SessionShare) {
  return `${location.origin}/connect/${encodeURIComponent(share.session_id)}?mode=share&shareId=${encodeURIComponent(share.share_id)}#token=${encodeURIComponent(share.share_token ?? '')}`;
}

export type Participant = {
  participant_id: string;
  user_id: string;
  username: string;
  role: 'readonly' | 'interactive' | 'supervisor';
  share_id: string;
  joined_at: string;
};
