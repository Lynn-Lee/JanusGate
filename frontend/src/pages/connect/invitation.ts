import type { SessionJoinRecord } from '../types';

export type Join = SessionJoinRecord & {
  ws_ticket: string;
  permission: 'readonly' | 'interactive';
  owner_username: string;
};

// 邀请令牌与观察票据只存内存；分享单次兑换，重复渲染须复用同一次请求。
const tokens = new Map<string, string>();
export const joins = new Map<string, Promise<Join>>();

/** 读取并立即擦除地址栏 fragment 中的令牌。 */
export function takeShareToken(shareId: string) {
  const token = new URLSearchParams(location.hash.slice(1)).get('token');
  if (token) {
    tokens.set(shareId, token);
    history.replaceState(history.state, '', location.pathname + location.search);
  }
  return tokens.get(shareId);
}
