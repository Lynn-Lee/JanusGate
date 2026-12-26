import type { SessionJoinRecord } from '../types';

export type Join = SessionJoinRecord & {
  ws_ticket: string;
  permission: 'readonly' | 'interactive';
  owner_username: string;
};

// 邀请令牌与观察票据只存内存（跨登录跳转时令牌暂存 sessionStorage，取回即删）；分享单次兑换，重复渲染须复用同一次请求。
const tokens = new Map<string, string>();
export const joins = new Map<string, Promise<Join>>();

const PENDING = 'jg.share.pendingToken';
const hashToken = (hash: string) => new URLSearchParams(hash.slice(1)).get('token');

/** 未登录访问分享链接：暂存令牌，让它不进入 /login?next= 查询串。返回是否已暂存。 */
export function stashShareToken(search: string, hash: string) {
  const params = new URLSearchParams(search);
  const shareId = params.get('mode') === 'share' ? params.get('shareId') : null;
  const token = hashToken(hash);
  if (!shareId || !token) return false;
  try {
    sessionStorage.setItem(PENDING, JSON.stringify({ shareId, token }));
    return true;
  } catch {
    return false;
  }
}

function takePending(shareId: string) {
  try {
    const pending = JSON.parse(sessionStorage.getItem(PENDING) ?? 'null') as { shareId?: string; token?: string } | null;
    if (pending?.shareId !== shareId) return null;
    sessionStorage.removeItem(PENDING);
    return pending.token ?? null;
  } catch {
    return null;
  }
}

/** 读取并立即擦除地址栏 fragment（或登录前暂存）中的令牌。 */
export function takeShareToken(shareId: string) {
  const fragment = hashToken(location.hash);
  if (fragment) history.replaceState(history.state, '', location.pathname + location.search);
  const token = fragment ?? takePending(shareId);
  if (token) tokens.set(shareId, token);
  return tokens.get(shareId);
}
