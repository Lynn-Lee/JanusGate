import { translator } from '../../i18n';
import type { DirectoryUser } from '../../api/directory';

export type OverlayAction = 'accept' | 'reject' | 'review';

export type LoginAcl = {
  id: string;
  name: string;
  priority: number;
  action: OverlayAction;
  subject_id: string;
  subject_username?: string;
  reviewer_subject_ids?: string[];
};

export type LoginAssetAcl = {
  id: string;
  name: string;
  priority: number;
  action: OverlayAction;
  resource_type: 'node' | 'asset';
  resource_id: string;
  ip_cidr: string | null;
  time_start: string | null;
  time_end: string | null;
  reviewer_subject_ids?: string[];
};

export type ConnectMethodAcl = {
  id: string;
  name: string;
  priority: number;
  action: OverlayAction;
  protocol: string;
  resource_type: string | null;
  resource_id: string | null;
};

export const ACTION_OPTIONS = [{ value: 'accept' }, { value: 'reject' }] as const;
export const LOGIN_OVERLAY_ACTION_OPTIONS = [...ACTION_OPTIONS, { value: 'review' }] as const;
export const PROTOCOL_OPTIONS = [
  { value: 'ssh', label: 'ssh' },
  { value: 'k8s', label: 'k8s' },
  { value: 'sftp', label: 'sftp' }
];

export function actionLabel(action: OverlayAction, t = translator('zh-CN')): string {
  if (action === 'accept') return t('console.acl.allow');
  if (action === 'review') return t('console.acl.review');
  return t('console.acl.reject');
}

function looksLikeUuid(value: string): boolean {
  return /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(value);
}

export function loginAclUserLabel(record: LoginAcl, users: DirectoryUser[]): string {
  if (record.subject_username) {
    return record.subject_username;
  }
  const match = users.find((item) => String(item.id) === String(record.subject_id));
  if (match?.username) {
    return match.username;
  }
  if (!record.subject_id || looksLikeUuid(record.subject_id)) {
    return '';
  }
  return '';
}
